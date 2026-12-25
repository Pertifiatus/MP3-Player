"""No hardware needed: python3 test_battery_eta.py"""
import os
import tempfile

from battery_eta import DrainEstimator


def _path():
    path = os.path.join(tempfile.mkdtemp(), "drain.json")
    return path


def _drain(est, rate, minutes, soc=80.0, t0=0.0):
    """Feed 5 s polls of a constant drain; returns the last estimate."""
    for i in range(minutes * 12 + 1):
        eta = est.update(soc - rate * i / 12, t0 + i * 5, True)
    return eta


def test_first_ever_boot_needs_a_measurement():
    est = DrainEstimator(_path())
    assert est.update(80.0, 0, True) is None
    assert abs(_drain(est, 0.5, 20, t0=5) - 70 / 0.5) < 1


def test_remembered_rate_gives_an_estimate_right_after_boot():
    path = _path()
    est = DrainEstimator(path)
    _drain(est, 0.5, 20)
    est.save()
    assert abs(DrainEstimator(path).update(60.0, 0, True) - 120) < 0.1


def test_history_counts_half():
    path = _path()
    est = DrainEstimator(path)
    _drain(est, 0.4, 20)
    est.save()
    est = DrainEstimator(path)
    eta = _drain(est, 0.8, 20)  # 64 % left, (0.4 + 0.8) / 2
    assert abs(eta - 64 / 0.6) < 0.5
    est.save()
    est.save()  # second call (SIGTERM after the regular exit) must not count twice
    assert abs(DrainEstimator(path).baseline - 0.6) < 0.001


def test_short_session_and_charging_do_not_count():
    path = _path()
    est = DrainEstimator(path)
    _drain(est, 0.5, 5)
    assert est.update(77.5, 400, False) is None
    for i in range(60):
        est.update(78 + i / 2, 400 + i * 60, False)
    est.save()
    assert not os.path.exists(path)


def test_gauge_jump_does_not_count_as_drain():
    path = _path()
    est = DrainEstimator(path)
    _drain(est, 0.5, 20)
    _drain(est, 0.5, 20, soc=20.0, t0=1205)  # gauge drops from 70 to 20 %
    est.save()
    assert abs(DrainEstimator(path).baseline - 0.5) < 0.01


def test_broken_file_is_ignored():
    path = _path()
    for content in ("", "[]", '{"pct_per_min": null}', '{"pct_per_min": NaN}', '{"pct_per_min": -1}'):
        with open(path, "w") as f:
            f.write(content)
        assert DrainEstimator(path).baseline is None, content


if __name__ == "__main__":
    for name, t in list(globals().items()):
        if name.startswith("test_"):
            t()
            print(f"OK  {name}")
