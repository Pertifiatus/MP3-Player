"""Pure-logic tests for led_status - no hardware needed. Run: python test_led_status.py"""
from led_status import (battery_levels, charge_levels, CHARGE_PERIOD_S, tilt_deg, tilt_level, cue_level, wireless_status, TiltGate,
                        status_frame, read_status, write_status, DEFAULT_STATUS,
                        WIFI_COLOR, BT_COLOR, DISCONNECTED_COLOR, sparkle_frame, shutdown_frame, SHUTDOWN_S, SPARKLE_S, SPARKLE_COLOR)


def test_battery_levels():
    assert battery_levels(None) == [0.0] * 4
    assert battery_levels(0) == [0.0] * 4
    assert battery_levels(12.5) == [0.5, 0.0, 0.0, 0.0]   # each LED dims with its own 25 % share
    assert battery_levels(60) == [1.0, 1.0, 0.4, 0.0]
    assert battery_levels(100) == [1.0] * 4
    assert battery_levels(120) == [1.0] * 4


def test_charge_levels_fill_up_above_the_full_leds():
    frames = [charge_levels(60, CHARGE_PERIOD_S * k / 100) for k in range(100)]
    assert all(f[:2] == [1.0, 1.0] for f in frames)
    assert frames[0][2:] == [0.0, 0.0] and max(f[2] for f in frames) == max(f[3] for f in frames) == 1.0
    assert all(f[2] >= f[3] for f in frames) and frames[-1][2] < 0.05  # bottom up, no jump at the loop
    assert max(charge_levels(99, CHARGE_PERIOD_S * k / 100)[3] for k in range(100)) == 1.0
    assert charge_levels(100, 0.1) == [1.0] * 4 and charge_levels(None, 0.1) == [0.0] * 4


def test_charging_shows_only_while_the_leds_are_on():
    kw = dict(battery_pct=60, wifi="off", bt="off", wifi_cue=0, bt_cue=0, mode_cue=None, now=1.0, charging=True)
    assert max(map(max, status_frame(tilt=0.0, **kw))) == 0
    assert status_frame(tilt=1.0, **kw)[3] != (0, 0, 0)  # above the real 60 %


def test_tilt_deg_and_level():
    assert abs(tilt_deg((0, 0, 1), up=(0, 0, 1)) - 90) < 0.01
    assert abs(tilt_deg((1, 0, 0), up=(0, 0, 1)) - 0) < 0.01
    assert tilt_level(90) == 1.0 and tilt_level(60) == 1.0
    assert tilt_level(20) == 0.0 and tilt_level(-30) == 0.0
    assert abs(tilt_level(40) - 0.5) < 1e-9


def test_cue_level_envelope():
    assert cue_level(-0.1) == 0.0
    assert abs(cue_level(0.075) - 0.5) < 1e-9
    assert cue_level(0.15) == 1.0 and cue_level(2.15) == 1.0
    assert abs(cue_level(2.65) - 0.5) < 1e-9
    assert cue_level(3.15) == 0.0


def test_shutdown_frame_shrinks_to_the_middle_and_ends_dark():
    assert max(map(max, shutdown_frame(0))) == 0  # fades in, no jump
    assert all(max(c) > 100 for c in shutdown_frame(0.3))
    late = shutdown_frame(SHUTDOWN_S * 0.75)
    assert max(late[0]) == max(late[5]) == 0 < max(late[2]) and late == late[::-1]
    assert max(map(max, shutdown_frame(SHUTDOWN_S - 0.02))) < 200
    assert shutdown_frame(SHUTDOWN_S) is None


def test_wireless_status():
    assert wireless_status(False, True, True) == "off"
    assert wireless_status(True, False, True) == "connecting"
    assert wireless_status(True, True, False) == "connected"
    assert wireless_status(True, False, False) == "disconnected"


def test_tilt_gate_needs_1s_hold_then_follows_level_until_zero():
    g = TiltGate()
    assert g.update(1.0, 0.0) == 0.0
    assert g.update(0.6, 0.5) == 0.0          # dip below full before 1s resets the hold timer
    assert g.update(1.0, 0.6) == 0.0          # hold restarts here
    assert g.update(1.0, 1.59) == 0.0         # not yet 1s
    assert g.update(1.0, 1.6) == 0.0          # just triggered: fade-in starts at 0
    assert g.update(1.0, 1.75) == 1.0         # fade-in (0.15s) done
    assert abs(g.update(0.5, 2.0) - 0.5) < 1e-9  # follows tilt, no re-trigger needed
    assert g.update(0.0, 2.1) == 0.0          # hits 0 -> deactivates
    assert g.update(0.5, 2.2) == 0.0          # needs a new 1s hold


def test_status_frame_tilt_shows_battery_and_wireless():
    f = status_frame(battery_pct=60, wifi="connected", bt="off", wifi_cue=0.0, bt_cue=0.0,
                     tilt=1.0, mode_cue=None, now=0.0)
    assert f[:4] == [(255, 255, 255)] * 2 + [(102, 102, 102), (0, 0, 0)]  # white, 3rd LED 40 % full
    assert f[4] == WIFI_COLOR and f[5] == (0, 0, 0)


def test_status_frame_battery_hidden_without_tilt_but_wireless_cue_shows():
    f = status_frame(battery_pct=100, wifi="off", bt="connected", wifi_cue=0.0, bt_cue=1.0,
                     tilt=0.0, mode_cue=None, now=0.0)
    assert f[:5] == [(0, 0, 0)] * 5 and f[5] == BT_COLOR


def test_status_frame_mode_cue_overrides_battery_leds():
    f = status_frame(battery_pct=10, wifi="off", bt="off", wifi_cue=0.0, bt_cue=0.0,
                     tilt=1.0, mode_cue=("volume", 1.0), now=0.0)
    assert f[:4] == [(255, 204, 0)] * 4


def test_status_frame_unknown_mode_cue_ignored():
    f = status_frame(battery_pct=100, wifi="off", bt="off", wifi_cue=0.0, bt_cue=0.0,
                     tilt=1.0, mode_cue=("bogus", 1.0), now=0.0)
    assert f[:4] == [(255, 255, 255)] * 4


def test_status_frame_disconnected_is_weak_red():
    f = status_frame(battery_pct=0, wifi="disconnected", bt="disconnected", wifi_cue=0.0, bt_cue=0.0,
                     tilt=1.0, mode_cue=None, now=0.0)
    assert f[4] == f[5] == DISCONNECTED_COLOR
    f = status_frame(battery_pct=0, wifi="disconnected", bt="off", wifi_cue=0.0, bt_cue=0.0,
                     tilt=0.0, mode_cue=None, now=0.0)
    assert f[4] == f[5] == (0, 0, 0)  # not tilted, no change: dark


def test_sparkle_twinkles_every_led_then_ends():
    frames = [sparkle_frame(i * 0.02, seed=1.5) for i in range(int(SPARKLE_S / 0.02))]
    for led in range(6):
        levels = [f[led][0] for f in frames]
        assert max(levels) > 0.6 * SPARKLE_COLOR[0] and min(levels) == 0, "each star flashes and goes dark again"
    assert len(set(frames)) > 20, "LEDs must not flash in lockstep"
    assert frames[10] == sparkle_frame(0.2, seed=1.5), "same press -> same pattern every loop tick"
    assert sparkle_frame(SPARKLE_S, seed=1.5) is None and sparkle_frame(-0.1, seed=1.5) is None


def test_read_status_survives_missing_and_garbage():
    import tempfile, os
    d = tempfile.mkdtemp()
    p = os.path.join(d, "s.json")
    assert read_status(p) == DEFAULT_STATUS
    open(p, "w").write("{half")
    assert read_status(p) == DEFAULT_STATUS
    for junk in ("[]", "{}", "null", "5"):
        open(p, "w").write(junk)
        assert read_status(p) == DEFAULT_STATUS
    write_status({"wifi": "connected", "bt": "off", "mode_cue": None}, p)
    assert read_status(p)["wifi"] == "connected"


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("OK  ", name)
            except Exception as e:
                failed += 1
                print("FAIL", name, repr(e))
    raise SystemExit(1 if failed else 0)
