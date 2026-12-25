"""Pure status-LED logic (no hardware): which of the 6 front LEDs show what.
Index 0-3 battery, 4 WiFi, 5 Bluetooth. Stdlib only. Constants are tuned on device.
"""
import json
import math
import os
import random

TILT_FULL_DEG = 60.0     # tilt >= this -> full brightness
TILT_ZERO_DEG = 20.0     # tilt <= this -> off
TILT_HOLD_S = 1.0        # hold full tilt this long to trigger
FADE_IN_S = 0.15
HOLD_S = 2.0
FADE_OUT_S = 1.0
PULSE_PERIOD_S = 1.5
CHARGE_PERIOD_S = 2.0    # charging: one fill-up of the battery LEDs
CHARGE_FADE = 0.3        # last share of it: the filled-up part fades out again

WIFI_COLOR = (0, 255, 0)
BT_COLOR = (0, 0, 255)
DISCONNECTED_COLOR = (40, 0, 0)  # radio on but not connected: weak red. Tune on device.
BATTERY_COLOR = (255, 255, 255)
SPARKLE_S = 1.5          # shuffle button: stars flash across all 6 LEDs
SPARKLE_STAR_S = 0.3     # one star: instant flash, quick fade
SPARKLE_STARS = 18       # 3 per LED
SHUTDOWN_S = 1.4         # power-off: glow shrinks from both ends into the middle
SHUTDOWN_FADE_IN_S = 0.3
SHUTDOWN_COLORS = ((255, 190, 90), (255, 20, 0))  # warm white -> ember
SPARKLE_COLOR = (40, 40, 40)  # faint, like DISCONNECTED_COLOR
MODE_COLORS = {"volume": (255, 204, 0), "skip": (10, 132, 255)}

UP_VECTOR = (0.016, -0.999, 0.038)  # "LEDs up" = QMI8658A -Y, measured on Board 2 (14.12.2026)
STATUS_PATH = "/dev/shm/mp3player_leds.json"
DEFAULT_STATUS = {"wifi": "off", "bt": "off", "mode_cue": None, "screen_on": True, "charging": False}

_BLACK = (0, 0, 0)


def battery_levels(pct):
    """Brightness 0..1 per battery LED: each LED stands for 25 % and dims with how
    much of its own 25 % share is filled (60 % -> full, full, 0.4, off)."""
    if pct is None:
        return [0.0] * 4
    return [max(0.0, min(1.0, (pct - 25 * i) / 25)) for i in range(4)]


def charge_levels(pct, t):
    """Like battery_levels, but the LED being charged and the ones above it fill up
    over and over; the LEDs already full stay on. Just full at 100 %."""
    if pct is None or pct >= 100:
        return battery_levels(pct)
    phase = t % CHARGE_PERIOD_S / CHARGE_PERIOD_S
    full = int(max(0, pct) // 25)
    fill = battery_levels(25 * full + (100 - 25 * full) * min(1.0, phase / (1 - CHARGE_FADE)))
    fade = min(1.0, (1 - phase) / CHARGE_FADE)
    return [1.0 if i < full else fill[i] * fade for i in range(4)]


def tilt_deg(accel, up=UP_VECTOR):
    na = math.sqrt(sum(a * a for a in accel))
    nu = math.sqrt(sum(u * u for u in up))
    if na == 0 or nu == 0:
        return 0.0
    cos = sum(a * u for a, u in zip(accel, up)) / (na * nu)
    return 90.0 - math.degrees(math.acos(max(-1.0, min(1.0, cos))))


def tilt_level(deg):
    return max(0.0, min(1.0, (deg - TILT_ZERO_DEG) / (TILT_FULL_DEG - TILT_ZERO_DEG)))


def cue_level(elapsed):
    if elapsed < 0:
        return 0.0
    if elapsed < FADE_IN_S:
        return elapsed / FADE_IN_S
    t = elapsed - FADE_IN_S - HOLD_S
    if t <= 1e-9:
        return 1.0
    return max(0.0, 1.0 - t / FADE_OUT_S)


def pulse_level(t):
    return 0.5 - 0.5 * math.cos(2 * math.pi * t / PULSE_PERIOD_S)


def wireless_status(enabled, connected, connecting):
    if not enabled:
        return "off"
    if connected:
        return "connected"
    return "connecting" if connecting else "disconnected"


class TiltGate:
    """Tilt only counts after TILT_HOLD_S at full tilt; then follows level until it hits 0."""

    def __init__(self):
        self._hold_start = None
        self._active_since = None

    def update(self, level, now):
        if level <= 0:
            self._hold_start = self._active_since = None
            return 0.0
        if self._active_since is None:
            if level < 1.0:
                self._hold_start = None
                return 0.0
            if self._hold_start is None:
                self._hold_start = now
            if now - self._hold_start < TILT_HOLD_S - 1e-9:
                return 0.0
            self._active_since = now
        return min(level, round((now - self._active_since) / FADE_IN_S, 9))


def _scale(color, level):
    return tuple(int(round(c * level)) for c in color)


def status_frame(*, battery_pct, wifi, bt, wifi_cue, bt_cue, tilt, mode_cue, now, charging=False):
    frame = [_BLACK] * 6
    for i, fill in enumerate(charge_levels(battery_pct, now) if charging else battery_levels(battery_pct)):
        frame[i] = _scale(BATTERY_COLOR, fill * tilt)
    mode_color = MODE_COLORS.get(mode_cue[0]) if mode_cue else None
    if mode_color and mode_cue[1] > 0:
        frame[:4] = [_scale(mode_color, mode_cue[1])] * 4
    for idx, state, cue, color in ((4, wifi, wifi_cue, WIFI_COLOR), (5, bt, bt_cue, BT_COLOR)):
        if state != "off":
            level = max(cue, tilt) * (pulse_level(now) if state == "connecting" else 1.0)
            frame[idx] = _scale(DISCONNECTED_COLOR if state == "disconnected" else color, level)
    return frame


def sparkle_frame(elapsed, seed):
    """Twinkling stars for SPARKLE_S seconds, then None. The seed (the cue's ts) makes
    every press a new pattern that stays the same across that animation's frames."""
    if not 0 <= elapsed < SPARKLE_S:
        return None
    rng = random.Random(seed)
    levels = [0.0] * 6
    for i in range(SPARKLE_STARS):
        t = elapsed - rng.uniform(0, SPARKLE_S - SPARKLE_STAR_S)
        if 0 <= t < SPARKLE_STAR_S:
            levels[i % 6] = max(levels[i % 6], (1 - t / SPARKLE_STAR_S) ** 2)
    return tuple(_scale(SPARKLE_COLOR, lv) for lv in levels)


def shutdown_frame(elapsed):
    """Sunset for SHUTDOWN_S seconds, then None (= dark)."""
    if not 0 <= elapsed < SHUTDOWN_S:
        return None
    t = max(0.0, (elapsed - SHUTDOWN_FADE_IN_S) / (SHUTDOWN_S - SHUTDOWN_FADE_IN_S))
    color = tuple(a + (b - a) * t for a, b in zip(*SHUTDOWN_COLORS))
    fade_in = min(1.0, elapsed / SHUTDOWN_FADE_IN_S)
    radius = 3 * (1 - t)
    return [_scale(color, fade_in * max(0.0, min(1.0, radius - abs(i - 2.5) + 0.5))) for i in range(6)]


def write_status(status, path=STATUS_PATH):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(status, f)
    os.replace(tmp, path)


def read_status(path=STATUS_PATH):
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return dict(DEFAULT_STATUS)
    return {**DEFAULT_STATUS, **data} if isinstance(data, dict) else dict(DEFAULT_STATUS)
