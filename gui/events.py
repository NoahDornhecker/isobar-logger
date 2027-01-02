"""
The event log and the plot markers. Detection and files: pulses.py.

The log holds pulses, notes and alarms (kinds "pulse", "note", "alarm"); every entry becomes a
marker line on the plots with a time axis.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

import pyqtgraph as pg
from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal

import theme
from pulses import (  # noqa: F401 (also for those who import them from here)
    DEFAULT_THRESHOLD, EVENT_FIELDS, EventDetector, classify, clock_text, event_row, events_text, mean_spacing,
    read_events, sample_rate, write_events,
)

KIND_LABEL = {"pulse": "Pulse", "note": "Note", "alarm": "Alarm"}


def kind_color(kind: str) -> str:
    return {"pulse": theme.current["series2"], "note": theme.current["good"], "alarm": theme.current["bad"]}.get(
        kind, theme.current["text2"]
    )


class EventLog(QtWidgets.QWidget):
    """Table of events (newest first), detection switch and threshold.

    Double-clicking a row emits `activated(t)`: the viewer zooms the plots there.
    """

    activated = Signal(float)
    settingsChanged = Signal(dict)
    cleared = Signal()

    COLUMNS = ("Time", "Type", "Peak", "FWHM", "Rise", "Duration", "Sensor 2", "Note")

    def __init__(self, clock: Callable[[float], str], parent=None) -> None:
        super().__init__(parent)
        self._clock = clock
        self.events: list[dict[str, Any]] = []

        self.chkDetect = QtWidgets.QCheckBox("Detect pulses")
        self.chkDetect.setToolTip(
            "Find door and window pulses in the pressure of sensor 1: 10 Hz low-pass minus a 5 s running "
            "median, above the threshold. Reported about 5 s after the pulse."
        )
        self.sbThreshold = QtWidgets.QDoubleSpinBox()
        self.sbThreshold.setRange(0.2, 1000.0)
        self.sbThreshold.setDecimals(1)
        self.sbThreshold.setSingleStep(0.5)
        self.sbThreshold.setSuffix(" Pa")
        self.sbThreshold.setToolTip("|Δp| above this starts an event. About 5× the noise of the filtered signal.")
        self.lbCount = QtWidgets.QLabel("")
        self.lbCount.setObjectName("muted")
        self.pbClear = QtWidgets.QPushButton("Clear list")
        self.pbClear.setToolTip("Empty the list and remove the markers (files keep their entries).")

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(8, 6, 8, 0)
        top.setSpacing(10)
        top.addWidget(self.chkDetect)
        top.addWidget(QtWidgets.QLabel("Threshold"))
        top.addWidget(self.sbThreshold)
        top.addStretch(1)
        top.addWidget(self.lbCount)
        top.addWidget(self.pbClear)

        self.table = QtWidgets.QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        hh = self.table.horizontalHeader()
        hh.setStretchLastSection(True)
        hh.setDefaultAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.table.setToolTip("Double-click a row to show that moment in the plots.")
        self.table.cellDoubleClicked.connect(self._double_clicked)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addLayout(top)
        lay.addWidget(self.table, 1)

        self.set_settings({})
        self.chkDetect.toggled.connect(self._emit)
        self.sbThreshold.editingFinished.connect(self._emit)
        self.pbClear.clicked.connect(self.clear)

    # ---- settings ----------------------------------------------------------------

    def get_settings(self) -> dict[str, Any]:
        return {"detect": self.chkDetect.isChecked(), "threshold": float(self.sbThreshold.value())}

    def set_settings(self, s: dict[str, Any]) -> None:
        s = {"detect": True, "threshold": DEFAULT_THRESHOLD, **(s or {})}
        for w in (self.chkDetect, self.sbThreshold):
            w.blockSignals(True)
        self.chkDetect.setChecked(bool(s["detect"]))
        self.sbThreshold.setValue(float(s["threshold"]))
        for w in (self.chkDetect, self.sbThreshold):
            w.blockSignals(False)

    def _emit(self) -> None:
        self.settingsChanged.emit(self.get_settings())

    # ---- entries -----------------------------------------------------------------

    def add(self, e: dict[str, Any]) -> None:
        self.events.append(e)
        # the list is sorted by time (newest first); live entries go to the top
        row = sum(1 for x in self.events[:-1] if x["t"] > e["t"])
        self.table.insertRow(row)

        def fmt(key: str, f: str) -> str:
            v = e.get(key)
            return "" if v is None or (isinstance(v, float) and not math.isfinite(v)) else f.format(v)

        s2 = ""
        if e.get("peak2") is not None:
            s2 = f"{e['peak2']:+.1f} Pa, {e.get('delay_ms', 0):+.0f} ms"
        kind = e.get("kind", "pulse")
        label = KIND_LABEL.get(kind, kind)
        if kind == "pulse" and e.get("class"):
            label += f" ({e['class']})"
        cells = (
            self._clock(e["t"]),
            label,
            fmt("peak", "{:+.1f} Pa"),
            fmt("fwhm_ms", "{:.0f} ms"),
            fmt("rise_ms", "{:.0f} ms"),
            fmt("dur_s", "{:.2f} s"),
            s2,
            str(e.get("text", "")),
        )
        for col, text in enumerate(cells):
            item = QtWidgets.QTableWidgetItem(text)
            if col == 0:
                item.setData(QtCore.Qt.ItemDataRole.UserRole, float(e["t"]))
            if col == 1:
                from qtpy import QtGui

                item.setForeground(QtGui.QColor(kind_color(kind)))
            self.table.setItem(row, col, item)
        if row == 0:
            self.table.scrollToTop()
        if self.table.rowCount() <= 50:  # later rows rarely need wider columns; keep adding cheap
            self.table.resizeColumnsToContents()
        self._count()

    def _count(self) -> None:
        pulses = sum(1 for e in self.events if e.get("kind") == "pulse")
        others = len(self.events) - pulses
        text = f"{pulses} pulse{'s' * (pulses != 1)}"
        if others:
            text += f", {others} other"
        self.lbCount.setText(text)

    def clear(self) -> None:
        self.events.clear()
        self.table.setRowCount(0)
        self._count()
        self.cleared.emit()

    def resize_columns(self) -> None:
        self.table.resizeColumnsToContents()

    def _double_clicked(self, row: int, _col: int) -> None:
        item = self.table.item(row, 0)
        if item is not None:
            self.activated.emit(float(item.data(QtCore.Qt.ItemDataRole.UserRole)))


class Markers:
    """Vertical lines at the event times in every plot with a time axis (newest MAX only)."""

    MAX = 400

    def __init__(self) -> None:
        self.items: list[tuple[float, str, str]] = []  # (t, kind, label)
        self._version = 0

    def add(self, t: float, kind: str, label: str = "") -> None:
        self.items.append((t, kind, label))
        del self.items[: -self.MAX]
        self._version += 1

    def clear(self) -> None:
        self.items.clear()
        self._version += 1

    def restyle(self) -> None:
        self._version += 1  # colours changed: redraw

    def sync(self, plots) -> None:
        for plot in plots:
            want = plot.keys[0] in ("t", "t2")
            state = getattr(plot, "_marker_state", None)
            key = (self._version, want)
            if state is not None and state[0] == key:
                continue
            lines = state[1] if state is not None else []
            for line in lines:
                plot.plotWidget.removeItem(line)
            lines = []
            if want:
                for t, kind, label in self.items:
                    color = kind_color(kind)
                    opts = {}
                    if label:  # notes carry their text at the top of the line
                        opts = dict(label=label if len(label) <= 32 else label[:31] + "…",
                                    labelOpts={"position": 0.92, "color": color, "anchors": [(0, 0.5), (0, 0.5)]})
                    line = pg.InfiniteLine(
                        pos=t, angle=90, movable=False,
                        pen=pg.mkPen(color, width=1, style=QtCore.Qt.PenStyle.DashLine), **opts,
                    )
                    line.setZValue(-5)
                    plot.plotWidget.addItem(line, ignoreBounds=True)
                    lines.append(line)
            plot._marker_state = (key, lines)
