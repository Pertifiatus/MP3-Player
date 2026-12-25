"""Pure-logic test for sync_youtube.sync_library()'s bookkeeping - no network,
no real yt-dlp downloads. Covers the two things that went wrong live on
23.09.2026: failed downloads vanishing silently, and library.json only being
written at the very end of a sync.

python3 test_sync_youtube.py
"""
import json
import os
import tempfile

import yt_dlp

import sync_youtube as s


class _FakeYDL:
    """Stands in for yt_dlp.YoutubeDL: "ok*" ids succeed, "bad*" raise
    DownloadError, "boom" raises something unexpected (aborts the sync)."""

    def __init__(self, opts):
        self.out_dir = os.path.dirname(opts["outtmpl"])

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download):
        vid = url.rsplit("=", 1)[1]
        if vid.startswith("dead"):
            raise yt_dlp.DownloadError("Video unavailable. This video is not available")
        if vid.startswith("bad"):
            raise yt_dlp.DownloadError("rate-limited")
        if vid == "boom":
            raise OSError("network down")
        path = os.path.join(self.out_dir, vid + ".opus")
        open(path, "w").close()
        return {"title": vid, "uploader": "A", "duration": 1, "requested_downloads": [{"filepath": path}]}


def _setup(tmp, playlists):
    s.MUSIC_DIR = os.path.join(tmp, "music")
    s.LIBRARY_MANIFEST_PATH = os.path.join(tmp, "library.json")
    s.is_account_linked = lambda: True
    s.wifi_ok_for_sync = lambda: True
    s.list_public_playlists = lambda: [(name, name, None) for name in playlists]
    s._playlist_video_ids = lambda pid: playlists[pid]
    s._download_image = lambda url, path: None
    s.yt_dlp.YoutubeDL = _FakeYDL


def _manifest():
    with open(s.LIBRARY_MANIFEST_PATH) as f:
        return {pl["name"]: [t["video_id"] for t in pl["tracks"]] for pl in json.load(f)}


def test_failed_downloads_are_counted_not_silent():
    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp, {"P": ["ok1", "bad1", "ok2", "bad2"]})
        failed, _, total = s.sync_library(lambda *a: None)
        assert total == 4
        assert [vid for vid, _ in failed] == ["bad1", "bad2"]
        assert "rate-limited" in failed[0][1]
        assert _manifest() == {"P": ["ok1", "ok2"]}


def test_aborted_sync_keeps_progress_and_old_playlists():
    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp, {"A": ["ok1"], "B": ["ok2"]})
        s.sync_library(lambda *a: None)
        # second sync: A gets a new track, then dies before reaching B
        _setup(tmp, {"A": ["ok1", "ok3", "boom"], "B": ["ok2"]})
        try:
            s.sync_library(lambda *a: None)
            assert False, "expected the OSError to propagate"
        except OSError:
            pass
        # ok3 was saved before the crash, B's old track wasn't dropped
        assert _manifest() == {"A": ["ok1", "ok3"], "B": ["ok2"]}


def _files(tmp):
    return sorted(f for _, _, fs in os.walk(os.path.join(tmp, "music")) for f in fs)


def test_shared_track_downloaded_once_and_survives_delete():
    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp, {"A": ["ok1"], "B": ["ok1", "ok2"]})
        s.sync_library(lambda *a: None)
        assert _files(tmp) == ["ok1.opus", "ok2.opus"], "ok1 must be fetched once"
        s.delete_playlist("A")
        assert _manifest() == {"B": ["ok1", "ok2"]}
        assert _files(tmp) == ["ok1.opus", "ok2.opus"], "B still uses A's copy of ok1"
        s.delete_playlist("B")
        assert _files(tmp) == [] and os.listdir(os.path.join(tmp, "music")) == []


def test_vanished_playlist_is_pruned_but_not_on_empty_listing():
    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp, {"A": ["ok1"], "B": ["ok2"]})
        s.sync_library(lambda *a: None)
        _setup(tmp, {})  # API hiccup / no public playlists: keep everything
        s.sync_library(lambda *a: None)
        assert _files(tmp) == ["ok1.opus", "ok2.opus"]
        _setup(tmp, {"B": ["ok2"]})  # A deleted on YouTube
        s.sync_library(lambda *a: None)
        assert _manifest() == {"B": ["ok2"]} and _files(tmp) == ["ok2.opus"]


def test_consecutive_failures_abort_but_keep_progress():
    with tempfile.TemporaryDirectory() as tmp:
        bads = [f"bad{n}" for n in range(s.MAX_CONSECUTIVE_FAILURES)]
        _setup(tmp, {"P": ["ok1"] + bads + ["ok2"]})
        try:
            s.sync_library(lambda *a: None)
            assert False, "should abort"
        except RuntimeError as e:
            assert "in Folge" in str(e)
        assert _manifest() == {"P": ["ok1"]}, "ok2 never attempted, ok1 kept"


def test_dead_videos_do_not_abort():
    with tempfile.TemporaryDirectory() as tmp:
        deads = [f"dead{n}" for n in range(s.MAX_CONSECUTIVE_FAILURES + 2)]
        _setup(tmp, {"P": ["ok1"] + deads + ["ok2"]})
        failed, unavailable, _ = s.sync_library(lambda *a: None)
        assert failed == [] and unavailable == set(deads) and _manifest() == {"P": ["ok1", "ok2"]}
    assert not s._is_dead_video("Video unavailable. This content isn't available, try again later. "
                                "The current session has been rate-limited by YouTube for up to an hour.")


def test_abort_keeps_tracks_after_the_abort_point():
    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp, {"P": ["ok1", "ok2"]})
        s.sync_library(lambda *a: None)
        bads = [f"bad{n}" for n in range(s.MAX_CONSECUTIVE_FAILURES)]
        _setup(tmp, {"P": ["ok1"] + bads + ["ok2"]})
        try:
            s.sync_library(lambda *a: None)
            assert False, "should abort"
        except RuntimeError:
            pass
        assert _manifest() == {"P": ["ok1", "ok2"]}, "ok2 is on disk, must stay listed"


def test_expired_refresh_token_unlinks():
    import io, urllib.error
    tok = os.path.join(tempfile.mkdtemp(), "tok.json")
    with open(tok, "w") as f:
        json.dump({"access_token": "x", "refresh_token": "r", "expires_at": 0}, f)

    def dead_post(url, params):
        raise urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b'{"error": "invalid_grant"}'))

    orig = s.TOKEN_PATH, s._post, s._load_credentials
    s.TOKEN_PATH, s._post, s._load_credentials = tok, dead_post, lambda: {"client_id": "i", "client_secret": "c"}
    try:
        try:
            s._access_token()
            assert False, "should raise"
        except RuntimeError as e:
            assert "neu verknuepfen" in str(e)
        assert not os.path.exists(tok), "dead token must be removed"
    finally:
        s.TOKEN_PATH, s._post, s._load_credentials = orig


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"OK  {t.__name__}")
    print(f"\n{len(tests)} tests passed")
