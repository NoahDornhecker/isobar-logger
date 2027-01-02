"""
Settings section: temperature correction of the connected (or opened) board's sensors, see correction.py.
"""

from __future__ import annotations

from typing import Any

from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal

import theme
from correction import NONE, Correction, Fit


def load(board_id: str) -> dict[int, Correction]:
    """Saved for this board; NONE for a sensor without one."""
    d = QtCore.QSettings().value("corrections")
    mine: dict[str, Any] = d.get(board_id, {}) if isinstance(d, dict) else {}
    return {ch: Correction(*map(float, mine[str(ch)])) if str(ch) in mine else NONE for ch in (1, 2)}


def save(board_id: str, ch: int, c: Correction) -> None:
    s = QtCore.QSettings()
    s.sync()  # another viewer may have saved its board's meanwhile
    d = s.value("corrections")
    d = dict(d) if isinstance(d, dict) else {}
    mine = dict(d.get(board_id, {}))
    mine.pop(str(ch), None)
    if c.active:
        mine[str(ch)] = list(c)
    d[board_id] = mine
    s.setValue("corrections", {k: v for k, v in d.items() if v})
    s.sync()


class CorrectionSettings(QtWidgets.QWidget):
    changed = Signal(int, object)  # sensor, Correction
    fitRequested = Signal(int, str)  # sensor, "sensor" (the other one) | "recording"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._values = {1: NONE, 2: NONE}
        self.cbSensor = QtWidgets.QComboBox()
        self.cbSensor.addItem("Sensor 1", 1)
        self.cbSensor.addItem("Sensor 2", 2)
        self.sbOffset = self._box(-5000, 5000, 3, 0.1, " Pa", "How much this sensor shows too much at the reference temperature.")
        self.sbCoef = self._box(-100, 100, 4, 0.01, " Pa/K", "How much more it shows per kelvin above the reference temperature.")
        self.sbRef = self._box(-40, 85, 1, 0.5, " °C", "Temperature (as the sensor measures it) at which only the offset applies.")
        self.pbFit = QtWidgets.QPushButton("Fit…")
        self.pbFit.setToolTip("Find the values by comparison with a second sensor that stood beside this one\n"
                              "while the temperature changed by a few kelvin.")
        menu = QtWidgets.QMenu(self.pbFit)
        self.actOther = menu.addAction("To the other sensor of this board")
        self.actOther.triggered.connect(lambda: self.fitRequested.emit(self.sensor, "sensor"))
        menu.addAction("To the recording of another board…").triggered.connect(
            lambda: self.fitRequested.emit(self.sensor, "recording"))
        self.pbFit.setMenu(menu)
        self.pbReset = QtWidgets.QPushButton("None")
        self.pbReset.setToolTip("No correction for this sensor")
        self.pbReset.clicked.connect(lambda: self._set(NONE))
        self.lbNote = QtWidgets.QLabel("")
        self.lbNote.setObjectName("note")
        self.lbNote.setWordWrap(True)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.pbFit)
        buttons.addWidget(self.pbReset)
        f = QtWidgets.QFormLayout(self)
        f.setContentsMargins(0, 0, 0, 0)
        f.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(8)
        self.lbSensor = QtWidgets.QLabel("For")
        f.addRow(self.lbSensor, self.cbSensor)
        f.addRow("Offset", self.sbOffset)
        f.addRow("Coefficient", self.sbCoef)
        f.addRow("Reference", self.sbRef)
        f.addRow(buttons)
        f.addRow(self.lbNote)
        self.cbSensor.currentIndexChanged.connect(self._show)
        self.show_sensor2(False)
        self._show()

    def _box(self, lo: float, hi: float, decimals: int, step: float, suffix: str, tip: str) -> QtWidgets.QDoubleSpinBox:
        b = QtWidgets.QDoubleSpinBox()
        b.setRange(lo, hi)
        b.setDecimals(decimals)
        b.setSingleStep(step)
        b.setSuffix(suffix)
        b.setToolTip(tip)
        b.setKeyboardTracking(False)
        b.editingFinished.connect(self._edited)  # not with every step: each change starts a new file
        return b

    @property
    def sensor(self) -> int:
        return int(self.cbSensor.currentData() or 1)

    def show_sensor2(self, on: bool) -> None:
        if not on:
            self.cbSensor.setCurrentIndex(0)
        self.cbSensor.setVisible(on)
        self.lbSensor.setVisible(on)
        self.actOther.setEnabled(on)

    def set_values(self, values: dict[int, Correction]) -> None:
        self._values = dict(values)
        self._show()

    def _show(self) -> None:
        c = self._values[self.sensor]
        for box, v in ((self.sbOffset, c.offset), (self.sbCoef, c.coef), (self.sbRef, c.t_ref)):
            box.blockSignals(True)
            box.setValue(v)
            box.blockSignals(False)
        name = "p_tc2" if self.sensor == 2 else "p_tc"
        self.note(f"Channel {name} = p − offset − coefficient · (T − reference)" if c.active else
                  f"None: {name} is the same as p. The recorded samples always stay raw.")

    def note(self, text: str, ok: bool = True) -> None:
        self.lbNote.setText(text)
        self.lbNote.setStyleSheet("" if ok else f"color: {theme.current['bad']};")

    def _edited(self) -> None:
        self._set(Correction(self.sbOffset.value(), self.sbCoef.value(), self.sbRef.value()))

    def _set(self, c: Correction) -> None:
        if c == self._values[self.sensor] or not (c.active or self._values[self.sensor].active):
            return
        self._values[self.sensor] = c
        self._show()
        self.changed.emit(self.sensor, c)

    def offer(self, ch: int, other: str, f: Fit) -> None:
        """Show a result and take it over if the user agrees."""
        c = f.correction
        text = (f"Sensor {ch} compared with {other}, {f.hours:.1f} h in common, temperature range {f.span:.1f} K:\n\n"
                f"Offset\t{c.offset:+.2f} Pa at {c.t_ref:.1f} °C\n"
                f"Coefficient\t{c.coef:+.3f} ± {f.error:.3f} Pa/K\n"
                f"Scatter\t{f.rest:.2f} Pa (means of 10 s)\n")
        if abs(c.coef) < 2 * f.error:
            text += "\nThe coefficient is not clearly different from zero. A larger change of temperature would help.\n"
        if QtWidgets.QMessageBox.question(self, "Temperature correction", text + "\nUse these values?") \
                == QtWidgets.QMessageBox.StandardButton.Yes:
            self.cbSensor.setCurrentIndex(ch - 1)
            self._set(c)
