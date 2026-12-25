"""Podcast subscriptions: search (iTunes directory), RSS download, resume positions.

No account or API key involved. Separate from sync_youtube.py on purpose, in its
own manifest and folder: sync_library() rewrites library.json and deletes every
file under music/ that it doesn't know.

podcasts.json is a list in the same per-playlist shape as library.json (name,
cover, tracks) plus "feed", so ui_state._load_library() can append it as is.
"keep" lists the guids of episodes picked on the phone page: downloaded no matter
how old they are, and never deleted automatically.
"""
import email.utils
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

_HERE = os.path.dirname(os.path.abspath(__file__))
PODCASTS_PATH = os.path.join(_HERE, "podcasts.json")
POSITIONS_PATH = os.path.join(_HERE, "podcast_positions.json")
PODCAST_DIR = os.path.join(_HERE, "podcasts")

EPISODES_KEPT = 5
MIN_FREE_BYTES = 1024 ** 3
MAX_FEED_BYTES = 20 * 1024 ** 2
# "Started" / "finished" for the resume logic: the first seconds don't count as
# listened, and the outro does.
STARTED_S = 10
KEEP_STARTED_S = 60  # an old episode has to be this far in to escape auto-deletion
FINISHED_BEFORE_END_S = 30
POSITION_SAVE_INTERVAL_S = 30  # SD-card wear vs. how much a hard power cut loses

SEARCH_URL = "https://itunes.apple.com/search"
_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
_AUDIO_EXTS = (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".mp4")

_lock = threading.Lock()  # podcasts.json: web page, sync thread and UI all write it


def _open(url, timeout=20):
    # urllib would happily open file:// - and these URLs come out of third-party feeds.
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise ValueError(f"keine Web-Adresse: {url[:60]}")
    return urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (podcast client)"}), timeout=timeout)


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def load():
    if not os.path.exists(PODCASTS_PATH):
        return []
    with open(PODCASTS_PATH) as f:
        return json.load(f)


# --- subscriptions -------------------------------------------------------------
def search(term):
    """[{"name", "artist", "feed", "cover"}, ...] for a free-text search."""
    query = urllib.parse.urlencode({"media": "podcast", "country": "DE", "limit": 15, "term": term})
    with _open(f"{SEARCH_URL}?{query}") as resp:
        results = json.load(resp)["results"]
    found = {}  # by feed: the directory lists some shows twice
    for r in results:
        if r.get("feedUrl"):
            found.setdefault(r["feedUrl"], {
                "name": r["collectionName"], "artist": r.get("artistName", ""), "feed": r["feedUrl"],
                "cover": r.get("artworkUrl600") or r.get("artworkUrl100") or ""})
    return list(found.values())


def add(name, feed, cover_url=""):
    if urllib.parse.urlparse(feed).scheme not in ("http", "https") or not name.strip():
        raise ValueError("ungueltiger Podcast")
    with _lock:
        pods = load()
        if all(p["feed"] != feed for p in pods):
            pods.append({"name": name.strip()[:100], "feed": feed, "cover_url": cover_url,
                         "cover": None, "tracks": []})
            _write_json(PODCASTS_PATH, pods)


def remove(feed):
    with _lock:
        _write_json(PODCASTS_PATH, [p for p in load() if p["feed"] != feed])
        shutil.rmtree(_folder(feed), ignore_errors=True)


def set_keep(feed, guid, keep):
    """Pick an episode to stay on the device for good (or un-pick it). Takes
    effect with the next sync."""
    with _lock:
        pods = load()
        for p in pods:
            if p["feed"] == feed:
                kept = [g for g in p.get("keep", []) if g != guid]
                p["keep"] = kept + [guid] if keep else kept
        _write_json(PODCASTS_PATH, pods)


def _kept(feed):
    return next((p.get("keep", []) for p in load() if p["feed"] == feed), [])


def feed_of(path):
    """The subscription an audio file belongs to, or None for ordinary music."""
    if not is_episode(path):
        return None
    return next((p["feed"] for p in load() if any(t["file"] == path for t in p["tracks"])), None)


def is_episode(path):
    return bool(path) and path.startswith(PODCAST_DIR + os.sep)


def _folder(feed):
    return os.path.join(PODCAST_DIR, _digest(feed))


def _digest(s):
    return hashlib.sha1(s.encode()).hexdigest()[:16]


# --- feed ------------------------------------------------------------------------
def _seconds(text):
    """<itunes:duration>: plain seconds, MM:SS or HH:MM:SS."""
    try:
        total = 0
        for part in (text or "0").strip().split(":"):
            total = total * 60 + int(float(part or 0))
        return total
    except ValueError:
        return 0


def parse_feed(data):
    """Episodes newest first - sorted by date, since feeds may list oldest first."""
    episodes = []
    for item in ET.fromstring(data).iter("item"):
        enclosure = item.find("enclosure")
        url = enclosure.get("url") if enclosure is not None else None
        if not url or (enclosure.get("type") or "audio").startswith("video"):
            continue
        try:
            published = email.utils.parsedate_to_datetime(item.findtext("pubDate") or "").timestamp()
        except (ValueError, TypeError):
            published = 0
        episodes.append({"guid": (item.findtext("guid") or url).strip(), "url": url.strip(),
                         "title": (item.findtext("title") or "Folge").strip(),
                         "duration": _seconds(item.findtext(_ITUNES + "duration")), "published": published})
    return sorted(episodes, key=lambda e: e["published"], reverse=True)


_episode_cache = {}  # feed -> (monotonic time, episodes)


def episodes(feed, max_age_s=300):
    """All episodes in the feed, newest first. Cached briefly: the phone page asks
    again on every tap, and a feed is up to several hundred kB."""
    at, cached = _episode_cache.get(feed, (0, None))
    if cached is None or time.monotonic() - at > max_age_s:
        with _open(feed) as resp:
            cached = parse_feed(resp.read(MAX_FEED_BYTES))
        _episode_cache[feed] = (time.monotonic(), cached)
    return cached


# --- sync ------------------------------------------------------------------------
def _download(url, path):
    """Stream to a .part file first, so a cut-off download never looks finished."""
    part = path + ".part"
    with _open(url, timeout=30) as resp, open(part, "wb") as f:
        expected = resp.headers.get("Content-Length")
        shutil.copyfileobj(resp, f, 256 * 1024)
    size = os.path.getsize(part)
    if not size or (expected and size != int(expected)):
        os.remove(part)
        raise OSError(f"Download unvollstaendig ({size} von {expected} Bytes)")
    os.replace(part, path)


def _real_duration(path, fallback):
    """The feed's value can be off by minutes (ads are inserted per download)."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                             capture_output=True, text=True, timeout=60).stdout
        return int(float(out))
    except (OSError, ValueError, subprocess.SubprocessError):
        return fallback


def _store(feed, **fields):
    """Update one subscription. False if it was removed while we were downloading."""
    with _lock:
        pods = load()
        for p in pods:
            if p["feed"] == feed:
                p.update(fields)
                _write_json(PODCASTS_PATH, pods)
                return True
    return False


def sync(progress_callback, excluded=()):
    """Bring every subscription to its newest EPISODES_KEPT episodes. Returns
    [(podcast_name, error_message), ...]; one broken feed doesn't stop the rest."""
    failed = []
    pods = [p for p in load() if p["name"] not in excluded]
    for n, pod in enumerate(pods):
        # current stays below total: "done" is main.py's call, YouTube follows
        progress_callback(n, len(pods) + 1, pod["name"])
        try:
            _sync_one(pod, lambda title: progress_callback(n, len(pods) + 1, f"{pod['name']}: {title}"), failed)
        except (OSError, ValueError, ET.ParseError, http.client.HTTPException) as e:
            failed.append((pod["name"], str(e)))
            print(f"podcast: {pod['name']} fehlgeschlagen: {type(e).__name__}: {e}", flush=True)
    return failed


def _sync_one(pod, announce, failed):
    feed_episodes = episodes(pod["feed"], max_age_s=0)
    if not feed_episodes:
        raise ValueError("keine Folgen im Feed")
    folder = _folder(pod["feed"])
    os.makedirs(folder, exist_ok=True)

    cover = os.path.join(folder, "cover.jpg")
    if pod.get("cover_url") and not os.path.exists(cover):
        try:
            _download(pod["cover_url"], cover)
        except (OSError, ValueError, http.client.HTTPException):
            pass  # missing cover art isn't worth failing the podcast over
    cover = cover if os.path.exists(cover) else None

    have = {t["guid"]: t for t in pod["tracks"] if os.path.exists(t["file"])}
    newest = {e["guid"] for e in feed_episodes[:EPISODES_KEPT]}
    age = {e["guid"]: i for i, e in enumerate(feed_episodes)}

    def tracks():
        # Besides the newest and the picked ones, an older episode someone is
        # halfway through stays until it's finished. ponytail: abandoned ones stay
        # too, remove the podcast to clear.
        wanted = newest | set(_kept(pod["feed"]))
        stay = [g for g, t in have.items() if g in wanted or resume_position(t["file"], t["duration"]) >= KEEP_STARTED_S]
        return [{**have[g], "cover": cover} for g in sorted(stay, key=lambda g: age.get(g, len(age)))]

    wanted = newest | set(_kept(pod["feed"]))
    for e in feed_episodes:
        if e["guid"] not in wanted or e["guid"] in have:
            continue
        announce(e["title"])
        if shutil.disk_usage(folder).free < MIN_FREE_BYTES:
            raise OSError("Speicher fast voll")
        ext = os.path.splitext(urllib.parse.urlparse(e["url"]).path)[1].lower()
        path = os.path.join(folder, _digest(e["guid"]) + (ext if ext in _AUDIO_EXTS else ".mp3"))
        try:
            _download(e["url"], path)
        except (OSError, ValueError, http.client.HTTPException) as err:
            failed.append((pod["name"], f"{e['title']}: {err}"))
            print(f"podcast: {pod['name']} / {e['title']} fehlgeschlagen: {err}", flush=True)
            continue
        have[e["guid"]] = {"guid": e["guid"], "title": e["title"], "artist": pod["name"],
                           "duration": _real_duration(path, e["duration"]), "file": path}
        if not _store(pod["feed"], cover=cover, tracks=tracks()):
            break

    final = tracks()
    keep = {t["file"] for t in final} | {cover}
    if not _store(pod["feed"], cover=cover, tracks=final):
        shutil.rmtree(folder, ignore_errors=True)  # unsubscribed meanwhile
        return
    for name in os.listdir(folder):
        if os.path.join(folder, name) not in keep:
            os.remove(os.path.join(folder, name))


# --- resume positions --------------------------------------------------------------
_positions = None  # {audio file: seconds}, loaded on first use
_heard = set()  # episode keys (see _key) played to the end; outlives the audio file
_dirty = False
_last_save = 0.0


def _load_positions():
    global _positions
    if _positions is None:
        try:
            with open(POSITIONS_PATH) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        if "positions" not in data:
            data = {"positions": data}  # first version of this file: positions only
        _heard.clear()
        _heard.update(data.get("heard", []))
        _positions = {p: s for p, s in data["positions"].items() if os.path.exists(p)}
    return _positions


def _key(feed, guid):
    return f"{_digest(feed)}/{_digest(guid)}"


def is_heard(feed, guid):
    _load_positions()
    return _key(feed, guid) in _heard


def episode_state(path, duration):
    """("started", seconds left) | ("heard", 0) | ("new", 0)"""
    pos = resume_position(path, duration)
    if pos:
        return "started", duration - pos
    key = os.path.splitext(os.path.relpath(path, PODCAST_DIR))[0].replace(os.sep, "/")
    return ("heard" if key in _heard else "new"), 0


def resume_position(path, duration):
    """Where to continue an episode; 0 if barely started or already finished."""
    pos = _load_positions().get(path, 0)
    return pos if STARTED_S <= pos < duration - FINISHED_BEFORE_END_S else 0


def remember_position(path, seconds, duration):
    """Cheap enough to call every tick; only writes every POSITION_SAVE_INTERVAL_S."""
    global _dirty
    positions = _load_positions()
    if positions.get(path) != seconds:
        positions[path] = seconds
        _dirty = True
        if duration and seconds >= duration - FINISHED_BEFORE_END_S:
            _heard.add(os.path.splitext(os.path.relpath(path, PODCAST_DIR))[0].replace(os.sep, "/"))
    if time.monotonic() - _last_save >= POSITION_SAVE_INTERVAL_S:
        save_positions()


def save_positions():
    global _dirty, _last_save
    if _dirty:
        _write_json(POSITIONS_PATH, {"positions": dict(_positions), "heard": sorted(_heard)})
        _dirty = False
        _last_save = time.monotonic()
