"""No hardware needed: python3 test_battery_log.py"""
import os
import tempfile

import battery_log
from battery_log import BatteryLog


def _log():
    path = os.path.join(tempfile.mkdtemp(), "log.csv")
    return BatteryLog(path), path


def _rows(path):
    with open(path) as f:
        return [line.rstrip("\n").split(",") for line in f][1:]


def test_one_row_a_minute_with_the_lowest_voltage_in_between():
    log, path = _log()
    for i in range(25):  # 0..120 s
        log.update(50 - i * 0.02, 3.2 if i == 5 else 3.8, "ready", False, i * 5)
    rows = _rows(path)
    assert [r[1] for r in rows] == ["0", "60", "120"]
    assert [r[4] for r in rows] == ["3.800", "3.200", "3.800"]
    assert [r[6] for r in rows] == ["start", "", ""]


def test_events_are_logged_right_away():
    log, path = _log()
    log.update(52.0, 3.6, "ready", False, 0)
    log.update(0.1, 3.6, "ready", True, 5)
    log.update(0.2, 4.0, "charging", False, 10)
    assert [r[6] for r in _rows(path)] == ["start", "jump 52.0->0.1 + reset", "status"]


def test_rotation_keeps_one_old_file():
    log, path = _log()
    log.update(50, 3.8, "ready", False, 0)
    old, battery_log.MAX_BYTES = battery_log.MAX_BYTES, 10
    try:
        log.update(50, 3.8, "ready", False, 60)
    finally:
        battery_log.MAX_BYTES = old
    assert os.path.exists(path + ".1") and len(_rows(path)) == 1


def test_unwritable_path_does_not_raise():
    log = BatteryLog(os.path.join(tempfile.mkdtemp(), "missing", "log.csv"))
    log.update(50, 3.8, "ready", False, 0)
    log.update(50, 3.8, "ready", False, 60)


if __name__ == "__main__":
    for name, t in list(globals().items()):
        if name.startswith("test_"):
            t()
            print(f"OK  {name}")
