"""
Counts what is missing in a record, from the sample spacings and the sequence numbers.

  lost lines      The board numbers its samples; numbers that never arrived were lost on USB or WiFi.
  missed samples  Samples the board never took, because the sensor connection hung or the
                  board was busy. They have no number; only the spacing dt shows them.

A spacing is a possible gap from 1.5 times the usual one on. "Usual" is the median of the
neighbours before and after, whichever is longer, so a change of the sample rate within a record
is not taken for a gap. If the board only read a sample late (the XIAO does while its WiFi is
busy), the next spacings are shorter by the same amount. That shortfall is taken off before
counting: round((dt - shortfall) / usual) - 1 samples are missing, and none after a late read.
"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np

K = 8  # neighbours on each side; the newest K samples wait until theirs have arrived
CATCH_UP = 3  # spacings after a late read that make up for it
BLOCK = 512
CHUNK = 1 << 20


class Dropouts:
    """Running count for one sensor's store (columns t, dt in ms, seq)."""

    def __init__(self) -> None:
        self.reset()

    def reset(self, start: int = 0) -> None:
        """Count from sample `start` on."""
        self.done = start
        self.lost = 0  # lines
        self.missed = 0  # samples
        self.gaps = 0
        self.longest = 0.0  # ms
        self.last: Optional[tuple[float, float]] = None  # time (s) and spacing (ms) of the last gap

    def shift(self, k: int) -> None:
        """The store dropped its first k samples."""
        self.done = max(self.done - k, 0)

    def update(self, store: Any) -> None:
        while store.n - K > self.done:
            stop = min(store.n - K, self.done + CHUNK)
            self._scan(store, self.done, stop)
            self.done = stop

    def _scan(self, store: Any, a: int, b: int) -> None:
        dt = np.asarray(store.get("dt", a, b), dtype=np.float64)
        # quick selection: clearly longer than the short spacings around (10 % quantile per block)
        m = len(dt) // BLOCK * BLOCK
        low = np.repeat(np.partition(dt[:m].reshape(-1, BLOCK), BLOCK // 10, axis=1)[:, BLOCK // 10], BLOCK)
        if m < len(dt):  # the rest, with its neighbours: it may be a single sample
            rest = np.asarray(store.get("dt", max(a + m - K, 0), b + K), dtype=np.float64)
            low = np.concatenate([low, np.full(len(dt) - m, np.partition(rest, len(rest) // 10)[len(rest) // 10])])
        i = np.flatnonzero(~(dt <= 1.4 * low) & np.isfinite(dt)) + a

        seq = store.get("seq", max(a - 1, 0), b)
        jump = np.diff(seq) - 1
        if a == 0:
            jump = np.concatenate([[0], jump])
        jump = np.where((jump > 0) & np.isfinite(dt), jump, 0)  # a new run starts with dt = NaN
        self.lost += int(jump.sum())

        for part in np.array_split(i, len(i) // 100_000 + 1):
            if not len(part):
                continue
            after = self._median(store, part, range(1, K + 1))
            usual = np.fmax(self._median(store, part, range(-K, 0)), after)
            d = dt[part - a]
            short = np.clip(after[:, None] - self._around(store, part, range(1, CATCH_UP + 1)), 0, None)
            real = d - np.nansum(short, axis=1)
            hidden = np.where(d >= 1.5 * usual, np.round(real / usual) - 1 - jump[part - a], 0)
            g = hidden > 0
            if g.any():
                self.missed += int(hidden[g].sum())
                self.gaps += int(g.sum())
                self.longest = max(self.longest, float(d[g].max()))
                k = part[g][-1]
                self.last = (float(store.get("t", k, k + 1)[0]), float(d[g][-1]))

    @staticmethod
    def _around(store: Any, i: np.ndarray, offsets: range) -> np.ndarray:
        """Spacings of the samples at i + offsets, one row per i, NaN where there is none."""
        j = i[:, None] + np.asarray(offsets)
        dt = store.get("dt")
        return np.where((j >= 0) & (j < store.n), dt[np.clip(j, 0, store.n - 1)], np.nan).astype(np.float64)

    @classmethod
    def _median(cls, store: Any, i: np.ndarray, offsets: range) -> np.ndarray:
        """Median spacing of the samples at i + offsets, NaN where there is none."""
        x = cls._around(store, i, offsets)
        x.sort(axis=1)  # NaN to the end
        n = np.isfinite(x).sum(axis=1)
        r = np.arange(len(x))
        med = (x[r, np.maximum(n - 1, 0) // 2] + x[r, np.minimum(n // 2, x.shape[1] - 1)]) / 2
        return np.where(n > 0, med, np.nan)


def summary(lost: int, watches: list[Dropouts]) -> str:
    """Text for the status bar."""
    missed, gaps = sum(w.missed for w in watches), sum(w.gaps for w in watches)
    if not lost and not gaps:
        return "No gaps"
    text = f"{lost:,} lost line{'s' * (lost != 1)}" if lost else "No lost lines"
    if gaps:
        text += f" · {missed:,} missed sample{'s' * (missed != 1)} ({gaps:,} gap{'s' * (gaps != 1)})"
    return text.replace(",", " ")
