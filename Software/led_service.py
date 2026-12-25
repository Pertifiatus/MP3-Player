"""Standalone LED service - drives the 9-LED SK6812 chain at ~50 Hz.

Runs SEPARATELY from main.py (a normal user process) because neopixel/rpi_ws281x
needs PWM+DMA hardware access, which needs root:

    sudo python3 led_service.py

LEDs 0-5 are status LEDs (battery x4, WiFi, Bluetooth), rendered by
led_status.status_frame(): dark by default, shown by tilting the device (IMU
gesture), plus short fades on WiFi/BT changes and on the knob-mode cue, and a
sparkle on the shuffle button (mode_cue "shuffle"). On SIGTERM (= shutdown) a short
sunset (glow shrinking into the middle), unless the LEDs are off, then all LEDs black.
main.py publishes wifi/bt/mode_cue via /dev/shm (led_status.read_status).
LEDs 6-8 (BUTTON_LEDS) stay permanently off: the controller is never taken out of
its default MODE_OFF, so refresh() writes them black (user request, 15.12.2026).
Brightness (1-5, re-read every SETTINGS_INTERVAL_S) scales the status LEDs.
"""
import signal
import subprocess
import time

from led_control import LEDController
from led_status import read_status, status_frame, tilt_deg, tilt_level, cue_level, sparkle_frame, shutdown_frame, TiltGate
from max17048 import MAX17048
from settings import Settings

LOOP_S = 0.02
SETTINGS_INTERVAL_S = 0.1
SOC_INTERVAL_S = 5.0
EMA_ALPHA = 0.2
_BLACK = (0, 0, 0)

_gauge = MAX17048()


def read_battery_pct():
    """SOC from the MAX17048 fuel gauge, or None on I2C failure."""
    try:
        return _gauge.read_soc_pct()
    except OSError:
        return None


def _open_imu():
    try:
        from qmi8658 import QMI8658
        return QMI8658()
    except Exception:  # no IMU / import / I2C init failure -> tilt stays 0
        return None


def play_shutdown(leds):
    start = time.monotonic()
    while (frame := shutdown_frame(time.monotonic() - start)) is not None:
        leds.set_status([leds._apply_brightness(c) for c in frame])
        leds.refresh()
        time.sleep(LOOP_S)


def main():
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(True))
    leds = LEDController()
    imu = _open_imu()
    gate = TiltGate()
    ema = None            # smoothed accel (x, y, z)
    battery_pct = None
    last_soc = last_cfg = -1e9
    led = {"enabled": True, "brightness": 3}
    tilt_enabled = True
    status = read_status()
    prev = {"wifi": status["wifi"], "bt": status["bt"]}   # first read is a baseline, not a change
    cue_start = {"wifi": None, "bt": None}
    cue = status.get("mode_cue")
    last_ts = cue.get("ts") if isinstance(cue, dict) else None  # pre-existing cue never plays
    mode_start = None

    while not stop:
        t0 = time.monotonic()
        now = t0

        if now - last_cfg >= SETTINGS_INTERVAL_S:
            last_cfg = now
            cfg = Settings().data
            led = cfg["led"]
            tilt_enabled = cfg["motion"]["tilt_leds"]
            status = read_status()
            leds.brightness = led["brightness"]

            for k in ("wifi", "bt"):
                if status[k] != prev[k]:
                    cue_start[k] = now
            prev = {"wifi": status["wifi"], "bt": status["bt"]}

            cue = status.get("mode_cue")
            if isinstance(cue, dict) and cue.get("ts") != last_ts:
                last_ts = cue.get("ts")
                mode_start = now

        if now - last_soc >= SOC_INTERVAL_S:
            last_soc = now
            pct = read_battery_pct()
            if pct is not None:  # keep old value on I2C error
                battery_pct = pct

        tilt = 0.0
        if imu is not None and tilt_enabled:
            try:
                a = imu.read_accel_g()
                ema = tuple(a) if ema is None else tuple(e + EMA_ALPHA * (v - e) for e, v in zip(ema, a))
            except OSError:
                pass  # keep last smoothed value
            if ema is not None:
                tilt = gate.update(tilt_level(tilt_deg(ema)), now)

        if not led["enabled"] or not status["screen_on"]:  # display asleep -> status LEDs dark
            frame = [_BLACK] * 6
        else:
            mode_cue = None
            if mode_start is not None and isinstance(cue, dict) and isinstance(cue.get("mode"), str):
                mode_cue = (cue.get("mode"), cue_level(now - mode_start))
            frame = status_frame(
                battery_pct=battery_pct, wifi=status["wifi"], bt=status["bt"],
                wifi_cue=cue_level(now - cue_start["wifi"]) if cue_start["wifi"] is not None else 0.0,
                bt_cue=cue_level(now - cue_start["bt"]) if cue_start["bt"] is not None else 0.0,
                tilt=tilt, mode_cue=mode_cue, now=now, charging=status["charging"])
            if mode_cue and mode_cue[0] == "shuffle":  # replaces the frame: stars need dark around them
                frame = sparkle_frame(now - mode_start, seed=str(last_ts)) or frame
            frame = [leds._apply_brightness(c) for c in frame]  # scale once, here
        leds.set_status(frame)
        leds.refresh()

        time.sleep(max(0.0, LOOP_S - (time.monotonic() - t0)))

    if led["enabled"]:  # also with the display asleep: it confirms the power-off
        play_shutdown(leds)
    leds.off()
    # Park the data pin BEFORE exiting: when the process releases it in PWM mode, the
    # kernel turns it into a floating input and the LEDs latch noise (blue/pink, seen
    # 25.12.2026). An output keeps its level (persist_gpio_outputs). The unit's
    # ExecStopPost comes too late for that, it only covers crashes.
    subprocess.run(["pinctrl", "set", "12", "op", "pd", "dl"], check=False)


if __name__ == "__main__":
    main()
