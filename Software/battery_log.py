"""Persistent battery history (battery_log.csv): the journal is gone after every
power-off, and SOC jumps / voltage dips are exactly what we need to look back at.

One row a minute, plus one right away when something happens (column event):
start, status (charger state changed), jump (SOC moved >= JUMP_PCT between two
polls), reset (the MAX17048 lost its supply and guessed the SOC anew).
vmin = lowest voltage polled since the previous row. The Pi has no RTC: "time" can be
off until NTP syncs, uptime_s always orders the rows of one boot.
"""
import os
import time

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "battery_log.csv")
INTERVAL_S = 60
JUMP_PCT = 3.0
MAX_BYTES = 1_000_000  # ~2 weeks of runtime, then the file moves to .1 (one generation kept)
HEADER = "time,uptime_s,soc,vcell,vmin,status,event\n"


class BatteryLog:
    def __init__(self, path=PATH):
        self._path = path
        self._last_row = None
        self._soc = self._status = self._vmin = None
        self._failed = False

    def update(self, soc, vcell, status, reset, now):
        """Feed every battery poll."""
        self._vmin = vcell if self._vmin is None else min(self._vmin, vcell)
        events = []
        if self._last_row is None:
            events.append("start")
        elif status != self._status:
            events.append("status")
        if self._soc is not None and abs(soc - self._soc) >= JUMP_PCT:
            events.append(f"jump {self._soc:.1f}->{soc:.1f}")
        if reset:
            events.append("reset")
        self._soc, self._status = soc, status
        if not events and now - self._last_row < INTERVAL_S:
            return
        self._last_row = now
        row = (f"{time.strftime('%Y-%m-%d %H:%M:%S')},{now:.0f},{soc:.2f},{vcell:.3f},{self._vmin:.3f},"
               f"{status},{' + '.join(events)}\n")
        self._vmin = None
        try:
            self._append(row, sync=bool(events))
        except OSError as e:
            if not self._failed:  # log once, not every minute
                print(f"Akku-Verlauf nicht schreibbar: {e}", flush=True)
                self._failed = True

    def _append(self, row, sync):
        if os.path.exists(self._path) and os.path.getsize(self._path) > MAX_BYTES:
            os.replace(self._path, self._path + ".1")
        with open(self._path, "a") as f:
            if f.tell() == 0:
                f.write(HEADER)
            f.write(row)
            if sync:  # a dip may be followed by a crash - get the event onto the card now
                f.flush()
                os.fsync(f.fileno())
