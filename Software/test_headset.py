"""Tests for headset.py - no hardware needed."""
import os
import tempfile

import headset


def _event(ev_type, code, value):
    return headset._EVENT.pack(0, 0, ev_type, code, value)


def test_parse_reports_presses_only():
    assert headset.parse(_event(1, 200, 1)) == "play"
    assert headset.parse(_event(1, 201, 1)) == "pause"
    assert headset.parse(_event(1, 163, 1)) == "next"
    assert headset.parse(_event(1, 165, 1)) == "previous"
    assert headset.parse(_event(1, 163, 0)) is None  # release
    assert headset.parse(_event(1, 163, 2)) is None  # autorepeat
    assert headset.parse(_event(0, 0, 0)) is None    # EV_SYN
    assert headset.parse(_event(1, 30, 1)) is None   # unrelated key


def test_parse_ears():
    ears = lambda a, b: headset.parse_ears(bytes.fromhex("040004000600") + bytes([a, b]))
    assert (ears(0, 0), ears(0, 2), ears(1, 0), ears(1, 2)) == (2, 1, 1, 0)
    assert headset.parse_ears(bytes.fromhex("04000400080000000000")) is None
    assert headset.parse_ears(b"") is None


def test_find_device_picks_avrcp_only():
    with tempfile.TemporaryDirectory() as root:
        root = root.replace("\\", "/")
        assert headset.find_device(root) is None
        for event, name in (("event0", "Some Keyboard"), ("event3", "AirPods Pro (AVRCP)")):
            os.makedirs(f"{root}/{event}/device")
            with open(f"{root}/{event}/device/name", "w") as f:
                f.write(name + "\n")
        assert headset.find_device(root) == "/dev/input/event3"


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"OK: {t.__name__}")
    print(f"{len(tests)} tests passed.")
