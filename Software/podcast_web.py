"""Phone page for podcasts: search by name and subscribe, or pick single episodes
to keep on the device for good.

Only runs while the device shows the matching QR code (main.py starts/stops it
with SCREEN_PODCAST_ADD), and every request needs the random token from that code -
so nobody else on the same WLAN can use it. Plain server-rendered HTML, no JS."""
import html
import secrets
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import podcasts

PORT = 8080
MAX_FORM_BYTES = 8192

_PAGE = """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Podcasts</title><style>
:root{{color-scheme:light dark}}body{{font:17px/1.4 system-ui,sans-serif;max-width:34rem;margin:0 auto;padding:1rem}}
a{{color:inherit}}button.k{{background:none;color:inherit;border:1px solid #8888}}form.s{{display:flex;gap:.5rem}}input[type=search]{{flex:1;min-width:0}}
input,button{{font:inherit;padding:.65rem .9rem;border-radius:.6rem;border:1px solid #8888}}
button{{background:#0a7d5a;color:#fff;border:0}}button.r{{background:#b3261e}}
li{{display:flex;align-items:center;gap:.8rem;padding:.7rem 0;border-bottom:1px solid #8884}}
ul{{list-style:none;padding:0}}img{{width:56px;height:56px;border-radius:.5rem}}
div.n{{flex:1;min-width:0;overflow-wrap:anywhere}}small{{opacity:.7}}p.m{{padding:.8rem;border-radius:.6rem;background:#0a7d5a22}}
</style></head><body><h1>Podcasts</h1>{message}
<form class="s" action="/{token}"><input type="search" name="q" value="{q}" placeholder="Name des Podcasts"
aria-label="Name des Podcasts" required><button>Suchen</button></form>{results}
<h2>Abonniert</h2>{subscribed}</body></html>"""
EPISODES_SHOWN = 40


def local_ip():
    """This device's WLAN address, or None when offline. connect() on a UDP
    socket only picks the route, it doesn't send anything."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return None


def _row(token, action, pod, label, css=""):
    fields = "".join(f'<input type="hidden" name="{k}" value="{html.escape(pod.get(k) or "")}">'
                     for k in ("name", "feed", "cover"))
    img = f'<img src="{html.escape(pod["cover"])}" alt="">' if pod.get("cover", "").startswith("https://") else ""
    button = f'<form method="post" action="/{token}/{action}">{fields}<button class="{css}">{label}</button></form>'
    name = html.escape(pod["name"])
    if action == "remove":
        name = f'<a href="/{token}/episodes?{urllib.parse.urlencode({"feed": pod["feed"]})}">{name}</a>'
    return (f'<li>{img}<div class="n">{name}<br><small>{html.escape(pod.get("artist", ""))}'
            f'</small></div>{button if label else "<small>Abonniert</small>"}</li>')


def render_episodes(token, pod, q="", message=""):
    """One podcast's episodes, newest first, each with a keep/unkeep button."""
    feed, kept = pod["feed"], set(pod.get("keep", []))
    on_device = {t["guid"] for t in pod["tracks"]}
    try:
        found = [e for e in podcasts.episodes(feed) if q.lower() in e["title"].lower()]
    except (OSError, ValueError, SyntaxError) as e:  # ET.ParseError is a SyntaxError
        found, message = [], f"Folgen nicht abrufbar: {e}"
    rows = []
    for e in found[:EPISODES_SHOWN]:
        keep = e["guid"] in kept
        info = [time.strftime("%d.%m.%Y", time.localtime(e["published"])), f"{round(e['duration'] / 60)} min"]
        info += ["✓ gehört"] if podcasts.is_heard(feed, e["guid"]) else []
        info += (["gespeichert"] if keep else ["auf dem Gerät"]) if e["guid"] in on_device else (
            ["wird geladen"] if keep else [])
        fields = "".join(f'<input type="hidden" name="{k}" value="{html.escape(v)}">'
                         for k, v in (("feed", feed), ("guid", e["guid"]), ("q", q), ("name", e["title"])))
        rows.append(f'<li><div class="n">{html.escape(e["title"])}<br><small>{" · ".join(info)}</small></div>'
                    f'<form method="post" action="/{token}/{"unkeep" if keep else "keep"}">{fields}'
                    f'<button class="{"k" if keep else ""}">{"Nicht mehr behalten" if keep else "Behalten"}</button>'
                    '</form></li>')
    more = (f"<p>Die neuesten {EPISODES_SHOWN} von {len(found)} Folgen. Ältere findest du über die Suche.</p>"
            if len(found) > EPISODES_SHOWN else "")
    return _PAGE[:_PAGE.index("<h1>")].format() + (
        f'<p><a href="/{token}">← Alle Podcasts</a></p><h1>{html.escape(pod["name"])}</h1>'
        + (f'<p class="m">{html.escape(message)}</p>' if message else "")
        + f'<form class="s" action="/{token}/episodes"><input type="hidden" name="feed" value="{html.escape(feed)}">'
        f'<input type="search" name="q" value="{html.escape(q)}" placeholder="Folge suchen" aria-label="Folge suchen">'
        f'<button>Suchen</button></form><p><small>„Behalten“ lädt eine Folge herunter und löscht sie nie automatisch.'
        f'</small></p><ul>{"".join(rows) or "<li>Nichts gefunden.</li>"}</ul>{more}</body></html>')


def render_page(token, q="", message=""):
    pods = podcasts.load()
    subscribed = {p["feed"] for p in pods}
    results = ""
    if q:
        try:
            found = podcasts.search(q)
            results = "<ul>" + "".join(
                _row(token, "add", r, "" if r["feed"] in subscribed else "Abonnieren") for r in found) + "</ul>"
            if not found:
                results = "<p>Nichts gefunden.</p>"
        except (OSError, ValueError, KeyError) as e:
            results = f"<p>Suche fehlgeschlagen: {html.escape(str(e))}</p>"
    rows = "".join(_row(token, "remove", {"name": p["name"], "feed": p["feed"], "cover": p.get("cover_url") or "",
                                          "artist": f"{len(p['tracks'])} auf dem Gerät. Antippen, um Folgen zu wählen"}, "Entfernen", "r")
                   for p in pods)
    return _PAGE.format(token=token, q=html.escape(q), results=results,
                        message=f'<p class="m">{html.escape(message)}</p>' if message else "",
                        subscribed=f"<ul>{rows}</ul>" if rows else "<p>Noch nichts abonniert.</p>")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), ConnectionError):  # phones drop connections all the time
            super().handle_error(request, client_address)


class PodcastWeb:
    """start() -> address for the QR code; on_change(text) is called from a server
    thread after every subscribe/unsubscribe."""

    def __init__(self, on_change, port=PORT):
        self._on_change = on_change
        self._port = port
        self._server = None

    def start(self):
        """Returns the page's address, or None without a network connection."""
        ip = local_ip()
        if ip is None:
            return None
        token, on_change = secrets.token_hex(3), self._on_change

        class Handler(BaseHTTPRequestHandler):
            timeout = 15

            def _send(self, code, body="", location=None):
                data = body.encode()
                self.send_response(code)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Referrer-Policy", "no-referrer")  # cover images: don't leak the token
                self.end_headers()
                self.wfile.write(data)

            def _route(self):
                """Path below the token, or None (= 404) for anything else."""
                parts = urllib.parse.urlsplit(self.path)
                head, _, rest = parts.path.strip("/").partition("/")
                if not secrets.compare_digest(head.encode(), token.encode()):
                    return None, {}
                return rest, {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}

            def do_GET(self):
                rest, query = self._route()
                q, message = query.get("q", "").strip()[:100], query.get("m", "")[:200]
                if rest == "":
                    return self._send(200, render_page(token, q, message))
                pod = next((p for p in podcasts.load() if p["feed"] == query.get("feed")), None)
                if rest != "episodes" or pod is None:
                    return self._send(404)
                self._send(200, render_episodes(token, pod, q, message))

            def do_POST(self):
                rest, _ = self._route()
                length = self.headers.get("Content-Length", "")
                if rest not in ("add", "remove", "keep", "unkeep") or not length.isdigit() or int(length) > MAX_FORM_BYTES:
                    return self._send(404)
                form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(int(length)).decode()).items()}
                name, feed = form.get("name", ""), form.get("feed", "")
                if rest in ("keep", "unkeep"):
                    podcasts.set_keep(feed, form.get("guid", ""), rest == "keep")
                    on_change("Folge vorgemerkt" if rest == "keep" else "Folge freigegeben")
                    note = (f"„{name}“ wird behalten. Der Download startet, sobald du am Gerät zurückgehst."
                            if rest == "keep" else f"„{name}“ wird nicht mehr dauerhaft behalten.")
                    return self._send(303, location=f"/{token}/episodes?" + urllib.parse.urlencode(
                        {"feed": feed, "q": form.get("q", ""), "m": note}))
                if rest == "add":
                    try:
                        podcasts.add(name, feed, form.get("cover", ""))
                    except ValueError:
                        return self._send(400)
                    note = f"{name} abonniert. Der Download startet, sobald du am Gerät zurückgehst."
                else:
                    podcasts.remove(feed)
                    note = f"{name} entfernt."
                on_change(f"{name} {'abonniert' if rest == 'add' else 'entfernt'}")
                self._send(303, location=f"/{token}?" + urllib.parse.urlencode({"m": note}))

            def log_message(self, *args):
                pass

        self._server = _Server(("", self._port), Handler)
        # short poll: stop() waits one interval, on the UI thread
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()
        return f"http://{ip}:{self._server.server_address[1]}/{token}"

    def stop(self):
        server, self._server = self._server, None
        if server:
            server.shutdown()
            server.server_close()
