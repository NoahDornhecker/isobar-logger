"""
Live event detection (door and window pulses) and the events files (no Qt; the event log is in events.py).

How a pulse is found:
  - p is low-passed at 10 Hz (4th-order Butterworth, zero phase) and a 5 s running
    median is subtracted: x = low-passed p - baseline.
  - An event is every stretch with |x| > threshold; stretches closer than 1.5 s merge.
  - Per event: peak (signed), FWHM of the main lobe, 10-90 % rise, duration, and from a
    second sensor its peak and delay.
The zero-phase filter and the centred median need data on both sides, so the detector
works about 3 s behind the newest sample and reports an event once it has been quiet
for 1.5 s. Its position is kept as a time, so dropping old samples (memory limit) or
appending a loaded file does not disturb it.

Events files also hold notes and alarms (kinds "note", "alarm") and comparisons of the board's clock
with the computer's (kind "clock", see clocksync.py).
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import math
from typing import Any, Optional

import numpy as np

try:
    from scipy import signal as _signal
    from scipy.ndimage import median_filter as _median_filter
except ImportError:  # pragma: no cover - scipy comes with pyqtgraph's usual installs
    _signal = _median_filter = None

LOWPASS_HZ = 10.0
BASELINE_S = 5.0
MERGE_S = 1.5
PAD_S = 3.0  # context on both sides of the processed stretch
MAX_CHUNK = 400_000  # samples per update (a loaded file is worked through in steps)
DEFAULT_THRESHOLD = 5.0  # Pa

# The limits come from an analysis of BMP280 recordings with a threshold of 7 Pa.
def classify(e: dict[str, Any]) -> str:
    if e.get("fwhm_ms", math.inf) < 110:
        return "impulsive"
    a = abs(e["peak"])
    if a >= 40:
        return "strong"
    if a >= 15:
        return "medium"
    if a >= 8:
        return "small"
    return "weak"


def baseline_free(p: np.ndarray, fs: float) -> np.ndarray:
    """10 Hz low-pass minus a 5 s running median (on decimated data, interpolated back)."""
    x = np.asarray(p, dtype=np.float64)
    if _signal is not None and LOWPASS_HZ < 0.45 * fs and len(x) > 60:
        sos = _signal.butter(4, LOWPASS_HZ, fs=fs, output="sos")
        x = _signal.sosfiltfilt(sos, x)
    dec = max(int(fs / 50), 1)
    size = max(int(BASELINE_S * fs / dec), 1) | 1
    xd = x[::dec]
    if _median_filter is not None:
        base_d = _median_filter(xd, size=size, mode="nearest")
    else:  # slow fallback
        h = size // 2
        base_d = np.array([np.median(xd[max(i - h, 0) : i + h + 1]) for i in range(len(xd))])
    base = np.interp(np.arange(len(x)), np.arange(0, len(x), dec)[: len(base_d)], base_d)
    return x - base


def mean_spacing(dt: np.ndarray) -> float:
    """Mean sample spacing, leaving out gaps (more than 1.5 x the median); NaN if there is none.

    Not the median itself: the board sees a finished conversion at its next status poll, so the
    spacings alternate between values ~40-70 us apart, and the median is just one of them. That
    is up to 1 % off, and differently on every board.
    """
    dt = np.asarray(dt, dtype=np.float64)
    dt = dt[np.isfinite(dt)]
    if not len(dt):
        return math.nan
    good = dt[dt <= 1.5 * np.median(dt)]
    return float(np.mean(good)) if len(good) else math.nan


def sample_rate(store) -> float:
    m = mean_spacing(store.get("dt", -min(store.n, 2000)))
    return 1e3 / m if m > 0 else math.nan


class EventDetector:
    """Finds pulses in sensor 1's pressure as the data comes in (see the module docstring)."""

    def __init__(self, threshold: float = DEFAULT_THRESHOLD) -> None:
        self.threshold = threshold
        self.reset()

    def reset(self) -> None:
        self.done_t: Optional[float] = None  # processed up to this time
        self.open: Optional[tuple[float, float]] = None  # event in progress: first, last time above threshold

    def update(self, store, store2=None) -> list[dict[str, Any]]:
        """Events that have finished since the last call."""
        n = store.n
        fs = sample_rate(store)
        if n < 100 or not math.isfinite(fs):
            return []
        t = store.get("t")
        if self.done_t is None or self.done_t < t[0]:
            self.done_t = float(t[0]) + 1.0  # the very first second has no left context
        head = float(t[-1]) - PAD_S
        if head <= self.done_t:
            return []
        a, b = store.index_at(self.done_t), store.index_at(head)
        if b - a > MAX_CHUNK:
            b = a + MAX_CHUNK
            head = float(t[b])
        if b <= a:
            return []
        w0 = store.index_at(float(t[a]) - PAD_S)
        w1 = min(store.index_at(float(t[b - 1]) + PAD_S) + 1, n)
        x = baseline_free(store.get("p", w0, w1), fs)
        seg_t = t[a:b]
        above = seg_t[np.abs(x[a - w0 : b - w0]) > self.threshold]
        events: list[tuple[float, float]] = []
        if len(above):
            breaks = np.where(np.diff(above) > MERGE_S)[0]
            starts = np.concatenate([[above[0]], above[breaks + 1]])
            ends = np.concatenate([above[breaks], [above[-1]]])
            for s, e in zip(starts, ends):
                if self.open is not None and s - self.open[1] <= MERGE_S:
                    self.open = (self.open[0], float(e))
                else:
                    if self.open is not None:
                        events.append(self.open)
                    self.open = (float(s), float(e))
        if self.open is not None and head - self.open[1] > MERGE_S:
            events.append(self.open)
            self.open = None
        self.done_t = head
        return [self.measure(store, store2, s, e, fs) for s, e in events]

    def measure(self, store, store2, ts: float, te: float, fs: float) -> dict[str, Any]:
        """Features of the event between ts and te (first and last time above threshold)."""
        w0, w1 = store.index_at(ts - PAD_S), min(store.index_at(te + PAD_S) + 1, store.n)
        t = store.get("t", w0, w1)
        x = baseline_free(store.get("p", w0, w1), fs)
        a, b = int(np.searchsorted(t, ts)), int(np.searchsorted(t, te, side="right"))
        b = max(b, a + 1)
        i_pk = a + int(np.argmax(np.abs(x[a:b])))
        peak = float(x[i_pk])
        sgn, amp = (1.0 if peak >= 0 else -1.0), abs(peak)
        y = sgn * x
        l = r = i_pk
        while l > 0 and y[l] > amp / 2:
            l -= 1
        while r < len(y) - 1 and y[r] > amp / 2:
            r += 1
        l10 = l90 = i_pk
        while l90 > 0 and y[l90] > 0.9 * amp:
            l90 -= 1
        l10 = l90
        while l10 > 0 and y[l10] > 0.1 * amp:
            l10 -= 1
        e: dict[str, Any] = {
            "kind": "pulse",
            "t": float(t[i_pk]),
            "t_start": ts,
            "t_end": te,
            "peak": peak,
            "fwhm_ms": float((t[r] - t[l]) * 1e3),
            "rise_ms": float((t[l90] - t[l10]) * 1e3),
            "dur_s": float(te - ts),
        }
        if store2 is not None and store2.n > 100:
            fs2 = sample_rate(store2)
            v0, v1 = store2.index_at(ts - PAD_S), min(store2.index_at(te + PAD_S) + 1, store2.n)
            if v1 - v0 > 100 and math.isfinite(fs2):
                t2 = store2.get("t", v0, v1)
                x2 = baseline_free(store2.get("p", v0, v1), fs2)
                sel = (t2 >= ts - 0.5) & (t2 <= te + 0.5)
                if sel.any():
                    j = np.flatnonzero(sel)[int(np.argmax(np.abs(x2[sel])))]
                    e["peak2"] = float(x2[j])
                    delay = self._delay(t, x, t2, x2, ts, te, fs)
                    if delay is not None:
                        e["delay_ms"] = delay * 1e3
        e["class"] = classify(e)
        return e


    @staticmethod
    def _delay(t, x, t2, x2, ts: float, te: float, fs: float, max_lag_s: float = 0.25) -> Optional[float]:
        """Lag of sensor 2 behind sensor 1 (s): maximum of the cross-correlation of the two
        baseline-free signals over the event, refined by a parabola. More robust than the
        difference of the peak times, which noise moves around on broad pulses."""
        sel = (t >= ts - 0.3) & (t <= te + 0.8)
        if sel.sum() < 10:
            return None
        tt = t[sel]
        a = x[sel] - np.mean(x[sel])
        m = int(max_lag_s * fs)
        lags = np.arange(-m, m + 1)
        b_all = np.interp(t[0] + np.arange(len(t)) / fs, t2, x2, left=np.nan, right=np.nan)  # on sensor 1's grid
        i0 = int(np.flatnonzero(sel)[0])
        c = np.full(len(lags), -np.inf)
        for k, lag in enumerate(lags):
            j0, j1 = i0 + lag, i0 + lag + len(tt)
            if j0 < 0 or j1 > len(b_all):
                continue
            b = b_all[j0:j1]
            if np.isnan(b).any():
                continue
            c[k] = float(np.dot(a, b - b.mean()))
        k = int(np.argmax(c))
        if not np.isfinite(c[k]):
            return None
        shift = 0.0
        if 0 < k < len(c) - 1 and np.isfinite(c[k - 1]) and np.isfinite(c[k + 1]):
            den = c[k - 1] - 2 * c[k] + c[k + 1]
            shift = 0.5 * (c[k - 1] - c[k + 1]) / den if den != 0 else 0.0
        return float((lags[k] + shift) / fs)


# ------------------------------------------------------------------------ the log


def clock_text(midnight: Optional[float], t: float, decimals: int = 1) -> str:
    """Local clock time of t (seconds since the record's UTC midnight)."""
    if midnight is None or not math.isfinite(t):
        return f"{t:.{decimals}f} s"
    d = _dt.datetime.fromtimestamp(midnight + t)
    s = d.strftime("%H:%M:%S")
    if decimals:
        s += f"{d.microsecond / 1e6:.{decimals}f}"[1:]
    return s


EVENT_FIELDS = ("kind", "clock", "t", "class", "peak", "fwhm_ms", "rise_ms", "dur_s", "peak2", "delay_ms", "text")


def event_row(e: dict[str, Any], midnight: Optional[float]) -> dict[str, Any]:
    """One line of an events file."""
    row = {k: e.get(k, "") for k in EVENT_FIELDS}
    row["clock"] = clock_text(midnight, e["t"], 3)
    for k in ("t", "peak", "fwhm_ms", "rise_ms", "dur_s", "peak2", "delay_ms"):
        if isinstance(row[k], float):
            row[k] = f"{row[k]:.6f}" if k == "t" else f"{row[k]:.3f}"
    return row


def events_text(events: list[dict[str, Any]], midnight: Optional[float], header: bool = False) -> str:
    """The lines of an events file."""
    f = io.StringIO(newline="")
    w = csv.DictWriter(f, fieldnames=EVENT_FIELDS)
    if header:
        w.writeheader()
    for e in events:
        w.writerow(event_row(e, midnight))
    return f.getvalue()


def write_events(path: str, events: list[dict[str, Any]], midnight: Optional[float]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(events_text(events, midnight, header=True))


def read_events(path: str) -> list[dict[str, Any]]:
    out = []
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            e: dict[str, Any] = {k: v for k, v in row.items() if v not in ("", None)}
            for k in ("t", "peak", "fwhm_ms", "rise_ms", "dur_s", "peak2", "delay_ms"):
                if k in e:
                    e[k] = float(e[k])
            if "t" in e:
                out.append(e)
    return out
