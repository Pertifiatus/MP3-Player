"""Persistent settings model, JSON file on disk next to this script."""
import json
import os

SETTINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")

DEFAULTS = {
    "display": {
        "brightness": 3,     # 1-5, drives GC9A01 backlight PWM (GPIO13)
        "auto_sleep_s": 30,  # 0 = never sleep
        "auto_shutdown_s": 900,  # power off after this long idle (no input, not playing/syncing), 0 = never
        "ui_scale": 3,       # 1-5, index into ui_render.UI_SCALE_STEPS
        "status_ring": "home",  # "home" / "always" - see ui_state.UIState.status_ring_visible()
        "theme": "klassik",  # see themes/__init__.py - Einstellungen → Anzeige → Design
    },
    "led": {
        "enabled": True,
        "mode": "static",     # off / static / battery, see led_control.py
        "color_index": 1,     # index into led_control.COLOR_PRESETS
        "brightness": 3,      # 1-5
    },
    "connectivity": {
        "wifi": True,
        "bluetooth": True,
        "audio_output": "bluetooth",  # bluetooth / jack
        "background_playback": True,  # True = Stop in the player only leaves it, music keeps going
        "volume": 70,  # 0-100, encoder volume-mode on the Playing screen
        "last_bt_device": None,  # mac of the last device we successfully connected/paired to - see Home's Quick Connect hold gesture
    },
    "sync": {
        "auto_sync_on_charge": False,
        "account_linked": False,
        "excluded_playlists": [],  # playlist names sync_library() skips entirely
    },
    "motion": {
        "tilt_leds": True,  # led_service: hold "LEDs up" 1 s -> status LEDs fade in
        "shake_to_shuffle": True,
        "flip_to_pause": True,
    },
    "about": {
        "charge_limit": False,  # charge_control.py: True = stop at ~80% (LIMIT_VOLTAGE_V) instead of 100%
    },
    "playback": {
        "last_played": None,  # [playlist_idx, track_idx] or None - see ui_state.UIState._load_last_played()
    },
}


class Settings:
    def __init__(self, path=SETTINGS_PATH):
        self._path = path
        self.data = self._load()

    def _load(self):
        if os.path.exists(self._path):
            try:
                with open(self._path) as f:
                    loaded = json.load(f)
                return {k: {**v, **loaded.get(k, {})} for k, v in DEFAULTS.items()}
            except (json.JSONDecodeError, OSError):
                pass
        return {k: dict(v) for k, v in DEFAULTS.items()}

    def save(self):
        tmp = self._path + ".tmp"  # atomic: led_service reads this file 10x/s
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self._path)

    def get(self, category, key):
        return self.data[category][key]

    def set(self, category, key, value):
        self.data[category][key] = value
        self.save()
