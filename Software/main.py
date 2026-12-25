"""Main UI loop for the front display (GC9A01), driven by ButtonBox + QMI8658A."""
import os
import signal
import threading
import time

import numpy as np
import board
import digitalio
import fourwire
import displayio
import adafruit_gc9a01a

import player
import podcast_web
import podcasts
import ui_state
import ui_render
import connectivity
import sync_youtube
from buttonbox import ButtonBox, ThreadedPoller
from headset import HeadsetButtons
from battery_eta import DrainEstimator
from battery_log import BatteryLog
from power_button import PowerButton, LowBatteryMonitor, IdleShutdownTimer, trigger_shutdown
from settings import Settings
from qmi8658 import QMI8658, magnitude, SHAKE_THRESHOLD_G, FLIP_STILL_G
from max17048 import MAX17048
from rt9466 import RT9466
import charge_control
import led_status

# Real per-frame cost measured on-device: ~83ms (37ms render + 46ms SPI push,
# see journalctl -u mp3player.service). The previous 250ms value was an
# untested guess and throttled the disc animation to a choppy 4fps despite
# the hardware comfortably sustaining ~10fps - set close to the real floor,
# not the old guess.
PLAYING_REDRAW_INTERVAL = 0.1
MOTION_POLL_INTERVAL = 0.1
BT_REDRAW_INTERVAL = 0.5  # catches scan/pair completion without needing a button press
WIFI_REDRAW_INTERVAL = 0.5  # same reasoning, for WifiWorker's scan/connect
WIFI_RESCAN_INTERVAL = 6  # re-scan periodically while sitting on the WLAN list, so a
                          # network that wasn't broadcasting yet (e.g. a phone hotspot
                          # just switched on) shows up without leaving and re-entering
SYNC_REDRAW_INTERVAL = 0.5  # same reasoning - device-flow poll / download progress land via SyncWorker
QUICK_CONNECT_REDRAW_INTERVAL = 0.1  # animates the hold-ring, and catches BTWorker's async "connecting"->"error" -
                                      # the success case is already caught by the state.screen change below
ANIM_REDRAW_INTERVAL = 0.05  # design animations (Pixelhaus camera flight) - effectively "as fast
                             # as the SPI push allows"; ui_render.animating() is False otherwise
BATTERY_POLL_INTERVAL = 5  # plugging in should show a reaction, and a nearly empty cell can sag fast under load
AUTO_SYNC_COOLDOWN_S = 3 * 3600  # "Auto-Sync bei Ladegeraet": the 80% limit toggles charging on/off by
                                 # itself - without a cooldown every re-enable would start another sync
STATUS_POLL_INTERVAL = 10  # WLAN/BT "connected" check - cheap nmcli/bluetoothctl queries, no scan involved
WIFI_AUTO_OFF_S = 180  # turn WiFi radio off after this long without a button/encoder event


def init_display():
    displayio.release_displays()
    backlight = digitalio.DigitalInOut(board.D13)
    backlight.direction = digitalio.Direction.OUTPUT
    backlight.value = True
    spi = board.SPI()
    display_bus = fourwire.FourWire(
        # chip_select=None: the spi0 kernel driver already owns GPIO8 as its CS
        # ("spi0 CS0" in gpioinfo) and toggles it per transfer - claiming it
        # again here fails with EBUSY on current kernels.
        spi, command=board.D24, chip_select=None, reset=board.D25, baudrate=24000000
    )
    # adafruit_gc9a01a.GC9A01A(...) runs the chip's power-on/gamma/sleep-out/
    # COLMOD/MADCTL init sequence over display_bus - that's the only thing it's
    # still used for below (see FrameSink). Keep the returned object alive so
    # it isn't garbage-collected/released, even though nothing reads its
    # root_group after this.
    # auto_refresh=False: Blinka's displayio starts a daemon thread at import time
    # that re-composes and pushes each registered display's root group over this
    # same SPI bus/CS/DC. FrameSink.push() writes from the main thread with no
    # lock, so with the default auto_refresh=True the two can interleave raw SPI
    # transactions (the first full refresh of the empty splash group takes
    # ~700-900ms in pure Python, right when the first real frame lands at boot).
    display = adafruit_gc9a01a.GC9A01A(display_bus, width=240, height=240, auto_refresh=False)
    return display_bus, display, backlight


CMD_CASET = 0x2A  # column address set
CMD_RASET = 0x2B  # row address set
CMD_RAMWR = 0x2C  # memory write


class FrameSink:
    """Pushes rendered PIL frames straight to the display over SPI, bypassing
    displayio's Bitmap/TileGrid/ColorConverter machinery entirely.

    History (see NOTES_FOR_PER.md): the old OnDiskBitmap path re-read every pixel
    from disk each frame (~700-900ms/frame). Moving to an in-RAM Bitmap written
    pixel-by-pixel via bitmap[i]=value was STILL ~700-900ms/frame, because
    Bitmap.__setitem__ allocates a fresh Area() and recomputes the dirty rect on
    every single call. A bulk buffer write into the Bitmap fixed THAT (down to a
    few ms) - but displayio still has to walk the whole dirty bitmap pixel-by-pixel
    in pure Python (TileGrid._fill_area(), confirmed in Adafruit_Blinka_Displayio's
    source) to compose it back out over SPI on every refresh. That's a second,
    separate slow Python loop inside displayio itself, unavoidable as long as
    anything goes through Bitmap/TileGrid/Group.

    Real fix: skip displayio's composition layer completely. FourWire.send(command,
    data) is a public method (confirmed in the installed fourwire package) that
    does a raw SPI command+data transfer with correct CS/DC handling - exactly
    what a bare-metal/Arduino GC9A01 driver does. Standard MIPI DBI command set
    (same numbering as ILI9341/ST7789/GC9A01): 0x2A/0x2B set the column/row
    address window, 0x2C streams raw pixel bytes into it. The chip is already
    configured for RGB565 by adafruit_gc9a01a's init sequence, so this only
    needs to send bytes - no separate reinit.
    """

    def __init__(self, display_bus, width=240, height=240):
        self.bus = display_bus
        self.width = width
        self.height = height
        self._caset = bytes([0, 0, (width - 1) >> 8, (width - 1) & 0xFF])
        self._raset = bytes([0, 0, (height - 1) >> 8, (height - 1) & 0xFF])

    def push(self, img):
        arr = np.asarray(img.convert("RGB"), dtype=np.uint16)
        rgb565 = (((arr[..., 0] & 0xF8) << 8) | ((arr[..., 1] & 0xFC) << 3) | (arr[..., 2] >> 3))
        # Big-endian (MSB first) on the wire - standard for this display family.
        # If colors come out wrong (swapped/garbled, as opposed to just a plain
        # wrong hue), switch this to "<u2" instead.
        pixel_bytes = rgb565.astype(">u2").tobytes()
        self.bus.send(CMD_CASET, self._caset)
        self.bus.send(CMD_RASET, self._raset)
        self.bus.send(CMD_RAMWR, pixel_bytes)


class SyncWorker:
    """Runs the slow network parts of sync_youtube in a background thread so button
    polling keeps working while we wait on a device-flow approval or a download.
    Communicates back via plain attribute writes on `state` - no lock, acceptable
    for this simple read-mostly-render / write-mostly-worker pattern in CPython."""

    def __init__(self, state):
        self.state = state
        self._thread = None

    def start_login_poll(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._login_poll_loop, daemon=True)
        self._thread.start()

    def _login_poll_loop(self):
        info = self.state.sync_login_info
        if not info:
            return
        interval = info.get("interval", 5)
        while self.state.sync_login_info is info:
            time.sleep(interval)
            if self.state.sync_login_info is not info:
                return
            self.state.poll_sync_login()
            if self.state.sync_login_info is None:
                return

    def start_sync(self):
        """False if the worker is still busy (sync running, login pending)."""
        if self._thread and self._thread.is_alive():
            return False
        self.state.sync_running = True
        self._thread = threading.Thread(target=self._sync_loop, daemon=True)
        self._thread.start()
        return True

    def _sync_loop(self):
        # Reset here, not only in ui_state.start_sync_now(): the auto-sync on
        # plugging in starts a sync without going through that screen.
        self.state.sync_progress = (0, 1, "")
        self.state.sync_error = None
        self.state.sync_unavailable = 0
        try:
            excluded = self.state.settings.get("sync", "excluded_playlists")
            if not sync_youtube.wifi_ok_for_sync():
                raise RuntimeError("Mobilfunk-Verbindung erkannt, Sync uebersprungen")
            # Podcasts first: quick, and no YouTube rate limit can cut them off.
            self.state.sync_stage = "podcasts"
            pod_failed = podcasts.sync(self.state.sync_progress_callback, excluded=excluded)
            self.state.sync_stage = "music"
            self.state.sync_progress = (0, 1, "")
            self.state.library_stale = True
            failed, unavailable, total = [], (), 0
            if sync_youtube.is_account_linked() or not podcasts.load():
                failed, unavailable, total = sync_youtube.sync_library(self.state.sync_progress_callback,
                                                                       excluded=excluded)
            else:
                self.state.sync_progress_callback(1, 1, "")  # podcasts only, no YouTube account
            self.state.sync_unavailable = len(unavailable)
            if pod_failed:
                self.state.sync_error = f"Podcast {pod_failed[0][0]}: {pod_failed[0][1][:80]}"
            if failed:
                self.state.sync_error = f"{len(failed)} von {total} Liedern fehlgeschlagen: {failed[0][1][:80]}"
            print(f"Sync fertig: {total} Eintraege, {len(failed)} fehlgeschlagen, "
                  f"{len(unavailable)} Lieder nicht verfuegbar, {len(pod_failed)} Podcast-Fehler", flush=True)
        except Exception as e:
            # Not just RuntimeError: anything else (network timeout, unexpected
            # yt-dlp output) used to kill this thread silently.
            self.state.sync_error = str(e)
            print(f"Sync abgebrochen: {type(e).__name__}: {e}", flush=True)
        finally:
            # library.json is written per track, so even an aborted sync has
            # something new to show. Reloaded by the main loop, not here: background
            # music and the renderer index LIBRARY.
            self.state.library_stale = True
            # an expired login unlinks the token mid-sync - keep the "Konto" row honest
            self.state.settings.set("sync", "account_linked", sync_youtube.is_account_linked())
            self.state.sync_running = False


class BTWorker:
    """Runs bluetooth scan/pair in a background thread - same reasoning as
    SyncWorker above: both block for seconds and must not freeze button polling."""

    def __init__(self, state):
        self.state = state
        self._thread = None

    def start_scan(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._scan, daemon=True)
        self._thread.start()

    def _scan(self):
        devices = connectivity.bluetooth_scan()
        self.state.bt_scan_done(devices)

    def start_pair(self, mac):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._pair, args=(mac,), daemon=True)
        self._thread.start()

    def _pair(self, mac):
        success, error = connectivity.bluetooth_pair(mac)
        if success:
            self.state.settings.set("connectivity", "last_bt_device", mac)
        self.state.bt_pair_done(success, error)

    def start_device_action(self, action, mac):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._device_action, args=(action, mac), daemon=True)
        self._thread.start()

    def _device_action(self, action, mac):
        fn = {"connect": connectivity.bluetooth_connect,
              "disconnect": connectivity.bluetooth_disconnect,
              "remove": connectivity.bluetooth_remove}[action]
        success, error = fn(mac)
        if success and action == "connect":
            self.state.settings.set("connectivity", "last_bt_device", mac)
        self.state.bt_device_action_done(success, error)

    def start_quick_connect(self, mac):
        """Home screen's "hold Play/Pause" gesture (see ui_state.quick_connect_*) -
        same background-thread reasoning as start_device_action, just a different
        completion callback (resumes playback instead of returning to the BT menu)."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._quick_connect, args=(mac,), daemon=True)
        self._thread.start()

    def _quick_connect(self, mac):
        success, error = connectivity.bluetooth_connect(mac)
        self.state.quick_connect_done(success, error)


class StatusWorker:
    """Polls WLAN/BT "connected" status in a background thread - connectivity.py's
    own docstrings warn these shell out to nmcli/bluetoothctl (D-Bus round trips,
    wifi_known_connections() alone makes one extra nmcli call per saved profile),
    too slow to call from the render loop (same reasoning as SyncWorker/BTWorker
    above - this project has already been bitten by exactly this class of bug,
    see PlaybackSync's docstring)."""

    def __init__(self, state):
        self.state = state
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            self.state.wifi_connected = any(n["connected"] for n in connectivity.wifi_known_connections())
            self.state.bt_connected = any(d["connected"] for d in connectivity.bluetooth_known_devices())
            self.state.status_polled = True
            time.sleep(STATUS_POLL_INTERVAL)


class WifiWorker:
    """Runs WiFi scan/connect in a background thread - same reasoning as BTWorker."""

    def __init__(self, state):
        self.state = state
        self._thread = None

    def start_scan(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._scan, daemon=True)
        self._thread.start()

    def _scan(self):
        networks = connectivity.wifi_scan()
        self.state.wifi_scan_done(networks)

    def start_connect(self, ssid, password):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._connect, args=(ssid, password), daemon=True)
        self._thread.start()

    def _connect(self, ssid, password):
        success, error = connectivity.wifi_connect(ssid, password)
        self.state.wifi_connect_done(success, error)

    def start_device_action(self, action, ssid):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._device_action, args=(action, ssid), daemon=True)
        self._thread.start()

    def _device_action(self, action, ssid):
        fn = {"connect": connectivity.wifi_connect_known,
              "disconnect": connectivity.wifi_disconnect,
              "remove": connectivity.wifi_forget}[action]
        success, error = fn(ssid)
        self.state.wifi_device_action_done(success, error)

    def start_wake(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._wake, daemon=True)
        self._thread.start()

    def _wake(self):
        connectivity.wifi_set_enabled(False)
        connectivity.wifi_set_enabled(True)
        known = self.state.wifi_known_networks
        if known:
            success, error = connectivity.wifi_connect_known(known[0]["name"])
        else:
            success, error = True, None
        self.state.wifi_wake_done(success, error)


class PlaybackSync:
    """Keeps the real mpv player (see player.py) in sync with ui_state.NowPlaying
    - which track is loaded, play/pause, and position - falling back to
    NowPlaying's own simulated tick() when the current track has no real
    downloaded file (demo library, or one a sync skipped/hasn't reached yet).

    Loading a NEW track runs on a background thread, unlike the plain
    position()/pause()/resume() polling below: the very first play() this
    process ever does has to spawn mpv itself and wait for its IPC socket to
    appear (player.py's AudioPlayer._ensure_started()), which can take ~1-2s
    on this hardware - confirmed live to freeze the whole render loop and
    button polling for that long when run inline, which looked exactly like
    the app hanging. AudioPlayer._command() is lock-protected, so this thread
    and the main-thread polling below can't corrupt each other's IPC traffic
    by talking to mpv at the same time."""

    def __init__(self, audio_player):
        self.player = audio_player
        self._track_key = None
        self._pending_key = None  # track_key currently loading on the background thread
        self._playing = None
        self._thread = None

    def _reset(self):
        if self._track_key is not None or self._pending_key is not None:
            self.player.stop()
            podcasts.save_positions()
        self._track_key = None
        self._pending_key = None
        self._playing = None

    def _load(self, file_path, track_key, playing, start):
        print(f"[playback] _load starting: track_key={track_key} file={file_path!r} playing={playing}", flush=True)
        try:
            self.player.play(file_path, start=start)
            print(f"[playback] play() returned OK for {track_key}", flush=True)
            if not playing:
                self.player.pause()
            self._track_key = track_key
        except Exception as e:
            print(f"[playback] _load EXCEPTION for {track_key}: {type(e).__name__}: {e}", flush=True)
            raise
        finally:
            # Clear the pending marker even if play() raised (e.g. mpv's
            # connection genuinely dropped) - otherwise sync() would treat this
            # track_key as "still loading" forever and never retry it.
            self._pending_key = None

    def sync(self, state):
        state.note_now_playing()

        np = state.now_playing
        if np is None:
            self._reset()
            return

        file_path = np.current_file()
        if not file_path or not os.path.exists(file_path):
            self._reset()
            np.tick(shuffle=state.shuffle)  # demo/no-file track - keep the old simulated behavior
            return

        track_key = file_path  # not the indices: a sync may renumber playlists mid-song
        if track_key not in (self._track_key, self._pending_key):
            print(f"[playback] sync(): new track_key={track_key}, spawning load thread "
                  f"(prev track_key={self._track_key}, pending={self._pending_key})", flush=True)
            self._pending_key = track_key
            self._playing = np.playing
            podcasts.save_positions()  # of the episode being left, if it was one
            start = podcasts.resume_position(file_path, np.current()[2]) if podcasts.is_episode(file_path) else 0
            np.position = start
            self._thread = threading.Thread(target=self._load, args=(file_path, track_key, np.playing, start),
                                            daemon=True)
            self._thread.start()
            return
        if track_key == self._pending_key:
            return  # still loading in the background - nothing to poll yet

        if self._playing != np.playing:
            (self.player.resume() if np.playing else self.player.pause())
            self._playing = np.playing
            podcasts.save_positions()

        # A track we believe is loaded (track_key == self._track_key) but that
        # mpv now reports idle for has ended - naturally, or it failed to open,
        # either way there's nothing left to poll a position from - see
        # player.is_idle()'s docstring for why this replaced eof-reached.
        if self.player.is_idle():
            np.skip(1, shuffle=state.shuffle)
            self._track_key = None  # force a fresh loadfile on the next sync() call
            return

        pos = self.player.position()
        if pos is not None:
            np.position = pos
            if podcasts.is_episode(file_path):
                podcasts.remember_position(file_path, pos, np.current()[2])


def handle_event(state, event, worker, bt_worker, wifi_worker, audio_player, knob_held, knob_rotated_while_held):
    screen = state.screen

    if event["type"] == "rotate":
        d = event["direction"]
        if screen == ui_state.SCREEN_HOME:
            state.home_move(d)
        elif screen == ui_state.SCREEN_LIBRARY:
            state.library_move(d)
        elif screen == ui_state.SCREEN_PLAYLIST:
            state.playlist_move(d)
        elif screen == ui_state.SCREEN_PLAYING and state.now_playing:
            np = state.now_playing
            if knob_held:
                # Holding the knob down and turning scrubs the current track,
                # regardless of skip/volume mode - clamped inside the track by
                # NowPlaying.scrub() itself (never wraps to another track).
                np.scrub(d)
                file_path = np.current_file()
                if file_path and os.path.exists(file_path):
                    audio_player.seek(np.position)
            elif np.encoder_mode == ui_state.ENCODER_MODE_VOLUME:
                state.adjust_volume(d)
            else:
                np.skip(d, shuffle=state.shuffle)
        elif screen == ui_state.SCREEN_SETTINGS_ROOT:
            state.settings_root_move(d)
        elif screen == ui_state.SCREEN_SETTINGS_DETAIL:
            state.settings_detail_move(d)
        elif screen == ui_state.SCREEN_BT_MENU:
            state.bt_menu_move(d)
        elif screen == ui_state.SCREEN_BT_DEVICE:
            state.bt_device_move(d)
        elif screen == ui_state.SCREEN_BT_PAIRING:
            state.bt_scan_move(d)
        elif screen == ui_state.SCREEN_WIFI_MENU:
            state.wifi_menu_move(d)
        elif screen == ui_state.SCREEN_WIFI_DEVICE:
            state.wifi_device_move(d)
        elif screen == ui_state.SCREEN_WIFI_SCAN:
            state.wifi_scan_move(d)
        elif screen == ui_state.SCREEN_WIFI_PASSWORD:
            state.wifi_password_rotate(d)
        elif screen == ui_state.SCREEN_PLAYLIST_MANAGE:
            state.playlist_manage_move(d)
        elif screen == ui_state.SCREEN_PLAYLIST_MANAGE_DETAIL:
            state.playlist_manage_detail_move(d)
        else:
            return False
        return True

    # The knob's click action on the Playing screen fires on release, not
    # press (every other screen's knob click still fires on button_down
    # below) - it needs to know whether a rotate happened while held (a scrub
    # gesture, handled above) before deciding whether this was actually a
    # plain click (toggle skip/volume mode) or not.
    if event["type"] == "button_up" and event["name"] == "knob":
        if screen == ui_state.SCREEN_PLAYING and state.now_playing and not knob_rotated_while_held:
            new_mode = state.now_playing.toggle_encoder_mode()
            state.led_mode_cue = {"mode": new_mode, "ts": time.time()}
            return True
        return False

    # Home's "hold Play/Pause" Quick Connect gesture - releasing early cancels it
    # (see ui_state.quick_connect_release), releasing once it's past "hold" is a
    # no-op there, so this can't interfere with a completed/failed attempt.
    if event["type"] == "button_up" and event["name"] == "play_pause" and screen == ui_state.SCREEN_HOME:
        if state.qc_active:
            state.quick_connect_release()
            return True
        return False

    if event["type"] != "button_down":
        return False
    name = event["name"]

    if name == "knob":
        if screen == ui_state.SCREEN_PLAYING and state.now_playing:
            return False  # deferred to button_up above
        elif screen == ui_state.SCREEN_HOME:
            state.home_open()
        elif screen == ui_state.SCREEN_LIBRARY:
            state.library_open()
        elif screen == ui_state.SCREEN_PLAYLIST:
            state.playlist_open()
        elif screen == ui_state.SCREEN_SETTINGS_ROOT:
            state.settings_root_open()
        elif screen == ui_state.SCREEN_SETTINGS_DETAIL:
            state.settings_detail_activate()
            if state.screen == ui_state.SCREEN_SYNC_LOGIN:
                worker.start_login_poll()
            elif state.screen == ui_state.SCREEN_SYNC_PROGRESS:
                worker.start_sync()
        elif screen == ui_state.SCREEN_BT_MENU:
            state.bt_menu_open()
            if state.screen == ui_state.SCREEN_BT_PAIRING:
                bt_worker.start_scan()
        elif screen == ui_state.SCREEN_BT_DEVICE:
            action = state.bt_device_select()
            if action:
                bt_worker.start_device_action(*action)
        elif screen == ui_state.SCREEN_BT_PAIRING:
            mac = state.bt_scan_select()
            if mac:
                bt_worker.start_pair(mac)
        elif screen == ui_state.SCREEN_WIFI_MENU:
            result = state.wifi_menu_open()
            if state.screen == ui_state.SCREEN_WIFI_SCAN:
                wifi_worker.start_scan()
            elif result == "wake":
                wifi_worker.start_wake()
        elif screen == ui_state.SCREEN_WIFI_DEVICE:
            action = state.wifi_device_select()
            if action:
                wifi_worker.start_device_action(*action)
        elif screen == ui_state.SCREEN_WIFI_SCAN:
            result = state.wifi_scan_select()
            if result:
                wifi_worker.start_connect(*result)
        elif screen == ui_state.SCREEN_WIFI_PASSWORD:
            state.wifi_password_confirm_char()
        elif screen == ui_state.SCREEN_PLAYLIST_MANAGE:
            state.playlist_manage_open()
        elif screen == ui_state.SCREEN_PLAYLIST_MANAGE_DETAIL:
            state.playlist_manage_detail_select()
        else:
            return False
        return True

    if name == "stop":
        return state.stop()

    if name == "play_pause" and screen == ui_state.SCREEN_WIFI_PASSWORD:
        result = state.wifi_password_submit()
        if result:
            wifi_worker.start_connect(*result)
        return True

    if name == "play_pause":
        return state.play_pause()

    if name == "shuffle" and screen == ui_state.SCREEN_WIFI_PASSWORD:
        state.wifi_password_backspace()
        return True

    if name == "shuffle":
        state.shuffle = not state.shuffle
        state.led_mode_cue = {"mode": "shuffle", "ts": time.time()}  # sparkle, see led_status.sparkle_frame
        return True

    return False


# Accel reading when lying flat on the front display, measured on Board 2 (14.12.2026).
# The reference for flip-to-pause: plain -Z would be 5 deg off, the whole instant range.
FACE_DOWN_VECTOR = (0.05, 0.07, -0.97)


def apply_motion_features(state):
    """Poll the IMU and feed shake/face-down into UIState.apply_motion (shuffle with
    cooldown, flip-to-pause with resume). Returns True if a redraw is due."""
    try:
        accel = state.imu.read_accel_g()
    except OSError as e:
        # transient I2C glitch - used to crash the whole app (and any running sync)
        print(f"imu: I2C-Lesefehler, ignoriert: {e}", flush=True)
        return False
    g = magnitude(accel)
    still = abs(g - 1.0) < FLIP_STILL_G  # otherwise it measures the movement, not the angle
    return state.apply_motion(down_off=90.0 - led_status.tilt_deg(accel, FACE_DOWN_VECTOR) if still else None,
                              shake=g > SHAKE_THRESHOLD_G,
                              now=time.monotonic())


drain = DrainEstimator()


def _on_sigterm(*_):
    """Service restart and poweroff both end here: keep the exact podcast position
    instead of the last periodic save, and this session's battery drain. os._exit: as abrupt as without a handler."""
    podcasts.save_positions()
    drain.save()
    os._exit(0)


def main():
    signal.signal(signal.SIGTERM, _on_sigterm)
    settings = Settings()
    display_bus, display, backlight = init_display()
    sink = FrameSink(display_bus)
    buttons = ThreadedPoller(ButtonBox())
    headset_buttons = HeadsetButtons()
    power_button = PowerButton()
    state = ui_state.UIState(settings)
    worker = SyncWorker(state)
    bt_worker = BTWorker(state)
    wifi_worker = WifiWorker(state)
    status_worker = StatusWorker(state)
    playback = PlaybackSync(player.AudioPlayer())
    screen_off = False

    def sleep_screen():
        # Status LEDs follow via "screen_on". Never write led.enabled here: a
        # power-off while the screen slept used to leave it saved as False.
        nonlocal screen_off
        if screen_off:
            return
        screen_off = True
        backlight.value = False

    def wake_screen():
        nonlocal screen_off
        if not screen_off:
            return
        screen_off = False
        backlight.value = True

    try:
        state.imu = QMI8658()
    except Exception as e:
        print(f"QMI8658A nicht verfuegbar, Bewegungs-Features deaktiviert: {e}")
        state.imu = None

    try:
        battery_gauge = MAX17048()
    except Exception as e:
        print(f"MAX17048 nicht verfuegbar, Akkustand-Anzeige deaktiviert: {e}")
        battery_gauge = None

    try:
        charger = RT9466()
    except Exception as e:
        print(f"RT9466 nicht verfuegbar, Ladeleistungs-Anzeige deaktiviert: {e}")
        charger = None

    sink.push(ui_render.render(state))
    last_playing_redraw = time.monotonic()
    last_motion_poll = time.monotonic()
    last_battery_poll = time.monotonic() - BATTERY_POLL_INTERVAL  # fire on the first iteration, not after a full interval
    low_battery = LowBatteryMonitor()
    last_auto_sync = time.monotonic() - AUTO_SYNC_COOLDOWN_S
    on_battery = True
    charge_status = None
    battery_history = BatteryLog()
    last_bt_redraw = time.monotonic()
    last_wifi_redraw = time.monotonic()
    last_wifi_rescan = time.monotonic()
    last_sync_redraw = time.monotonic()
    last_qc_redraw = time.monotonic()
    last_anim_redraw = time.monotonic()
    was_animating = sync_was_running = False
    last_rendered_screen = state.screen
    last_activity = time.monotonic()
    idle_shutdown = IdleShutdownTimer(last_activity)
    last_seen_wifi_connected = state.wifi_connected
    last_seen_bt_connected = state.bt_connected
    knob_held = False
    knob_rotated_while_held = False
    last_led_status = None
    led_write_failed = False
    last_track = None
    podcast_page_open = False

    def on_podcast_change(text):  # called from the web server's thread
        state.podcast_note = text
        state.library_stale = True
        state.sync_requested = True

    podcast_page = podcast_web.PodcastWeb(on_podcast_change)

    while True:
        loop_start = time.monotonic()
        led_status_now = {
            "wifi": led_status.wireless_status(
                settings.get("connectivity", "wifi"), state.wifi_connected,
                state.wifi_connect_status == "connecting"),
            "bt": led_status.wireless_status(
                settings.get("connectivity", "bluetooth"), state.bt_connected,
                state.qc_phase == "connecting" or state.bt_pair_status == "pairing"
                or state.bt_action_status == "working"),
            "mode_cue": state.led_mode_cue,
            "screen_on": not screen_off,  # status LEDs stay dark while the display sleeps
            "charging": state.charging,  # battery LEDs animate
        }
        if state.status_polled and led_status_now != last_led_status:
            try:
                led_status.write_status(led_status_now)
                last_led_status = led_status_now
            except OSError as e:
                if not led_write_failed:  # log once, not every loop
                    print(f"LED-Status nicht schreibbar: {e}", flush=True)
                    led_write_failed = True
        dirty = False
        poll_start = loop_start
        for event in buttons.poll():
            print(f"[{time.monotonic():.3f}] event: {event}", flush=True)
            last_activity = time.monotonic()
            if screen_off:
                wake_screen()
                dirty = True
            if handle_event(state, event, worker, bt_worker, wifi_worker,
                             playback.player, knob_held, knob_rotated_while_held):
                dirty = True
            if event["type"] == "button_down" and event.get("name") == "knob":
                knob_held = True
                knob_rotated_while_held = False
            elif event["type"] == "button_up" and event.get("name") == "knob":
                knob_held = False
            elif event["type"] == "rotate" and knob_held:
                knob_rotated_while_held = True

        # No wake_screen()/last_activity here: pressed with the device in the
        # pocket. Redraw comes from the track_now check below.
        state.headset_ears(headset_buttons.ears)
        for action in headset_buttons.poll():
            print(f"[{time.monotonic():.3f}] headset: {action}", flush=True)
            if state.headset_action(action):
                file_path = state.now_playing.current_file()
                if file_path and os.path.exists(file_path):
                    playback.player.seek(state.now_playing.position)

        # Catches a screen change made by a background worker (SyncWorker,
        # BTWorker) between two of this loop's iterations - the periodic
        # BT_REDRAW_INTERVAL/SYNC_REDRAW_INTERVAL checks below only fire
        # while state.screen is STILL the async one; if a worker thread flips
        # it to a new screen in between, that check stops applying on the
        # very next iteration and the transition itself never gets a redraw
        # (silently stuck showing the old screen forever, confirmed live:
        # device-flow login succeeded and account_linked flipped to true in
        # settings.json, but the "Warte auf Bestaetigung" screen never
        # advanced to Settings). This is the general fix - whatever changed
        # state.screen, redraw once to catch up.
        if state.screen != last_rendered_screen:
            dirty = True
            if state.screen == ui_state.SCREEN_WIFI_SCAN:
                # the knob handler that opened this screen already triggered the
                # first scan - start the rescan clock now so it doesn't also
                # fire an immediate, redundant second one
                last_wifi_rescan = time.monotonic()

        pb_event = power_button.poll()
        if pb_event == "shutdown":
            sink.push(ui_render.render_shutdown(state))
            trigger_shutdown()
            return
        if pb_event == "short_press":
            last_activity = time.monotonic()
            if screen_off:
                wake_screen()
            else:
                sleep_screen()
            dirty = True
        poll_ms = (time.monotonic() - poll_start) * 1000

        now = time.monotonic()

        auto_sleep_s = settings.get("display", "auto_sleep_s")
        if not screen_off and auto_sleep_s and now - last_activity >= auto_sleep_s:
            sleep_screen()

        if idle_shutdown.update(
                now, last_activity,
                busy=bool(state.now_playing and state.now_playing.playing)
                     or bool(worker._thread and worker._thread.is_alive())
                     or bool(state.charging)  # stay on while charging (80%-limit logic needs the Pi)
                     or connectivity.ssh_session_active(),  # don't power off mid-SSH (dev work)
                timeout_s=settings.get("display", "auto_shutdown_s")):
            print("Auto-Abschaltung: zu lange inaktiv", flush=True)
            sink.push(ui_render.render_shutdown(state))
            trigger_shutdown()
            return

        # settings.get(...) itself gates re-firing: once wifi_set_enabled(False)
        # lands, connectivity.wifi = False, so this stops matching on the next
        # iteration - no separate one-shot flag needed. The thread/SSH checks
        # avoid yanking the radio out from under a running sync/login-poll or an
        # active SSH session (e.g. debugging this exact loop over SSH).
        if (settings.get("connectivity", "wifi")
                and now - last_activity >= WIFI_AUTO_OFF_S
                and not (worker._thread and worker._thread.is_alive())
                and not (wifi_worker._thread and wifi_worker._thread.is_alive())
                and not connectivity.ssh_session_active()):
            settings.set("connectivity", "wifi", False)
            threading.Thread(target=connectivity.wifi_set_enabled, args=(False,), daemon=True).start()

        if (state.screen == ui_state.SCREEN_PODCAST_ADD) != podcast_page_open:
            podcast_page_open = not podcast_page_open
            if podcast_page_open:
                try:
                    state.podcast_url = podcast_page.start()
                    state.podcast_error = None if state.podcast_url else "Kein WLAN"
                except OSError as e:
                    state.podcast_error = str(e)
            else:
                podcast_page.stop()
            dirty = True

        # Not while the page is in use - the user may be adding a second one.
        if state.sync_requested and (not podcast_page_open or screen_off) and worker.start_sync():
            state.sync_requested = False
            state.show_notice("Sync gestartet")
            dirty = True

        if state.library_stale:
            state.library_stale = False
            state.reload_library()
            dirty = True

        # Not gated on screen==SCREEN_PLAYING: sync() also has to run right after
        # the user backs out (now_playing goes None) so it notices and stops the
        # real mpv player - otherwise audio keeps playing in the background with
        # the UI back on Home, since nothing else would ever call player.stop().
        playback.sync(state)
        headset_buttons.status = ("Stopped" if state.now_playing is None
                                  else "Playing" if state.now_playing.playing else "Paused")
        track_now = state.now_playing and (state.now_playing.current(), state.now_playing.playing)
        if track_now != last_track:  # e.g. next song while Home shows "Läuft gerade"
            last_track = track_now
            dirty = True
        if state.screen == ui_state.SCREEN_PLAYING and state.now_playing:
            if now - last_playing_redraw >= PLAYING_REDRAW_INTERVAL:
                last_playing_redraw = now
                dirty = True

        if state.imu is not None and now - last_motion_poll >= MOTION_POLL_INTERVAL:
            last_motion_poll = now
            if apply_motion_features(state):
                dirty = True

        if battery_gauge is not None and now - last_battery_poll >= BATTERY_POLL_INTERVAL:
            last_battery_poll = now
            try:
                soc = battery_gauge.read_soc_pct()
                new_pct = round(soc)
                new_vcell = battery_gauge.read_vcell()
            except OSError:
                soc, new_pct = None, state.battery_pct  # transient I2C hiccup - keep the last known value
                new_vcell = None

            new_charging = False
            if charger is not None:
                try:
                    charge_status = charger.read_status()
                    new_charging = charge_status == "charging"
                    on_battery = charge_status == "ready"  # "done" = still plugged in, not draining
                except OSError:
                    new_charging = state.charging

            if soc is not None:
                try:
                    gauge_reset = battery_gauge.take_reset()
                except OSError:
                    gauge_reset = False  # flag stays set, the next poll sees it
                battery_history.update(soc, new_vcell, charge_status, gauge_reset, now)

            if low_battery.update(new_vcell, new_charging, now):
                sink.push(ui_render.render_shutdown(state))
                trigger_shutdown()
                return

            if (new_charging and not state.charging
                    and settings.get("sync", "auto_sync_on_charge")
                    and (sync_youtube.is_account_linked() or podcasts.load())
                    and now - last_auto_sync >= AUTO_SYNC_COOLDOWN_S):
                # Just plugged in - sync in the background, no screen change.
                # A sync already running (manual) makes start_sync() a no-op;
                # the idle-shutdown timer treats the running worker as busy.
                last_auto_sync = now
                print("Auto-Sync: Ladegeraet angesteckt", flush=True)
                if worker.start_sync():
                    state.show_notice("Sync gestartet")
                    wake_screen()
                    last_activity = now
                    dirty = True

            if new_pct != state.battery_pct or new_charging != state.charging:
                state.battery_pct = new_pct
                state.charging = new_charging
                if state.status_ring_visible():
                    dirty = True

            if new_charging and new_vcell is not None and new_pct is not None:
                # Approximation, not a real current measurement (rt9466.py has no
                # ADC/current-monitor read): commanded charge current from the
                # same band charge_control.py's own service already enforces,
                # times measured cell voltage. Close enough while the charger is
                # in constant-current mode (most of 0-80%); tapers optimistic
                # near 100% (real CV-phase current is lower than the ICHG setpoint).
                state.battery_watts = round(new_vcell * charge_control.band_current_ma(new_pct) / 1000.0, 1)
                if state.status_ring_visible():
                    dirty = True
            elif state.battery_watts is not None:
                state.battery_watts = None
                if state.status_ring_visible():
                    dirty = True

            if soc is not None:
                new_eta = drain.update(soc, now, on_battery)
                if new_eta != state.battery_eta_min:
                    state.battery_eta_min = new_eta
                    if state.status_ring_visible():
                        dirty = True

        # StatusWorker (background thread) owns the actual nmcli/bluetoothctl polling -
        # this is just noticing when it changed something, so the ring redraws
        # promptly instead of waiting for some unrelated redraw to catch up.
        if state.wifi_connected != last_seen_wifi_connected or state.bt_connected != last_seen_bt_connected:
            last_seen_wifi_connected = state.wifi_connected
            last_seen_bt_connected = state.bt_connected
            if state.status_ring_visible():
                dirty = True

        # Not gated on bt_scanning/bt_pair_status: the exact moment scanning ends
        # but pairing hasn't started (list is ready, waiting for the user to pick
        # a device) matched NEITHER condition, so the redraw silently stopped
        # firing right when the list first became visible - confirmed live: the
        # screen stayed on "Suche Geraete..." until a button press forced a
        # redraw, which by then had already jumped straight into pairing.
        # SCREEN_BT_DEVICE has the same class of gap for its failure case: a
        # successful connect/disconnect/remove changes state.screen (caught by
        # the last_rendered_screen check above), but an error leaves it on the
        # same screen with only bt_action_status changing.
        if (state.screen in (ui_state.SCREEN_BT_PAIRING, ui_state.SCREEN_BT_DEVICE)
                and now - last_bt_redraw >= BT_REDRAW_INTERVAL):
            last_bt_redraw = now
            dirty = True

        # Same reasoning as the BT case above - WifiWorker's scan/connect run on a
        # background thread and only change wifi_scan_status/wifi_action_status,
        # not necessarily state.screen, while in flight. SCREEN_WIFI_PASSWORD needs
        # this too: a failed connect from there sets wifi_connect_status="error"
        # but stays on the same screen (confirmed live: the "Verbinde..."/error
        # feedback never appeared without this, looking like Play/Pause did nothing).
        if (state.screen in (ui_state.SCREEN_WIFI_MENU, ui_state.SCREEN_WIFI_SCAN, ui_state.SCREEN_WIFI_DEVICE, ui_state.SCREEN_WIFI_PASSWORD)
                and now - last_wifi_redraw >= WIFI_REDRAW_INTERVAL):
            last_wifi_redraw = now
            dirty = True

        # Keep the WLAN list "live" while the user is just browsing it (not mid
        # password-entry-triggered connect) - a network that wasn't broadcasting
        # yet when the screen first opened (e.g. a phone hotspot switched on
        # afterwards) would otherwise never appear without backing out and
        # re-entering "Neues WLAN verbinden". wifi_worker.start_scan() itself
        # already no-ops if a scan is still in flight, so this can't stack up.
        if (state.screen == ui_state.SCREEN_WIFI_SCAN and state.wifi_connect_status is None
                and now - last_wifi_rescan >= WIFI_RESCAN_INTERVAL):
            last_wifi_rescan = now
            wifi_worker.start_scan()

        sync_row_visible = state.screen == ui_state.SCREEN_SETTINGS_DETAIL and state.settings_category == "sync"
        sync_ended = sync_was_running and not state.sync_running
        sync_was_running = state.sync_running
        if sync_row_visible and sync_ended:
            dirty = True
        if ((state.screen in (ui_state.SCREEN_SYNC_LOGIN, ui_state.SCREEN_SYNC_PROGRESS)
             or (sync_row_visible and state.sync_running))
                and now - last_sync_redraw >= SYNC_REDRAW_INTERVAL):
            last_sync_redraw = now
            dirty = True

        # Home's "hold Play/Pause" Quick Connect gesture - progress itself is
        # cheap to compute (just a monotonic-time compare), but the resulting
        # redraw is throttled like every other periodic-redraw case above.
        if state.qc_phase == "hold":
            if state.quick_connect_tick():
                mac = state.quick_connect_start()
                if mac:
                    bt_worker.start_quick_connect(mac)
                dirty = True  # phase just changed (connecting/error) - redraw now, don't wait for the throttle
            elif now - last_qc_redraw >= QUICK_CONNECT_REDRAW_INTERVAL:
                last_qc_redraw = now
                dirty = True
        elif state.qc_phase == "connecting":
            if now - last_qc_redraw >= QUICK_CONNECT_REDRAW_INTERVAL:
                last_qc_redraw = now
                dirty = True
        elif state.qc_phase == "error":
            if state.quick_connect_error_tick():
                dirty = True

        # The active design wants frames without input (Pixelhaus camera flight
        # between rooms) - False for every other design, and once it has landed.
        # One more frame after it ended, or the last overlay frame stays on screen.
        animating = ui_render.animating(state)
        if (animating and now - last_anim_redraw >= ANIM_REDRAW_INTERVAL) or (was_animating and not animating):
            last_anim_redraw = now
            dirty = True
        was_animating = animating

        if dirty and not screen_off:
            render_start = time.monotonic()
            img = ui_render.render(state)
            render_ms = (time.monotonic() - render_start) * 1000
            push_start = time.monotonic()
            sink.push(img)
            push_ms = (time.monotonic() - push_start) * 1000
            total_ms = (time.monotonic() - loop_start) * 1000
            print(f"[{time.monotonic():.3f}] frame screen={state.screen} "
                  f"poll={poll_ms:.1f}ms render={render_ms:.1f}ms push={push_ms:.1f}ms "
                  f"total={total_ms:.1f}ms", flush=True)
            last_rendered_screen = state.screen

        time.sleep(0.01)


if __name__ == "__main__":
    main()
    _on_sigterm()  # main() only returns after triggering poweroff - don't race its SIGTERM
