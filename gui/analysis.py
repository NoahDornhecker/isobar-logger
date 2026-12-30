"""
Noise and stability analysis: amplitude spectral density and Allan deviation.

  ASD   Welch estimate (Hann windows, 50 % overlap, linear detrend per segment),
        one-sided, in unit/√Hz. Shows the white-noise floor, the sensor IIR's roll-off
        and periodic disturbances (ventilation, pumps, building sway) as peaks.
  ADEV  overlapping Allan deviation, in the unit of the channel, for averaging times
        from one sample to a third of the record. White noise falls as τ^-1/2; where
        the curve turns up, drift takes over: its minimum is the best averaging time.

Both assume evenly spaced samples (the sample rate comes from the mean spacing);
gaps are bridged by linear interpolation. Reference lines show the datasheet noise
density for the pressure channels: ASD flat at the density d, ADEV = d / sqrt(2 τ).
"""

from __future__ import annotations

import math
import threading
from typing import Any, Callable, Optional

import numpy as np
import pyqtgraph as pg
from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal

import theme
from events import mean_spacing

try:
    from scipy import signal as _signal
except ImportError:  # pragma: no cover
    _signal = None


def fill_gaps(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    bad = ~np.isfinite(x)
    if bad.any() and (~bad).sum() >= 2:
        idx = np.arange(len(x))
        x = x.copy()
        x[bad] = np.interp(idx[bad], idx[~bad], x[~bad])
    return x


def welch_asd(x: np.ndarray, fs: float, segments: int = 8) -> tuple[np.ndarray, np.ndarray]:
    """Frequencies (Hz) and one-sided amplitude spectral density (unit/√Hz)."""
    n = len(x)
    nper = int(2 ** math.floor(math.log2(max(n / (segments / 2 + 0.5), 64))))
    nper = min(nper, n, 1 << 20)
    if _signal is not None:
        f, p = _signal.welch(x, fs=fs, window="hann", nperseg=nper, noverlap=nper // 2, detrend="linear")
    else:  # numpy fallback, same estimate
        win = np.hanning(nper)
        step = nper // 2
        acc = np.zeros(nper // 2 + 1)
        k = 0
        tt = np.arange(nper)
        for a in range(0, n - nper + 1, step):
            seg = x[a : a + nper]
            seg = seg - np.polyval(np.polyfit(tt, seg, 1), tt)
            acc += np.abs(np.fft.rfft(seg * win)) ** 2
            k += 1
        p = acc / max(k, 1) / (fs * np.sum(win**2))
        p[1:-1] *= 2
        f = np.fft.rfftfreq(nper, 1 / fs)
    return f[1:], np.sqrt(p[1:])


def allan_deviation(x: np.ndarray, fs: float, per_decade: int = 8) -> tuple[np.ndarray, np.ndarray]:
    """Averaging times (s) and overlapping Allan deviation (unit of x)."""
    n = len(x)
    if n < 8:
        return np.empty(0), np.empty(0)
    y = x - np.mean(x)
    X = np.concatenate([[0.0], np.cumsum(y)]) / fs  # "phase": integral of x
    m_max = max((n - 1) // 3, 1)
    ms = np.unique(np.round(np.logspace(0, math.log10(m_max), max(int(per_decade * math.log10(m_max)) + 1, 2))))
    taus, adev = [], []
    for m in ms.astype(int):
        d = X[2 * m :] - 2 * X[m:-m] + X[: -2 * m]
        tau = m / fs
        taus.append(tau)
        adev.append(math.sqrt(np.mean(d * d) / (2 * tau * tau)))
    return np.asarray(taus), np.asarray(adev)


def analyze(t: np.ndarray, x: np.ndarray) -> dict[str, Any]:
    """Everything the panel shows, from times (s) and values."""
    dt = mean_spacing(np.diff(t))
    fs = 1.0 / dt if dt > 0 else math.nan
    out: dict[str, Any] = {"n": len(x), "fs": fs, "span": float(t[-1] - t[0]) if len(t) > 1 else 0.0}
    if len(x) < 64 or not math.isfinite(fs):
        return out
    x = fill_gaps(x)
    out["f"], out["asd"] = welch_asd(x, fs)
    out["tau"], out["adev"] = allan_deviation(x, fs)
    # white-noise floor: median ASD between fs/20 and fs/4 (above drift, below the Nyquist roll-off)
    sel = (out["f"] > fs / 20) & (out["f"] < fs / 4)
    out["floor"] = float(np.median(out["asd"][sel])) if sel.any() else math.nan
    if len(out["adev"]):
        k = int(np.argmin(out["adev"]))
        out["adev_min"], out["tau_min"] = float(out["adev"][k]), float(out["tau"][k])
        out["sigma"] = float(np.std(x, ddof=1))
    return out


class LogAxis(pg.AxisItem):
    """Log axis that labels decades only (plus 2 and 5 when less than ~1.5 decades show);
    pyqtgraph labels every minor tick, which overlap."""

    def tickStrings(self, values, scale, spacing):
        if not self.logMode:
            return super().tickStrings(values, scale, spacing)
        lo, hi = sorted(self.range)
        few = hi - lo < 1.6
        out = []
        for v in values:
            m = 10.0**v
            mant = m / 10.0 ** math.floor(v + 1e-9)
            decade = abs(v - round(v)) < 1e-6
            if decade or (few and any(abs(mant - k) < 1e-3 for k in (2, 5))):
                out.append(f"{m:g}")
            else:
                out.append("")
        return out


class AnalysisPanel(QtWidgets.QWidget):
    """Channel and range choice, the two plots and a short summary."""

    RANGES = ((10, "Last 10 s"), (60, "Last minute"), (600, "Last 10 minutes"), (3600, "Last hour"), (0, "All data"))
    _done = Signal(object)

    def __init__(
        self,
        get_series: Callable[[str, float], tuple[np.ndarray, np.ndarray]],
        get_keys: Callable[[], list[str]],
        reference: Callable[[str], Optional[float]],
        units: dict[str, str],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._get_series, self._get_keys, self._reference, self._units = get_series, get_keys, reference, units
        self._busy = False

        self.cbKey = QtWidgets.QComboBox()
        self.cbKey.setToolTip("Channel to analyse")
        self.cbRange = QtWidgets.QComboBox()
        for s, text in self.RANGES:
            self.cbRange.addItem(text, s)
        self.cbRange.setCurrentIndex(1)
        self.chkAuto = QtWidgets.QCheckBox("Update every 2 s")
        self.pbUpdate = QtWidgets.QPushButton("Update")
        self.pbUpdate.setObjectName("primary")
        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(8, 6, 8, 0)
        top.setSpacing(8)
        top.addWidget(self.cbKey)
        top.addWidget(self.cbRange)
        top.addWidget(self.chkAuto)
        top.addStretch(1)
        top.addWidget(self.pbUpdate)

        self.pwAsd = pg.PlotWidget(axisItems={"left": LogAxis("left"), "bottom": LogAxis("bottom")})
        self.pwAdev = pg.PlotWidget(axisItems={"left": LogAxis("left"), "bottom": LogAxis("bottom")})
        for pw in (self.pwAsd, self.pwAdev):
            pw.setLogMode(x=True, y=True)
            pw.showGrid(x=True, y=True)
            pw.setMinimumHeight(160)
            for name in ("left", "bottom"):
                ax = pw.getAxis(name)
                ax.enableAutoSIPrefix(False)
        self.pwAsd.setLabel("bottom", "f (Hz)")
        self.pwAdev.setLabel("bottom", "τ (s)")
        self.curveAsd = self.pwAsd.plot([], [])
        self.curveAdev = self.pwAdev.plot([], [], symbol="o", symbolSize=4)
        self.refAsd = self.pwAsd.plot([], [])
        self.refAdev = self.pwAdev.plot([], [])
        self.lbSummary = QtWidgets.QLabel("Press Update.")
        self.lbSummary.setObjectName("note")
        self.lbSummary.setWordWrap(True)
        self.lbSummary.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 8)
        lay.setSpacing(6)
        lay.addLayout(top)
        lay.addWidget(self.pwAsd, 1)
        lay.addWidget(self.pwAdev, 1)
        summary = QtWidgets.QHBoxLayout()
        summary.setContentsMargins(8, 0, 8, 0)
        summary.addWidget(self.lbSummary)
        lay.addLayout(summary)

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.update_now)
        self.chkAuto.toggled.connect(lambda on: self._timer.start() if on else self._timer.stop())
        self.pbUpdate.clicked.connect(self.update_now)
        self.cbKey.activated.connect(lambda _i: self.update_now())
        self.cbRange.activated.connect(lambda _i: self.update_now())
        self._done.connect(self._show)
        self.refresh_keys()
        self.restyle()

    def refresh_keys(self) -> None:
        cur = self.cbKey.currentText() or "p"
        keys = [k for k in self._get_keys() if not k.startswith(("t", "seq", "dt")) or k.startswith("T")]
        self.cbKey.blockSignals(True)
        self.cbKey.clear()
        self.cbKey.addItems(keys)
        self.cbKey.setCurrentText(cur if cur in keys else "p")
        self.cbKey.blockSignals(False)

    def restyle(self) -> None:
        t = theme.current
        for pw in (self.pwAsd, self.pwAdev):
            theme.style_plot(pw)
        self.curveAsd.setPen(pg.mkPen(t["series1"], width=1))
        self.curveAdev.setPen(pg.mkPen(t["series1"], width=1.5))
        self.curveAdev.setSymbolBrush(pg.mkBrush(t["series1"]))
        self.curveAdev.setSymbolPen(None)
        ref = pg.mkPen(t["text2"], width=1, style=QtCore.Qt.PenStyle.DashLine)
        self.refAsd.setPen(ref)
        self.refAdev.setPen(ref)

    def update_now(self) -> None:
        if self._busy or not self.isVisible():
            return
        key = self.cbKey.currentText()
        if not key:
            return
        t, x = self._get_series(key, float(self.cbRange.currentData()))
        if len(x) < 64:
            self.lbSummary.setText("Not enough data yet.")
            return
        if not np.isfinite(x).any():
            self.lbSummary.setText(f"{key} has no values (e.g. no humidity from this sensor).")
            return
        self._busy = True
        self.pbUpdate.setEnabled(False)
        ref = self._reference(key)
        # copies: the stores keep growing while the worker runs
        args = (np.array(t, dtype=np.float64), np.array(x, dtype=np.float64), key, ref)
        threading.Thread(target=self._work, args=args, daemon=True).start()

    def _work(self, t, x, key, ref) -> None:
        try:
            r = analyze(t, x)
        except Exception as exc:  # shown in the summary
            r = {"error": str(exc)}
        r["key"], r["ref"] = key, ref
        self._done.emit(r)

    def _show(self, r: dict) -> None:
        self._busy = False
        self.pbUpdate.setEnabled(True)
        if "error" in r:
            self.lbSummary.setText(f"Analysis failed: {r['error']}")
            return
        if "asd" not in r:
            self.lbSummary.setText("Not enough data yet.")
            return
        unit = self._units.get(r["key"], "")
        self.pwAsd.setLabel("left", f"ASD ({unit}/√Hz)")
        self.pwAdev.setLabel("left", f"Allan deviation ({unit})")
        self.curveAsd.setData(r["f"], r["asd"])
        self.curveAdev.setData(r["tau"], r["adev"])
        ref = r["ref"]
        if ref:
            f = r["f"][[0, -1]]
            self.refAsd.setData(f, [ref, ref])
            tau = r["tau"][[0, -1]]
            self.refAdev.setData(tau, ref / np.sqrt(2 * tau))
        else:
            self.refAsd.setData([], [])
            self.refAdev.setData([], [])
        scale, su = (1e3, f"m{unit}") if unit == "Pa" else (1.0, unit)
        parts = [
            f"{r['n']:,} samples over {r['span']:.1f} s at {r['fs']:.1f} Sa/s".replace(",", " "),
            f"white-noise floor {r['floor'] * scale:.3g} {su}/√Hz",
            f"σ {r['sigma']:.3g} {unit}",
            f"lowest Allan deviation {r['adev_min']:.3g} {unit} at τ = {r['tau_min']:.3g} s",
        ]
        if ref:
            parts.append(f"datasheet {ref * scale:.3g} {su}/√Hz (dashed)")
        self.lbSummary.setText(" · ".join(parts))
