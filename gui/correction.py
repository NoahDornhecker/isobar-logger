"""
Temperature correction of the pressure, per board and sensor (no Qt).

    p_tc = p - offset - coefficient * (T - T_ref)

It makes channels of its own in the viewer (p_tc, p_tc2); p and the samples in the files stay as measured. The
files name the correction in their header, so it can be applied to them later:

    # correction offset_Pa=3.1 coef_Pa_per_K=-0.42 T_ref_degC=24.5

A single sensor cannot tell its own temperature drift from the weather. fit() therefore compares two sensors
that stood side by side while the temperature changed.
"""

from __future__ import annotations

import math
from typing import NamedTuple, Optional

import numpy as np

BLOCK_S = 10.0  # the fit uses means over this time
MIN_SPAN_K = 1.0  # a smaller change of temperature says nothing about the coefficient
MIN_BLOCKS = 30


class Correction(NamedTuple):
    offset: float = 0.0  # Pa
    coef: float = 0.0  # Pa/K
    t_ref: float = 25.0  # degC

    @property
    def active(self) -> bool:
        return self.offset != 0 or self.coef != 0

    def apply(self, p: np.ndarray, T: np.ndarray) -> np.ndarray:
        if not self.active:
            return np.asarray(p, dtype=np.float64)
        out = np.asarray(p, dtype=np.float64) - self.offset
        return out - self.coef * (np.asarray(T, dtype=np.float64) - self.t_ref) if self.coef else out

    def header_lines(self) -> tuple[str, ...]:
        if not self.active:
            return ()
        return (f"correction offset_Pa={self.offset:.6g} coef_Pa_per_K={self.coef:.6g} T_ref_degC={self.t_ref:.6g}",)


NONE = Correction()


def parse_line(body: str) -> Optional[Correction]:
    """From a header line, None if it is a different one."""
    if not body.startswith("correction "):
        return None
    try:
        kv = dict(x.split("=", 1) for x in body.split()[1:])
        return Correction(float(kv["offset_Pa"]), float(kv["coef_Pa_per_K"]), float(kv["T_ref_degC"]))
    except (KeyError, ValueError):
        return None


class Fit(NamedTuple):
    correction: Correction
    error: float  # Pa/K, standard error of the coefficient
    span: float  # K, temperature range covered
    hours: float
    rest: float  # Pa, scatter of the block means around the fit


def block_means(t: np.ndarray, *columns: np.ndarray) -> tuple[np.ndarray, ...]:
    """Number of each BLOCK_S long block with samples, and the columns' means in it."""
    k = np.floor(np.asarray(t) / BLOCK_S).astype(np.int64)
    blocks, at = np.unique(k, return_inverse=True)
    n = np.bincount(at)
    return (blocks, *(np.bincount(at, weights=c) / n for c in columns))


def fit(t: np.ndarray, p: np.ndarray, T: np.ndarray, t_ref: np.ndarray, p_ref: np.ndarray) -> Fit:
    """The correction that makes p agree with p_ref. Both on the same time axis; ValueError if they do not fit together."""
    if not len(t) or not len(t_ref):
        raise ValueError("there are no samples")
    b1, p1, T1 = block_means(t, p, T)
    b2, p2 = block_means(t_ref, p_ref)
    both, i, j = np.intersect1d(b1, b2, assume_unique=True, return_indices=True)
    if len(both) < MIN_BLOCKS:
        raise ValueError(f"the two recordings have less than {MIN_BLOCKS * BLOCK_S / 60:.0f} minutes in common")
    d, temp = p1[i] - p2[j], T1[i]
    ok = np.isfinite(d) & np.isfinite(temp)
    for _ in range(5):  # without the blocks in which only one of the two saw something (a touch, a transfer error)
        x0 = float(np.mean(temp[ok]))
        slope, icpt = np.polyfit(temp[ok] - x0, d[ok], 1) if np.ptp(temp[ok]) > 0 else (0.0, float(np.mean(d[ok])))
        rest = d - icpt - slope * (temp - x0)
        limit = 5 * 1.4826 * float(np.median(np.abs(rest[ok] - np.median(rest[ok])))) + 1e-9
        new = np.isfinite(rest) & (np.abs(rest) <= limit)
        if np.array_equal(new, ok) or new.sum() < MIN_BLOCKS:
            break
        ok = new
    x, r = temp[ok] - np.mean(temp[ok]), rest[ok]
    span = float(np.ptp(np.percentile(temp[ok], [1, 99])))
    if span < MIN_SPAN_K:
        raise ValueError(f"the temperature only changed by {span:.1f} K; at least {MIN_SPAN_K:g} K are needed")
    # neighbouring blocks are not independent (slow drifts): fewer effective points
    lag = float(np.clip(np.corrcoef(r[:-1], r[1:])[0, 1], 0, 0.99)) if len(r) > 3 and np.std(r) > 0 else 0.0
    error = float(np.std(r, ddof=2) / math.sqrt(float(np.sum(x**2))) * math.sqrt((1 + lag) / (1 - lag)))
    at = round(float(np.mean(temp[ok])), 1)
    found = Correction(round(float(icpt + slope * (at - x0)), 3), round(float(slope), 4), at)
    return Fit(found, error, span, len(both) * BLOCK_S / 3600, float(np.std(r)))
