"""
Compares the board's clock with the computer's while recording (no Qt).

The time axis of a recording is set to the computer's clock once, when the samples start, and then
counts with the board's crystal. That one is off by some tens of ppm, i.e. by seconds per day, and
differently on every board. So the board is asked for its clock every minute:

    sync 17              ->  #SYNC 17 <micros()>

The answer was given at some moment between asking and hearing it. Of several questions in a row the one
with the shortest way counts; half of that time is the largest possible error.

The result, by how much the computer's clock is ahead of the time axis of the recording, goes to the
events file as an entry of the kind "clock". The samples stay as they are. corrected() moves their times
to the computer's clock afterwards, e.g. to compare the recordings of two boards.
"""

from __future__ import annotations

import math
import re
import time
from typing import Any, NamedTuple, Optional

import numpy as np

EVERY_S = 60.0
FIRST_S = 2.0  # after the start: until then the connection is busy
SHOTS = 10  # questions in a row
SHOT_S = 0.037  # between them; no multiple of the boards' sending interval
LATE_S = 1.5  # an answer that takes longer is worthless
DRIFT_MIN_S = 300.0  # a drift is only given for at least this long


class ClockReading(NamedTuple):
    pc: float  # epoch time at which ...
    raw: int  # ... the board's micros() had this value
    error: float  # +- s


class ClockSync:
    """Asks the questions of one connection and picks the best answer."""

    def __init__(self) -> None:
        self.available = False  # the firmware knows the question
        self._number = 0
        self.restart()

    def restart(self) -> None:
        """New connection, or the board was switched off: earlier answers mean nothing."""
        self._next = time.perf_counter() + FIRST_S
        self._left = SHOTS
        self._asked: dict[int, tuple[float, float]] = {}  # number -> perf_counter, epoch time
        self._best: Optional[ClockReading] = None

    def tick(self) -> tuple[Optional[bytes], Optional[ClockReading]]:
        """Call often. A question to send right away, if it is time for one, and a result, if there is a new one."""
        now = time.perf_counter()
        if not self.available or now < self._next:
            return None, None
        if self._left:
            self._left -= 1
            self._number += 1
            self._next = now + (SHOT_S if self._left else LATE_S)
            self._asked[self._number] = (now, time.time())
            return f"sync {self._number}\n".encode(), None
        best = self._best
        self.restart()
        self._next = now + EVERY_S - LATE_S
        return None, best

    def answer(self, line: str, heard: float) -> None:
        """`heard`: perf_counter() when it arrived."""
        try:
            _, number, raw = line.split()
            asked, epoch = self._asked.pop(int(number))
            reading = ClockReading(epoch + (heard - asked) / 2, int(raw), (heard - asked) / 2)
        except (ValueError, KeyError):  # damaged, or repeated after a broken connection
            return
        if 0 <= reading.error < LATE_S / 2 and (self._best is None or reading.error < self._best.error):
            self._best = reading


def event(t: float, offset: float, error: float) -> dict[str, Any]:
    """Entry for the events file. offset: what has to be added to the recording's times."""
    return {"kind": "clock", "t": t, "text": f"offset={offset:.6f} error={error:.6f}"}


def parse_event(e: dict[str, Any]) -> Optional[tuple[float, float, float]]:
    """(t, offset, error) from such an entry."""
    m = re.fullmatch(r"offset=(-?[\d.]+) error=([\d.]+)", str(e.get("text", "")))
    return (float(e["t"]), float(m[1]), float(m[2])) if e.get("kind") == "clock" and m else None


def drift(points: list[tuple[float, float, float]]) -> Optional[tuple[float, float]]:
    """Rate of the computer's clock against the board's (ppm) and its uncertainty, from (t, offset, error).
    None while the points cover too short a time."""
    if len(points) < 3 or points[-1][0] - points[0][0] < DRIFT_MIN_S:
        return None
    t, off, err = np.array(points).T
    w = 1 / np.maximum(err, 1e-5)
    x = t - np.average(t, weights=w**2)
    sxx = float(np.sum((w * x) ** 2))
    slope = float(np.sum(w**2 * x * off)) / sxx
    rest = off - np.average(off, weights=w**2) - slope * x
    spread = math.sqrt(float(np.sum((w * rest) ** 2)) / (len(t) - 2) / sxx)
    return slope * 1e6, spread * 1e6


def summary(points: list[tuple[float, float, float]]) -> str:
    """Text for the settings panel."""
    if not points:
        return "–"
    _, off, err = points[-1]
    text = f"{off * 1e3:+.1f} ms (± {err * 1e3:.1f})"
    d = drift(points)
    return text + (f", {d[0]:+.1f} ppm" if d else "")


def corrected(t: np.ndarray, starts: np.ndarray, points: list[tuple[float, float, float]]) -> np.ndarray:
    """Times moved to the computer's clock. `starts`: indices at which a new run of samples begins (after a
    reconnection the time axis was set anew); between two comparisons of a run the offset is interpolated."""
    t = np.asarray(t, dtype=np.float64)
    if not points or not len(t):
        return t
    pts = np.array(sorted(points))
    pts = pts[pts[:, 2] <= 5 * np.median(pts[:, 2])]  # the connection was busy
    out = t.copy()
    edges = np.unique(np.concatenate([[0], np.asarray(starts, dtype=np.int64), [len(t)]]))
    for a, b in zip(edges[:-1], edges[1:]):
        mine = pts[(pts[:, 0] >= t[a] - 1) & (pts[:, 0] <= t[b - 1] + 1)]
        if len(mine):
            out[a:b] += _offsets(t[a:b], mine[:, 0], mine[:, 1])
        else:  # a short run without a comparison of its own
            out[a:b] += pts[np.argmin(np.abs(pts[:, 0] - t[a])), 1]
    return np.maximum.accumulate(out)  # the computer's clock may have been set back


def _offsets(t: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Linear between the points, and continued with their mean slope before the first and behind the last one."""
    slope = (y[-1] - y[0]) / (x[-1] - x[0]) if len(x) > 1 and x[-1] - x[0] > DRIFT_MIN_S else 0.0
    return np.interp(t, x, y) + slope * (np.minimum(t - x[0], 0) + np.maximum(t - x[-1], 0))
