"""Pure-logic self-check for ui_state.py - no hardware needed, runs anywhere.

python3 test_ui_state.py
"""
import os
import tempfile

from settings import Settings
import ui_state


def make_state():
    path = os.path.join(tempfile.gettempdir(), "test_settings.json")
    if os.path.exists(path):
        os.remove(path)
    return ui_state.UIState(Settings(path=path))


def test_home_navigation_wraps():
    s = make_state()
    n = len(s.home_items())
    assert s.home_sel == 0
    s.home_move(-1)
    assert s.home_sel == n - 1, "moving up from 0 should wrap to the last item"
    s.home_move(1)
    assert s.home_sel == 0


def test_home_open_library_and_back():
    s = make_state()
    s.home_sel = 0  # "Bibliothek" is always first
    s.home_open()
    assert s.screen == ui_state.SCREEN_LIBRARY
    s.back()
    assert s.screen == ui_state.SCREEN_HOME


def test_play_track_and_back_resets_now_playing():
    s = make_state()
    s.current_playlist_idx = 0
    s.playlist_sel = 0
    s.playlist_open()
    assert s.screen == ui_state.SCREEN_PLAYING
    assert s.now_playing is not None
    assert s.last_played == (0, 0)
    s.settings.set("connectivity", "background_playback", False)
    s.stop()
    assert s.screen == ui_state.SCREEN_HOME
    assert s.now_playing is None, "without background playback, leaving the player stops the music"


def test_background_playback_first_stop_leaves_second_stops():
    s = _playing_state()
    np = s.now_playing
    s.stop()
    assert s.screen == ui_state.SCREEN_HOME and s.now_playing is np and np.playing
    s.home_sel = 1  # the "resume" tile goes back to the same running track, not a fresh start
    s.home_open()
    assert s.screen == ui_state.SCREEN_PLAYING and s.now_playing is np
    s.stop()
    s.screen = ui_state.SCREEN_LIBRARY
    assert s.stop() and s.now_playing is np, "in other menus Stop is still just 'back'"
    assert s.screen == ui_state.SCREEN_HOME
    assert s.stop() and s.now_playing is None
    assert s.stop() is False, "nothing left to stop"


def test_play_pause_works_outside_the_player():
    s = _playing_state()
    np = s.now_playing
    s.screen = ui_state.SCREEN_SETTINGS_ROOT
    assert s.play_pause() and not np.playing
    s.screen = ui_state.SCREEN_HOME
    s.bt_connected = True
    assert s.play_pause() and np.playing and not s.qc_active
    s.bt_connected = False  # Home without headphones: hold = Quick Connect, short press = pause
    assert s.play_pause() and s.qc_active and np.playing
    s.quick_connect_release()
    assert not s.qc_active and not np.playing
    s.now_playing = None
    s.screen = ui_state.SCREEN_LIBRARY
    assert not s.play_pause()


def test_headset_actions():
    s = _playing_state()
    np = s.now_playing
    s.screen = ui_state.SCREEN_HOME
    s.bt_connected = False  # must not trigger the Quick Connect hold
    start = np.index
    s.headset_action("pause")
    assert not np.playing
    s.headset_action("pause")  # AirPod taken out while already paused
    assert not np.playing and not s.qc_active
    s.headset_action("play")
    assert np.playing
    s.headset_action("play")  # headset out of sync: still toggles
    assert not np.playing
    s.headset_action("next")
    assert np.index == (start + 1) % len(np.tracks)
    s.headset_action("previous")
    assert np.index == start and s.screen == ui_state.SCREEN_HOME
    assert s.headset_action("forward") and np.position > 0
    s.now_playing = None
    assert not s.headset_action("play") and s.now_playing is None


def test_headset_ears_pause_and_resume():
    s = _playing_state()
    np = s.now_playing
    for ears, playing in ((None, True), (2, True), (1, False), (0, False), (1, False), (2, True)):
        s.headset_ears(ears)
        assert np.playing is playing, ears
    s.headset_ears(1)
    s.headset_action("play")  # continue with one bud...
    s.headset_ears(1)
    s.headset_action("pause")
    s.headset_ears(2)  # ...a pause by hand is not undone
    assert not np.playing
    s.headset_action("play")
    s.headset_ears(1)
    s.headset_ears(None)  # back in the case, reconnected later: stays paused
    s.headset_ears(2)
    assert not np.playing


def test_reload_library_keeps_background_track():
    real = ui_state.LIBRARY, ui_state.LIBRARY_COVERS, ui_state.LIBRARY_FILES
    demo = ui_state._DEMO_LIBRARY  # fixed data - on the Pi LIBRARY is whatever was synced
    old = (demo, [{"cover": None, "tracks": [None] * len(t)} for _, t in demo], [[None] * len(t) for _, t in demo])
    ui_state.LIBRARY, ui_state.LIBRARY_COVERS, ui_state.LIBRARY_FILES = old
    orig = ui_state.reload_library

    def fake(order):
        def f():
            ui_state.LIBRARY = [old[0][i] for i in order]
            ui_state.LIBRARY_COVERS = [old[1][i] for i in order]
            ui_state.LIBRARY_FILES = [old[2][i] for i in order]
        return f
    try:
        s = _playing_state()
        s.now_playing.skip(1)
        s.note_now_playing()
        title = s.now_playing.current()[0]
        ui_state.reload_library = fake([2, 0])  # playlist moved from index 0 to 1
        s.reload_library()
        assert (s.now_playing.playlist_idx, s.now_playing.index) == (1, 1) == s.last_played
        assert s.now_playing.current()[0] == title
        s.now_playing.current_file(), s.home_items()
        ui_state.LIBRARY, ui_state.LIBRARY_COVERS, ui_state.LIBRARY_FILES = old
        s.now_playing.playlist_idx = 0
        s.last_played = (0, 1)
        ui_state.reload_library = fake([2])  # playlist gone
        s.reload_library()
        assert s.now_playing is None and s.last_played is None
        s.home_items()
    finally:
        ui_state.reload_library = orig
        ui_state.LIBRARY, ui_state.LIBRARY_COVERS, ui_state.LIBRARY_FILES = real


def test_now_playing_tick_advances_and_skips():
    s = make_state()
    s.current_playlist_idx = 0
    s.playlist_sel = 0
    s.playlist_open()
    np = s.now_playing
    dur = np.current()[2]
    np.position = dur - 0.001
    np._last_tick -= 1.0  # simulate 1s having passed
    np.tick()
    assert np.index == 1, "should have rolled over to the next track"
    assert np.position == 0.0


def test_now_playing_current_file_matches_library_files_shape():
    s = make_state()
    s.current_playlist_idx = 0
    s.playlist_sel = 0
    s.playlist_open()
    np = s.now_playing
    expected = ui_state.LIBRARY_FILES[np.playlist_idx][np.index]
    assert np.current_file() == expected
    # LIBRARY_FILES must be indexable exactly like LIBRARY (same playlist/track
    # shape) - a length mismatch here would raise IndexError instead of
    # silently returning the wrong track's file, so len() equality is the
    # actual property worth asserting, not just "some value came back".
    assert len(ui_state.LIBRARY_FILES) == len(ui_state.LIBRARY)
    assert len(ui_state.LIBRARY_FILES[np.playlist_idx]) == len(ui_state.LIBRARY[np.playlist_idx][1])


def test_encoder_mode_toggles_skip_volume():
    s = make_state()
    s.current_playlist_idx = 0
    s.playlist_sel = 0
    s.playlist_open()
    np = s.now_playing
    assert np.encoder_mode == ui_state.ENCODER_MODE_SKIP
    assert np.toggle_encoder_mode() == ui_state.ENCODER_MODE_VOLUME
    assert np.encoder_mode == ui_state.ENCODER_MODE_VOLUME
    assert np.toggle_encoder_mode() == ui_state.ENCODER_MODE_SKIP


def test_scrub_clamps_within_current_track_and_never_skips():
    s = make_state()
    s.current_playlist_idx = 0
    s.playlist_sel = 0
    s.playlist_open()
    np = s.now_playing
    dur = np.current()[2]
    start_index = np.index

    np.position = 1.0
    np.scrub(-1)  # would go negative without clamping
    assert np.position == 0.0
    assert np.index == start_index, "scrub must never roll over to another track"

    np.position = dur - 1.0
    np.scrub(1)  # would exceed the track's own duration without clamping
    assert np.position == dur
    assert np.index == start_index


def test_toggle_setting():
    s = make_state()
    before = s.settings.get("connectivity", "wifi")
    s.settings.set("connectivity", "wifi", not before)
    assert s.settings.get("connectivity", "wifi") == (not before)


def test_settings_navigation_and_activation():
    s = make_state()
    s.screen = ui_state.SCREEN_SETTINGS_ROOT
    s.settings_root_sel = 1  # "led"
    s.settings_root_open()
    assert s.settings_category == "led"
    assert s.screen == ui_state.SCREEN_SETTINGS_DETAIL

    items = ui_state.SETTINGS_ITEMS["led"]
    toggle_idx = next(i for i, it in enumerate(items) if it["key"] == "enabled")
    s.settings_detail_sel = toggle_idx
    before = s.settings.get("led", "enabled")
    s.settings_detail_activate()
    assert s.settings.get("led", "enabled") == (not before)

    s.back()
    assert s.screen == ui_state.SCREEN_SETTINGS_ROOT
    s.back()
    assert s.screen == ui_state.SCREEN_HOME


def test_stepper_wraps():
    s = make_state()
    s.settings.set("display", "brightness", 5)
    s.settings_category = "display"
    idx = next(i for i, it in enumerate(ui_state.SETTINGS_ITEMS["display"]) if it["key"] == "brightness")
    s.settings_detail_sel = idx
    s.settings_detail_activate()
    assert s.settings.get("display", "brightness") == 1, "stepper should wrap from max back to min"


def test_choice_cycles():
    s = make_state()
    s.settings.set("led", "mode", "static")
    s.settings_category = "led"
    idx = next(i for i, it in enumerate(ui_state.SETTINGS_ITEMS["led"]) if it["key"] == "mode")
    s.settings_detail_sel = idx
    s.settings_detail_activate()
    assert s.settings.get("led", "mode") == "battery"
    s.settings_detail_activate()
    assert s.settings.get("led", "mode") == "static"


def test_wifi_scan_done_keeps_selection_on_same_ssid_across_a_rescan():
    # main.py periodically re-triggers wifi_scan() while the user just sits on
    # the list (WIFI_RESCAN_INTERVAL) - the list can reorder or gain/lose
    # entries between rescans, so the highlighted network must track the SSID
    # the user was actually on, not the raw index.
    s = make_state()
    s.start_wifi_scan()
    s.wifi_scan_done([
        {"ssid": "Alpha", "signal": 50, "secured": False},
        {"ssid": "Bravo", "signal": 90, "secured": True},
    ])
    s.wifi_scan_sel = 1  # "Bravo"

    # a rescan reorders (Bravo's signal dropped) and adds a new, stronger network
    s.wifi_scan_done([
        {"ssid": "Charlie", "signal": 95, "secured": True},
        {"ssid": "Bravo", "signal": 40, "secured": True},
        {"ssid": "Alpha", "signal": 50, "secured": False},
    ])
    assert s.wifi_scan_networks[s.wifi_scan_sel]["ssid"] == "Bravo"

    # Bravo disappears entirely -> falls back to the top of the list, not a crash
    s.wifi_scan_done([{"ssid": "Alpha", "signal": 50, "secured": False}])
    assert s.wifi_scan_sel == 0


def test_wifi_password_wheel_compose_and_backspace():
    s = make_state()
    s.start_wifi_password_entry("Cafe WLAN")
    assert s.screen == ui_state.SCREEN_WIFI_PASSWORD

    s.wifi_password_rotate(-1)  # wrap backwards from index 0 to the last char
    assert s.wifi_password_char_idx == len(ui_state.WIFI_CHARSET) - 1
    s.wifi_password_rotate(1)
    assert s.wifi_password_char_idx == 0

    for _ in range(ui_state.WIFI_CHARSET.index("h")):
        s.wifi_password_rotate(1)
    s.wifi_password_confirm_char()
    assert s.wifi_password_text() == "h"
    assert s.wifi_password_char_idx == 0, "wheel resets to the start for the next character"

    s.wifi_password_backspace()
    assert s.wifi_password_text() == ""
    s.wifi_password_backspace()  # backspacing an empty password must not raise
    assert s.wifi_password_text() == ""


def test_wifi_password_submit_returns_ssid_and_password():
    s = make_state()
    s.start_wifi_password_entry("Cafe WLAN")
    s.wifi_password_chars = list("hunter2")
    ssid, password = s.wifi_password_submit()
    assert (ssid, password) == ("Cafe WLAN", "hunter2")
    assert s.wifi_connect_status == "connecting"


def test_wifi_password_submit_blocks_while_already_connecting_but_allows_retry_after_error():
    # Regression: pressing Play/Pause repeatedly while a connect attempt was
    # still in flight (or after it failed silently, before render_wifi_password
    # showed any feedback for that) looked like the button did nothing -
    # confirmed live. A second submit while "connecting" must no-op...
    s = make_state()
    s.start_wifi_password_entry("Cafe WLAN")
    s.wifi_password_chars = list("hunter2")
    assert s.wifi_password_submit() == ("Cafe WLAN", "hunter2")
    assert s.wifi_password_submit() is None, "must not resubmit while a connect is already in flight"

    # ...but once that attempt reports an error, a retry must work again.
    s.wifi_connect_done(False, "Verbindung fehlgeschlagen")
    assert s.wifi_connect_status == "error"
    assert s.wifi_password_submit() == ("Cafe WLAN", "hunter2")


def test_wifi_password_wheel_ignores_input_while_connecting_or_error():
    # Rotating/confirming/backspacing while the "Verbinde..."/error feedback is
    # on screen (not the letter wheel) would silently mutate a password the
    # user can't see being edited - guard against that class of surprise.
    s = make_state()
    s.start_wifi_password_entry("Cafe WLAN")
    s.wifi_password_chars = list("ab")
    s.wifi_password_submit()  # -> "connecting"

    s.wifi_password_rotate(1)
    s.wifi_password_confirm_char()
    s.wifi_password_backspace()
    assert s.wifi_password_text() == "ab", "wheel input must be ignored while connecting"

    s.wifi_connect_done(False, "Verbindung fehlgeschlagen")
    s.wifi_password_confirm_char()
    assert s.wifi_password_text() == "ab", "wheel input must be ignored on the error screen too"


def test_playlist_manage_exclude_toggles():
    s = make_state()
    s.start_playlist_manage()
    name = ui_state.LIBRARY[s.playlist_manage_sel][0]
    s.playlist_manage_open()
    assert not s.playlist_manage_is_excluded()
    s.playlist_manage_detail_select()  # row 0 ("exclude") - toggles on
    assert s.playlist_manage_is_excluded()
    assert name in s.settings.get("sync", "excluded_playlists")
    s.playlist_manage_detail_select()  # toggles back off
    assert not s.playlist_manage_is_excluded()
    assert name not in s.settings.get("sync", "excluded_playlists")


def test_playlist_manage_delete_requires_confirmation():
    # Only exercises the confirm-arming step, not an actual delete -
    # sync_youtube.delete_playlist() touches real paths on disk (MUSIC_DIR/
    # library.json next to sync_youtube.py, not a tmp path), which isn't safe
    # to run from a unit test.
    s = make_state()
    s.start_playlist_manage()
    s.playlist_manage_open()
    s.playlist_manage_detail_move(1)  # row 1 = "delete"
    assert s.playlist_manage_detail_items()[s.playlist_manage_detail_sel]["key"] == "delete"
    assert not s.playlist_manage_confirm_delete
    s.playlist_manage_detail_select()  # first press only arms confirmation
    assert s.playlist_manage_confirm_delete
    assert s.screen == ui_state.SCREEN_PLAYLIST_MANAGE_DETAIL, "must not navigate away without a second press"


def test_account_unlink_requires_confirmation():
    sy = ui_state.sync_youtube
    orig = sy.is_account_linked, sy.unlink_account
    calls = []
    sy.is_account_linked, sy.unlink_account = (lambda: True), (lambda: calls.append(1))
    try:
        s = make_state()
        s.settings.set("sync", "account_linked", True)
        s.settings_category = "sync"
        s._settings_action("account")
        assert s.sync_confirm_unlink and not calls, "first press only arms"
        s.settings_detail_move(1)
        assert not s.sync_confirm_unlink, "moving away disarms"
        s._settings_action("account")
        s._settings_action("account")
        assert calls == [1] and not s.settings.get("sync", "account_linked")
    finally:
        sy.is_account_linked, sy.unlink_account = orig


def test_quick_connect_release_before_threshold_cancels():
    s = make_state()
    s.quick_connect_press()
    assert s.qc_active and s.qc_phase == "hold"
    s.quick_connect_release()
    assert not s.qc_active
    assert s.qc_phase is None


def test_quick_connect_threshold_without_known_device_fails_fast():
    s = make_state()
    s.settings.set("connectivity", "last_bt_device", None)
    s.last_played = (0, 0)  # a song exists, but no device - should still fail
    s.quick_connect_press()
    s._qc_started_at -= ui_state.QUICK_CONNECT_HOLD_S  # simulate the full hold elapsing
    assert s.quick_connect_tick() is True
    mac = s.quick_connect_start()
    assert mac is None
    assert s.qc_phase == "error"
    assert s.qc_error == "Kein Gerät"


def test_quick_connect_threshold_without_last_played_fails_fast():
    s = make_state()
    s.settings.set("connectivity", "last_bt_device", "AA:BB:CC:DD:EE:FF")
    s.last_played = None
    s.quick_connect_press()
    s._qc_started_at -= ui_state.QUICK_CONNECT_HOLD_S
    s.quick_connect_tick()
    mac = s.quick_connect_start()
    assert mac is None
    assert s.qc_error == "Kein Song"


def test_quick_connect_success_resumes_last_played_track():
    s = make_state()
    s.settings.set("connectivity", "last_bt_device", "AA:BB:CC:DD:EE:FF")
    s.last_played = (0, 1)
    s.quick_connect_press()
    s._qc_started_at -= ui_state.QUICK_CONNECT_HOLD_S
    s.quick_connect_tick()
    mac = s.quick_connect_start()
    assert mac == "AA:BB:CC:DD:EE:FF"
    assert s.qc_phase == "connecting"

    s.quick_connect_done(True)
    assert s.screen == ui_state.SCREEN_PLAYING
    assert (s.now_playing.playlist_idx, s.now_playing.index) == (0, 1)
    assert not s.qc_active


def test_quick_connect_failure_shows_error_then_auto_dismisses():
    s = make_state()
    s.settings.set("connectivity", "last_bt_device", "AA:BB:CC:DD:EE:FF")
    s.last_played = (0, 0)
    s.quick_connect_press()
    s._qc_started_at -= ui_state.QUICK_CONNECT_HOLD_S
    s.quick_connect_tick()
    s.quick_connect_start()

    s.quick_connect_done(False, "Verbindung fehlgeschlagen")
    assert s.qc_active and s.qc_phase == "error"
    assert s.qc_error == "Verbindung fehlgeschlagen"
    assert s.quick_connect_error_tick() is False, "must not dismiss before QUICK_CONNECT_ERROR_S elapses"

    s._qc_error_at -= ui_state.QUICK_CONNECT_ERROR_S
    assert s.quick_connect_error_tick() is True
    assert not s.qc_active
    assert s.qc_phase is None


def test_last_played_survives_a_simulated_reboot():
    path = os.path.join(tempfile.gettempdir(), "test_settings_reboot.json")
    if os.path.exists(path):
        os.remove(path)

    s1 = ui_state.UIState(Settings(path=path))
    s1.current_playlist_idx = 0
    s1.playlist_sel = 1
    s1.playlist_open()
    assert s1.last_played == (0, 1)

    # New UIState + Settings instance against the same file, as a fresh
    # process after a reboot would create - last_played must still be there.
    s2 = ui_state.UIState(Settings(path=path))
    assert s2.last_played == (0, 1)


def test_last_played_out_of_range_after_resync_is_ignored():
    path = os.path.join(tempfile.gettempdir(), "test_settings_stale.json")
    if os.path.exists(path):
        os.remove(path)

    settings = Settings(path=path)
    # simulate a value left over from before a re-sync shrank the library -
    # an index this far out of bounds can't come from a real playlist_open()
    settings.set("playback", "last_played", [0, 999999])
    s = ui_state.UIState(settings)
    assert s.last_played is None, "an out-of-range stored index must not crash home_items()/home_open()"


def test_note_now_playing_tracks_manual_skip():
    # Real bug: last_played was only ever set once, in playlist_open() - so
    # Home's "Fortsetzen" tile (and Quick Connect's resume) kept pointing at
    # whichever track was first tapped, forever, even after the user skipped
    # forward. PlaybackSync.sync() (main.py) calls note_now_playing() every
    # tick to fix this - this test drives that same method directly.
    s = make_state()
    s.current_playlist_idx = 0
    s.playlist_sel = 0
    s.playlist_open()
    assert s.last_played == (0, 0)

    s.now_playing.skip(1)
    assert s.last_played == (0, 0), "not updated yet - note_now_playing() hasn't run this tick"
    s.note_now_playing()
    assert s.last_played == (0, 1), "should now follow the skipped-to track, not the first one played"


def test_note_now_playing_tracks_auto_advance_at_track_end():
    s = make_state()
    s.current_playlist_idx = 0
    s.playlist_sel = 0
    s.playlist_open()
    np = s.now_playing
    dur = np.current()[2]
    np.position = dur - 0.001
    np._last_tick -= 1.0  # simulate 1s having passed
    np.tick()  # rolls over to track 1 on its own, same as PlaybackSync.sync() would on mpv idle
    assert np.index == 1

    s.note_now_playing()
    assert s.last_played == (0, 1), "auto-advance must update last_played too, not just manual selection"


def test_note_now_playing_is_a_noop_with_nothing_playing():
    s = make_state()
    assert s.now_playing is None
    s.note_now_playing()  # must not raise just because nothing is playing
    assert s.last_played is None


def test_design_choice_cycles_through_all_designs():
    s = make_state()
    s.settings_category = "display"
    s.settings_detail_sel = next(i for i, it in enumerate(ui_state.SETTINGS_ITEMS["display"])
                                 if it["key"] == "theme")
    values = [v for v, _ in ui_state.THEME_CHOICES]
    seen = []
    for _ in values:
        s.settings_detail_activate()
        seen.append(s.settings.get("display", "theme"))
    assert seen == values[1:] + values[:1]  # every design once, then back to Klassik


def _playing_state():
    s = make_state()
    s.current_playlist_idx = 0
    s.playlist_sel = 0
    s.playlist_open()
    s.now_playing.tracks = s.now_playing.tracks * 3  # shuffle needs > 1 track
    return s


def test_shake_shuffles_once_per_cooldown():
    s = _playing_state()
    skips = []
    s.now_playing.skip = lambda d, shuffle=False: skips.append(shuffle)
    for t in (10.0, 10.1, 10.2, 11.0):  # one shake spans several 0.1 s polls
        s.apply_motion(down_off=90.0, shake=True, now=t)
    assert skips == [True]
    s.apply_motion(down_off=90.0, shake=True, now=10.0 + ui_state.SHAKE_COOLDOWN_S)
    assert skips == [True, True]


def test_face_down_pauses_and_turning_back_resumes():
    s = _playing_state()
    assert s.apply_motion(down_off=2.0, shake=False, now=0.0)
    assert not s.now_playing.playing
    s.apply_motion(down_off=2.0, shake=False, now=0.1)  # still down: stays paused
    assert not s.now_playing.playing
    assert s.apply_motion(down_off=90.0, shake=False, now=0.2)
    assert s.now_playing.playing


def test_tilted_face_down_pauses_after_a_delay():
    def pause_time(off):
        s = _playing_state()
        for i in range(60):
            s.apply_motion(down_off=off, shake=False, now=100 + i * 0.1)
            if not s.now_playing.playing:
                return round(i * 0.1, 1)
    assert pause_time(0.0) == pause_time(5.0) == 0.0, "within +-5 deg: at once"
    assert pause_time(25.0) == 1.5, "halfway out: half the wait"
    assert pause_time(45.0) == 3.0, "furthest out: 3 s at most"
    assert pause_time(46.0) is None, "not face-down any more"


def test_flip_wait_restarts_and_ignores_shaky_readings():
    s = _playing_state()
    s.apply_motion(down_off=45.0, shake=False, now=0.0)
    s.apply_motion(down_off=90.0, shake=False, now=2.0)  # turned away: wait starts over
    s.apply_motion(down_off=45.0, shake=False, now=2.5)
    s.apply_motion(down_off=45.0, shake=False, now=5.4)
    assert s.now_playing.playing
    s.apply_motion(down_off=None, shake=False, now=5.45)  # moving: angle unknown, wait keeps running
    s.apply_motion(down_off=45.0, shake=False, now=5.5)
    assert not s.now_playing.playing
    s.apply_motion(down_off=None, shake=False, now=5.6)
    assert not s.now_playing.playing, "a bump must not resume"


def test_turning_back_does_not_resume_a_manual_pause():
    s = _playing_state()
    s.now_playing.toggle()  # user paused by button
    s.apply_motion(down_off=2.0, shake=False, now=0.0)
    s.apply_motion(down_off=90.0, shake=False, now=0.1)
    assert not s.now_playing.playing


def test_motion_features_respect_settings():
    s = _playing_state()
    s.settings.set("motion", "flip_to_pause", False)
    s.settings.set("motion", "shake_to_shuffle", False)
    assert not s.apply_motion(down_off=2.0, shake=True, now=0.0)
    assert s.now_playing.playing


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"OK  {t.__name__}")
    print(f"\n{len(tests)} tests passed")
