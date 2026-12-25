"""Remaining-runtime estimate from the MAX17048's SOC, with a drain rate that
survives power cycles: half the estimate is the remembered rate (so there is
one right after boot), half what the current session actually measures."""
import json
import os

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "battery_drain.json")
CALC_INTERVAL_S = 60  # recompute/smooth at most once a minute
SMOOTHING = 0.3  # EMA weight for the newest sample - low so the estimate doesn't jump around
BASELINE_WEIGHT = 0.5  # share of the remembered rate, in the estimate and when saving
MIN_SESSION_MIN = 10  # shorter sessions are mostly gauge noise, don't remember them
MAX_RATE = 3.0  # %/min, faster than the cell can drain: the gauge jumped, not the battery
MIN_RATE = 0.01  # %/min, anything below is "not draining"


class DrainEstimator:
    def __init__(self, path=PATH):
        self._path = path
        self.baseline = self._load()  # remembered %/min, None before the first saved session
        self.eta_min = None
        self._live = None  # smoothed %/min since unplugging/boot
        self._prev = None  # (soc, now) of the last sample
        self._drop = self._minutes = 0.0  # whole session on battery, for save()

    def _load(self):
        try:
            with open(self._path) as f:
                rate = float(json.load(f)["pct_per_min"])
            return rate if MIN_RATE < rate <= MAX_RATE else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def update(self, soc, now, on_battery):
        """Feed every battery poll with the unrounded SOC; returns minutes left or None."""
        if not on_battery:
            self._prev = self._live = self.eta_min = None
            return None
        if self._prev is not None:
            minutes = (now - self._prev[1]) / 60
            if minutes * 60 < CALC_INTERVAL_S:
                return self.eta_min
            drop = self._prev[0] - soc
            if abs(drop) <= MAX_RATE * minutes:
                self._drop += drop
                self._minutes += minutes
                rate = max(0.0, drop / minutes)
                self._live = rate if self._live is None else SMOOTHING * rate + (1 - SMOOTHING) * self._live
        self._prev = (soc, now)
        rate = self._blend(self._live)
        self.eta_min = soc / rate if rate is not None and rate > MIN_RATE else None
        return self.eta_min

    def _blend(self, measured):
        if self.baseline is None or measured is None:
            return measured if self.baseline is None else self.baseline
        return BASELINE_WEIGHT * self.baseline + (1 - BASELINE_WEIGHT) * measured

    def save(self):
        """Call on shutdown. Safe to call twice (SIGTERM can land mid-save): the
        session is only marked as saved after the file is in place."""
        if self._minutes < MIN_SESSION_MIN or self._drop / self._minutes <= MIN_RATE:
            return
        rate = self._blend(self._drop / self._minutes)
        tmp = self._path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump({"pct_per_min": round(rate, 4)}, f)
            os.replace(tmp, self._path)
        except OSError as e:
            print(f"Akkuverbrauch nicht gespeichert: {e}", flush=True)
            return
        self._drop = self._minutes = 0.0
        self.baseline = rate
