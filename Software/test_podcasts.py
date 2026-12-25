"""Tests for podcasts.py / podcast_web.py - no internet: feeds, downloads and the
directory search are faked, the phone page is exercised over localhost.

python3 test_podcasts.py
"""
import io
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request

import podcast_web
import podcasts as p
import ui_state
import ui_views
from settings import Settings

FEED = "https://example.org/feed"


def _feed(numbers):
    """Oldest first, like Edeltalk's real feed."""
    return ("<rss xmlns:itunes='http://www.itunes.com/dtds/podcast-1.0.dtd'><channel>" + "".join(
        f"<item><title>Folge {n}</title><guid>g{n}</guid><pubDate>Mon, {n:02d} Dec 2025 06:00:00 +0000</pubDate>"
        f"<itunes:duration>01:00:00</itunes:duration><enclosure url='https://example.org/{n}.mp3?x=1' type='audio/mpeg'/>"
        "</item>" for n in numbers) + "</channel></rss>").encode()


class _Response(io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data) if length is None else length)}


def _setup(numbers, broken=()):
    tmp = tempfile.mkdtemp()
    p.PODCASTS_PATH, p.POSITIONS_PATH = os.path.join(tmp, "p.json"), os.path.join(tmp, "pos.json")
    p.PODCAST_DIR = os.path.join(tmp, "podcasts")
    p._heard.clear()
    p._positions, p._dirty, p._last_save = None, False, 0.0
    p.MIN_FREE_BYTES = 0  # the Pi's /tmp is a RAM disk under 1 GB
    p._real_duration = lambda path, fallback: fallback
    _serve(numbers, broken)
    p.add("Testcast", FEED)


def _serve(numbers, broken=()):
    fetched = []

    def fake_open(url, timeout=20):
        if url == FEED:
            return _Response(_feed(numbers))
        n = int(url.split("/")[-1].split(".")[0])
        fetched.append(n)
        return _Response(b"audio", length=999 if n in broken else None)  # 999 = connection cut off
    p._open = fake_open
    return fetched


def _titles():
    return [t["title"] for t in p.load()[0]["tracks"]]


def test_newest_episodes_only_and_old_ones_are_deleted():
    _setup(range(1, 9))
    assert p.sync(lambda *a: None) == []
    assert _titles() == [f"Folge {n}" for n in (8, 7, 6, 5, 4)]
    fetched = _serve(range(1, 11))
    p.sync(lambda *a: None)
    assert sorted(fetched) == [9, 10], "existing episodes must not be fetched again"
    assert _titles() == [f"Folge {n}" for n in (10, 9, 8, 7, 6)]
    assert len(os.listdir(p._folder(FEED))) == 5


def test_half_heard_episode_survives_until_finished():
    _setup(range(1, 6))
    p.sync(lambda *a: None)
    oldest = p.load()[0]["tracks"][-1]["file"]
    p.remember_position(oldest, 1800, 3600)
    _serve(range(1, 8))
    p.sync(lambda *a: None)
    assert _titles()[-1] == "Folge 1" and os.path.exists(oldest)
    p.remember_position(oldest, 3590, 3600)
    p.sync(lambda *a: None)
    assert "Folge 1" not in _titles() and not os.path.exists(oldest)


def test_cut_off_download_is_reported_and_retried():
    _setup(range(1, 4), broken=[2])
    failed = p.sync(lambda *a: None)
    assert len(failed) == 1 and "Folge 2" in failed[0][1]
    assert _titles() == ["Folge 3", "Folge 1"] and len(os.listdir(p._folder(FEED))) == 2
    _serve(range(1, 4))
    p.sync(lambda *a: None)
    assert _titles() == ["Folge 3", "Folge 2", "Folge 1"]


def test_resume_position_survives_restart():
    _setup([1])
    p.sync(lambda *a: None)
    f = p.load()[0]["tracks"][0]["file"]
    for pos, expected in ((5, 0), (20, 20), (1800, 1800), (3595, 0)):
        p.remember_position(f, pos, 3600)
        p.save_positions()
        p._positions = None  # restart
        assert p.resume_position(f, 3600) == expected, pos


def test_heard_is_sticky_and_shown():
    _setup(range(1, 4))
    p.sync(lambda *a: None)
    ui_state.reload_library()
    s = ui_state.UIState(Settings(path=os.path.join(tempfile.mkdtemp(), "s.json")))
    s.current_playlist_idx = [name for name, _ in ui_state.LIBRARY].index("Testcast")
    s.screen = ui_state.SCREEN_PLAYLIST
    files = ui_state.LIBRARY_FILES[s.current_playlist_idx]
    p.remember_position(files[0], 3599, 3600)
    p.remember_position(files[1], 1800, 3600)
    p.remember_position(files[0], 5, 3600)  # started over: still heard
    p.save_positions()
    p._positions = None  # restart
    items = ui_views.build(s).items
    assert [i.sub for i in items] == ["Gehört", "Noch 30 min", "60 min"]
    assert items[0].label == "✓ Folge 3"
    assert p.is_heard(FEED, "g3") and not p.is_heard(FEED, "g2")


def test_kept_episode_is_downloaded_and_never_deleted():
    _setup(range(1, 11))
    p.set_keep(FEED, "g2", True)
    p.sync(lambda *a: None)
    assert _titles() == [f"Folge {n}" for n in (10, 9, 8, 7, 6, 2)]
    _serve(range(3, 13))  # even once the feed itself has dropped it
    p.sync(lambda *a: None)
    assert _titles()[-1] == "Folge 2" and len(_titles()) == 6
    p.set_keep(FEED, "g2", False)
    p.sync(lambda *a: None)
    assert "Folge 2" not in _titles() and len(os.listdir(p._folder(FEED))) == 5


def test_only_web_addresses():
    _setup([1])
    for bad in ("file:///etc/passwd", "ftp://x/y", ""):
        try:
            p.add("x", bad)
            assert False, bad
        except ValueError:
            pass


def test_library_lists_and_unsubscribes_podcast():
    _setup(range(1, 4))
    p.sync(lambda *a: None)
    ui_state.reload_library()
    s = ui_state.UIState(Settings(path=os.path.join(tempfile.mkdtemp(), "s.json")))
    idx = [name for name, _ in ui_state.LIBRARY].index("Testcast")
    assert ui_state.LIBRARY[idx][1][0] == ("Folge 3", "Testcast", 3600)
    s.start_playlist_manage()
    s.playlist_manage_sel = idx
    s.playlist_manage_open()
    s.playlist_manage_detail_move(1)
    assert s.playlist_manage_detail_items()[1]["label"] == "Podcast abbestellen"
    s.playlist_manage_detail_select()
    s.playlist_manage_detail_select()
    assert p.load() == [] and not os.path.exists(p._folder(FEED))
    assert "Testcast" not in [name for name, _ in ui_state.LIBRARY]


def test_phone_page():
    _setup([])
    p.remove(FEED)
    p.search = lambda q: [{"name": "<b>Böse & Co", "artist": "A", "feed": FEED, "cover": ""}]
    changes = []
    web = podcast_web.PodcastWeb(changes.append, port=0)
    podcast_web.local_ip, orig_ip = (lambda: "127.0.0.1"), podcast_web.local_ip
    try:
        url = web.start()
        page = urllib.request.urlopen(url + "?q=b%C3%B6se").read().decode()
        assert "&lt;b&gt;Böse &amp; Co" in page and "<b>Böse" not in page
        form = urllib.parse.urlencode({"name": "Böse & Co", "feed": FEED}).encode()
        page = urllib.request.urlopen(url + "/add", data=form).read().decode()
        assert "Böse &amp; Co abonniert" in page and changes == ["Böse & Co abonniert"]
        assert [x["feed"] for x in p.load()] == [FEED]
        base = url.rsplit("/", 1)[0]
        for path, data in (("/", None), ("/wrong", None), ("/wrong/add", form)):
            try:
                urllib.request.urlopen(base + path, data=data)
                assert False, "must need the token"
            except urllib.error.HTTPError as e:
                assert e.code == 404
        p._episode_cache.clear()
        _serve(range(1, 60))
        page = urllib.request.urlopen(url + "/episodes?" + urllib.parse.urlencode({"feed": FEED, "q": "folge 3"})).read().decode()
        assert "Folge 3<" in page and "Folge 2<" not in page
        keep = urllib.parse.urlencode({"feed": FEED, "guid": "g3", "name": "Folge 3"}).encode()
        page = urllib.request.urlopen(url + "/keep", data=keep).read().decode()
        assert p.load()[0]["keep"] == ["g3"] and "Nicht mehr behalten" in page
        urllib.request.urlopen(url + "/remove", data=form)
        assert p.load() == []
    finally:
        web.stop()
        podcast_web.local_ip = orig_ip


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"OK  {t.__name__}")
    print(f"\n{len(tests)} tests passed")
