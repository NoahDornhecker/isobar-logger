"""
The samples in memory and their time axis (no Qt: also used by the recorder without a window).
"""

from __future__ import annotations

import math
import time
from typing import Iterable, Optional

import numpy as np

RAW_KEYS = ("t", "p", "T", "RH", "dt", "seq")  # what the board delivers (and the files hold)
FILTER_KEYS = ("p_lp", "p_hp")  # display filters, computed in the viewer
STORE_KEYS = RAW_KEYS + FILTER_KEYS + ("p_tc",)  # columns of one sensor's store; p_tc: see correction.py
KEYS1 = STORE_KEYS + ("dp12", "pavg")  # sensor 1 store, plus difference to and average with sensor 2


def _minmax_chunks(data: np.ndarray, a: int, b: int, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """First index, min and max of consecutive chunks of k samples of data[a:b] (last one partial)."""
    c = (b - a) // k
    block = data[a : a + c * k].reshape(c, k)
    starts, lo, hi = a + k * np.arange(c), np.fmin.reduce(block, axis=1), np.fmax.reduce(block, axis=1)
    if a + c * k < b:
        seg = data[a + c * k : b]
        starts = np.append(starts, a + c * k)
        lo, hi = np.append(lo, np.fmin.reduce(seg)), np.append(hi, np.fmax.reduce(seg))
    return starts, lo, hi


def _interleave(starts, lo, hi) -> tuple[np.ndarray, np.ndarray]:
    """Two points per chunk at its first index: the minimum, then the maximum."""
    idx = np.repeat(np.asarray(starts, dtype=np.int64), 2)
    val = np.empty(len(idx))
    val[0::2], val[1::2] = lo, hi
    return idx, val


class _Envelope:
    """Min/max pyramid of one column, so long records plot without scanning every sample.

    Level L holds the min and max of consecutive chunks of BASE * 4**L samples. It is
    extended incrementally as data arrives; a query over any index range then needs only
    a few thousand chunk values plus the partial chunks at both ends (read raw), and still
    contains every extremum (the same picture as pyqtgraph's "peak" downsampling). Finer
    chunks are cheap to compute from the raw data on the fly, so they are not kept
    (memory: about 1 % of the column).
    """

    BASE = 256
    LEVELS = 8  # chunks of up to 256 * 4**7 = 4.2 M samples

    def __init__(self) -> None:
        self.mins = [np.empty(0) for _ in range(self.LEVELS)]
        self.maxs = [np.empty(0) for _ in range(self.LEVELS)]
        self.count = [0] * self.LEVELS  # complete chunks per level

    def chunk(self, level: int) -> int:
        return self.BASE * 4**level

    @staticmethod
    def _store(arr: np.ndarray, at: int, values: np.ndarray) -> np.ndarray:
        need = at + len(values)
        if need > len(arr):
            grown = np.empty(max(need, 2 * len(arr), 64))
            grown[:at] = arr[:at]
            arr = grown
        arr[at:need] = values
        return arr

    def update(self, data: np.ndarray) -> None:
        """Bring the pyramid up to date with `data` (the column's first n values)."""
        src_min = src_max = data
        size = self.BASE
        for lv in range(self.LEVELS):
            done, total = self.count[lv], len(src_min) // size
            if total > done:
                lo, hi = src_min[done * size : total * size], src_max[done * size : total * size]
                new_min = np.fmin.reduce(lo.reshape(-1, size), axis=1)
                new_max = np.fmax.reduce(hi.reshape(-1, size), axis=1)
                self.mins[lv] = self._store(self.mins[lv], done, new_min)
                self.maxs[lv] = self._store(self.maxs[lv], done, new_max)
                self.count[lv] = total
            src_min, src_max = self.mins[lv][: self.count[lv]], self.maxs[lv][: self.count[lv]]
            size = 4

    def truncate(self, index: int) -> None:
        """Forget the chunks from sample `index` on (their values changed)."""
        for lv in range(self.LEVELS):
            self.count[lv] = min(self.count[lv], index // self.chunk(lv))

    def query(self, data: np.ndarray, a: int, b: int, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Chunks (first index, min, max) of data[a:b], using the largest stored chunk size <= k (>= BASE)."""
        lv = 0
        while lv < self.LEVELS - 1 and self.chunk(lv + 1) <= k:
            lv += 1
        k = self.chunk(lv)
        ca, cb = -(-a // k), b // k
        if cb <= ca:  # no complete chunk inside
            return _minmax_chunks(data, a, b, b - a)
        parts = []
        if a < ca * k:  # partial chunk at the start
            parts.append(_minmax_chunks(data, a, ca * k, ca * k - a))
        parts.append((np.arange(ca, cb) * k, self.mins[lv][ca:cb], self.maxs[lv][ca:cb]))
        if cb * k < b:  # partial chunk at the end
            parts.append(_minmax_chunks(data, cb * k, b, b - cb * k))
        return tuple(np.concatenate(x) for x in zip(*parts))  # type: ignore[return-value]


class DataStore:
    """Append-only column store backed by growing numpy arrays."""

    # Ranges up to this many samples (or 4 per pixel) are returned raw; longer ones as a
    # min/max envelope of 1 to 4 chunks per pixel.
    RAW_LIMIT = 8000
    # Columns that need no more than float32 (saves memory on long records). t, p and seq
    # stay float64: t needs microseconds at 1e5 s, p and seq must stay exact.
    FLOAT32 = {"T", "RH", "dt", "dp12", "p_hp"}

    def __init__(self, keys: Iterable[str] = KEYS1, capacity: int = 1 << 16) -> None:
        self.keys = tuple(keys)
        self.clear(capacity)

    def _dtype(self, key: str):
        return np.float32 if key in self.FLOAT32 else np.float64

    def clear(self, capacity: int = 1 << 16) -> None:
        self._cap = capacity
        self._buf = {k: np.empty(capacity, dtype=self._dtype(k)) for k in self.keys}
        self.n = 0
        self._env: dict[str, _Envelope] = {}
        # Index where the current time base starts. "t" restarts at 0 when the
        # port is reconnected without clearing, so it is only sorted from here on.
        self._run_start = 0

    def extend(self, cols: dict[str, np.ndarray]) -> None:
        m = len(cols["t"])
        if m and self.n and cols["t"][0] < self._buf["t"][self.n - 1]:
            self._run_start = self.n
        need = self.n + m
        if need > self._cap:
            new_cap = max(need, 2 * self._cap)
            for k in self.keys:
                nb = np.empty(new_cap, dtype=self._dtype(k))
                nb[: self.n] = self._buf[k][: self.n]
                self._buf[k] = nb
            self._cap = new_cap
        for k in self.keys:
            self._buf[k][self.n : need] = cols[k] if k in cols else np.nan
        self.n = need

    def get(self, key: str, start: Optional[int] = None, stop: Optional[int] = None) -> np.ndarray:
        return self._buf[key][: self.n][start:stop]

    def drop_front(self, k: int) -> None:
        """Forget the first k samples (memory limit; they are on disk by then)."""
        k = min(max(k, 0), self.n)
        if k == 0:
            return
        m = self.n - k
        for key in self.keys:
            self._buf[key][:m] = self._buf[key][k : self.n].copy()
        self.n = m
        self._run_start = max(self._run_start - k, 0)
        self._env = {}  # rebuilt on the next long query

    def put(self, key: str, start: int, values: np.ndarray) -> None:
        self._buf[key][start : start + len(values)] = values
        if key in self._env:
            self._env[key].truncate(start)

    def index_at(self, t: float) -> int:
        """Index of the first sample at or after time `t` (within the current time base)."""
        tt = self._buf["t"][self._run_start : self.n]
        return self._run_start + int(np.searchsorted(tt, t, side="left"))

    def start_of_last(self, seconds: float) -> Optional[int]:
        """Index of the first sample within the last `seconds` (None: everything)."""
        if seconds <= 0 or self.n == 0:
            return None
        t = self._buf["t"][self._run_start : self.n]
        return self._run_start + int(np.searchsorted(t, t[-1] - seconds, side="left"))

    def envelope(self, key: str, a: int, b: int, width: int) -> tuple[np.ndarray, np.ndarray]:
        """Indices and values to plot `key` over [a, b) on `width` pixels: raw if short,
        else a min/max envelope (two points per chunk, 1 to 4 chunks per pixel)."""
        data = self._buf[key][: self.n]
        m = b - a
        if m <= max(self.RAW_LIMIT, 4 * width):
            return np.arange(a, b), data[a:b]
        k = m // width
        if k < _Envelope.BASE:  # fine chunks: cheap enough from the raw data
            return _interleave(*_minmax_chunks(data, a, b, k))
        env = self._env.get(key)
        if env is None:
            env = self._env[key] = _Envelope()
        env.update(data)
        return _interleave(*env.query(data, a, b, k))

    def limits(self, key: str) -> tuple[float, float]:
        """Min and max of the whole column (NaN if empty)."""
        if self.n == 0:
            return math.nan, math.nan
        _, v = self.envelope(key, 0, self.n, 64)
        if not np.isfinite(v).any():
            return math.nan, math.nan
        return float(np.nanmin(v)), float(np.nanmax(v))


def window_means(t: np.ndarray, x: np.ndarray, cs: np.ndarray, ref: float, window: float, first: int) -> np.ndarray:
    """Causal moving average of x over (t_i - window, t_i] for i >= first.

    cs is the running sum of x - ref (cs[i] = sum of x[:i+1] - ref), so every window costs
    one search and one subtraction however long it is. Exact for uneven spacing and gaps:
    windows are found by time."""
    if window <= 0:
        return np.asarray(x[first:], dtype=np.float64)
    k = np.arange(first, len(x))
    s = np.searchsorted(t, t[first:] - window, side="right")
    return (cs[k] - cs[s] + (x[s] - ref)) / (k - s + 1) + ref


def moving_mean(t: np.ndarray, x: np.ndarray, window: float, first: int = 0) -> np.ndarray:
    """window_means for a plain array (computes the running sum itself)."""
    ref = float(x[0])
    return window_means(t, x, np.cumsum(np.asarray(x, dtype=np.float64) - ref), ref, window, first)


def lsb(info: dict[str, str]) -> tuple[float, float, float]:
    """What one step of the raw values is worth, from an #INFO line: p (Pa), T (degC), RH (%)."""
    return float(info.get("p_lsb", 1.0)), float(info.get("T_lsb", 1.0)), float(info.get("H_lsb", 0.0) or 0.0)


def to_columns(rows: np.ndarray, info: dict[str, str], t: np.ndarray, d_us: np.ndarray, first: bool) -> dict[str, np.ndarray]:
    """A link's batch as columns for a DataStore; the last three come from TimeBase.unwrap()."""
    p_lsb, T_lsb, H_lsb = lsb(info)
    dt_ms = d_us.astype(np.float64) / 1e3
    if first:
        dt_ms[0] = np.nan
    return {
        "t": t,
        "p": rows[:, 2] * p_lsb,
        "T": rows[:, 3] * T_lsb,
        "RH": np.where(rows[:, 4] >= 0, rows[:, 4] * H_lsb, np.nan) if H_lsb > 0 else np.full(len(rows), np.nan),
        "dt": dt_ms,
        "seq": rows[:, 0],
    }


def utc_midnight(epoch: float) -> float:
    """Epoch time of the midnight (UTC) that starts the UTC day of `epoch`."""
    return float(epoch - epoch % 86400)


class TimeBase:
    """One unwrapped time axis for both sensors: seconds since midnight UTC.

    That is the time base of the pyleco DataLogger ("time": seconds since midnight UTC of
    the day it started collecting), so both records line up directly.

    Both stream micros() stamps of the same board clock (32 bit, wraps every 71.6 min).
    Each sensor is unwrapped separately, relative to the first stamp of the run, so the
    two time axes line up. A run is anchored to the PC clock when its first batch arrives
    (the newest sample of that batch is taken as "now"); from then on the board's clock
    counts, so the spacing stays exact. `midnight` is the midnight of the day the record
    started: after midnight t keeps counting past 86400 instead of jumping back. A new run
    (streaming restarted) never starts before the last one ended.
    """

    def __init__(self, t_end: Optional[float] = None, midnight: Optional[float] = None) -> None:
        self.t_end = t_end  # None: nothing recorded yet
        self.midnight = midnight  # epoch s; set by the first sample of the record
        self.new_run()

    def new_run(self) -> None:
        self.origin_raw: Optional[int] = None
        self.origin_t = 0.0
        self.last_raw: dict[int, int] = {}
        self.last_u: dict[int, int] = {}

    def time_of(self, raw: int) -> Optional[float]:
        """Time of a stamp of the board's clock, at most half an hour away from the newest sample."""
        if not self.last_raw:
            return None
        ch = max(self.last_u, key=self.last_u.__getitem__)
        away = ((raw - self.last_raw[ch] + (1 << 31)) % (1 << 32)) - (1 << 31)
        return self.origin_t + (self.last_u[ch] + away) / 1e6

    def unwrap(self, ch: int, raw: np.ndarray) -> tuple[np.ndarray, np.ndarray, bool]:
        """Times (s), spacings (us) and whether this is the sensor's first batch of the run."""
        if self.origin_raw is None:
            self.origin_raw = int(raw[0])
            now = time.time()
            if self.midnight is None:
                self.midnight = utc_midnight(now)
            span = ((int(raw[-1]) - int(raw[0])) % (1 << 32)) / 1e6
            self.origin_t = now - self.midnight - span
            if self.t_end is not None:
                self.origin_t = max(self.origin_t, self.t_end)
        first = ch not in self.last_raw
        if first:
            prev_raw = int(raw[0])
            # signed: the other sensor's first stamp may be slightly earlier than the origin
            prev_u = ((int(raw[0]) - self.origin_raw + (1 << 31)) % (1 << 32)) - (1 << 31)
        else:
            prev_raw, prev_u = self.last_raw[ch], self.last_u[ch]
        d = np.diff(raw, prepend=prev_raw) % (1 << 32)
        u = prev_u + np.cumsum(d)
        self.last_raw[ch] = int(raw[-1])
        self.last_u[ch] = int(u[-1])
        t = self.origin_t + u / 1e6
        self.t_end = float(t[-1]) if self.t_end is None else max(self.t_end, float(t[-1]))
        return t, d, first
