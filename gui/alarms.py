"""
Alarms: pressure out of range, a sensor that stops sending, strong pulses, auto-save failing.

Only while streaming live (an opened recording raises none). An alarm shows as a red
banner in the status bar, an entry in the event log when it starts and when it clears
(with its duration), optionally a beep, and as the LECO variable `alarm` (1 while any
alarm is on, else 0) when publishing is on.

  pressure  mean of the last second of sensor 1 below min or above max (the mean keeps a
            single noisy sample or a door pulse from triggering it)
  stopped   no samples from a running sensor for 2 s (or five sample intervals at a slow
            fixed rate) while connected; also a broken connection (unplugged, board reset)
  pulse     a detected pulse with |peak| above the limit; shown for 10 s
  saving    auto-save is on and cannot write (always on, without a checkbox)
"""

from __future__ import annotations

import time
from typing import Any, Optional

from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal

DEFAULT_ALARMS: dict[str, Any] = {
    "pressure": False,
    "p_min": 95000.0,
    "p_max": 105000.0,
    "stopped": True,
    "pulse": False,
    "pulse_pa": 40.0,
    "sound": False,
}
STOPPED_S = 2.0
PULSE_SHOW_S = 10.0


class AlarmMonitor:
    """Which alarms are on; reports when one starts or clears."""

    def __init__(self) -> None:
        self.active: dict[str, tuple[float, str]] = {}  # name -> (since, text)

    def update(self, conditions: dict[str, Optional[str]], now: Optional[float] = None) -> list[dict[str, Any]]:
        """conditions: name -> text while the condition holds, None when it does not.
        Returns changes: {"name", "text", "started": bool, "lasted": s (when cleared)}."""
        now = time.monotonic() if now is None else now
        changes = []
        for name, text in conditions.items():
            if text and name not in self.active:
                self.active[name] = (now, text)
                changes.append({"name": name, "text": text, "started": True})
            elif text and name in self.active:
                self.active[name] = (self.active[name][0], text)  # keep the latest numbers
            elif not text and name in self.active:
                since, old = self.active.pop(name)
                changes.append({"name": name, "text": old, "started": False, "lasted": now - since})
        return changes

    def clear(self) -> list[dict[str, Any]]:
        return self.update({name: None for name in list(self.active)})

    @property
    def on(self) -> bool:
        return bool(self.active)

    def banner(self) -> str:
        return " · ".join(text for _since, text in self.active.values())


class AlarmSettings(QtWidgets.QWidget):
    """Settings section for the alarms."""

    changed = Signal(dict)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.chkPressure = QtWidgets.QCheckBox("Pressure outside")
        self.sbMin = QtWidgets.QDoubleSpinBox()
        self.sbMax = QtWidgets.QDoubleSpinBox()
        for sb in (self.sbMin, self.sbMax):
            sb.setRange(30000.0, 125000.0)
            sb.setDecimals(0)
            sb.setSingleStep(100.0)
            sb.setSuffix(" Pa")
            sb.setGroupSeparatorShown(False)
        self.sbMin.setToolTip("Alarm when the mean of the last second falls below this")
        self.sbMax.setToolTip("Alarm when the mean of the last second rises above this")
        rng = QtWidgets.QHBoxLayout()
        rng.setContentsMargins(0, 0, 0, 0)
        rng.setSpacing(6)
        rng.addWidget(self.sbMin, 1)
        rng.addWidget(QtWidgets.QLabel("–"))
        rng.addWidget(self.sbMax, 1)
        self.chkStopped = QtWidgets.QCheckBox(f"A sensor stops sending ({STOPPED_S:g} s)")
        self.chkPulse = QtWidgets.QCheckBox("Pulse stronger than")
        self.chkPulse.setToolTip("Needs “Detect pulses” in the event log")
        self.sbPulse = QtWidgets.QDoubleSpinBox()
        self.sbPulse.setRange(0.5, 10000.0)
        self.sbPulse.setDecimals(1)
        self.sbPulse.setSuffix(" Pa")
        self.chkSound = QtWidgets.QCheckBox("Beep when an alarm starts")

        f = QtWidgets.QFormLayout(self)
        f.setContentsMargins(0, 0, 0, 0)
        f.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        f.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(8)
        f.addRow(self.chkPressure, rng)
        f.addRow(self.chkStopped)
        f.addRow(self.chkPulse, self.sbPulse)
        f.addRow(self.chkSound)

        self.set_config(DEFAULT_ALARMS)
        for chk in (self.chkPressure, self.chkStopped, self.chkPulse, self.chkSound):
            chk.toggled.connect(self._emit)
        for sb in (self.sbMin, self.sbMax, self.sbPulse):
            sb.editingFinished.connect(self._emit)

    def get_config(self) -> dict[str, Any]:
        return {
            "pressure": self.chkPressure.isChecked(),
            "p_min": float(self.sbMin.value()),
            "p_max": float(self.sbMax.value()),
            "stopped": self.chkStopped.isChecked(),
            "pulse": self.chkPulse.isChecked(),
            "pulse_pa": float(self.sbPulse.value()),
            "sound": self.chkSound.isChecked(),
        }

    def set_config(self, cfg: dict[str, Any]) -> None:
        cfg = {**DEFAULT_ALARMS, **(cfg or {})}
        widgets = (self.chkPressure, self.sbMin, self.sbMax, self.chkStopped, self.chkPulse, self.sbPulse, self.chkSound)
        for w in widgets:
            w.blockSignals(True)
        self.chkPressure.setChecked(bool(cfg["pressure"]))
        self.sbMin.setValue(float(cfg["p_min"]))
        self.sbMax.setValue(float(cfg["p_max"]))
        self.chkStopped.setChecked(bool(cfg["stopped"]))
        self.chkPulse.setChecked(bool(cfg["pulse"]))
        self.sbPulse.setValue(float(cfg["pulse_pa"]))
        self.chkSound.setChecked(bool(cfg["sound"]))
        for w in widgets:
            w.blockSignals(False)
        self._enable()

    def _enable(self) -> None:
        for sb in (self.sbMin, self.sbMax):
            sb.setEnabled(self.chkPressure.isChecked())
        self.sbPulse.setEnabled(self.chkPulse.isChecked())

    def _emit(self) -> None:
        self._enable()
        self.changed.emit(self.get_config())
