"""
Settings section: automatic saving (recording.py) and how much stays in memory.
"""

from __future__ import annotations

import os
from typing import Any

from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal

import parquet
import theme
from recording import DEFAULT_RECORDING, default_folder


class RecordingSettings(QtWidgets.QWidget):
    """Settings section: automatic saving and how much stays in memory."""

    changed = Signal(dict)

    KEEP = ((0, "Everything"), (1, "Last hour"), (6, "Last 6 hours"), (24, "Last 24 hours"))
    FINISH = (("csv", "Leave as CSV"), ("gz", "Compress (.csv.gz)"), ("parquet", "Convert to Parquet"))
    EVERY = ((1, "Every hour"), (6, "Every 6 hours"), (24, "Every day"))

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.chkEnabled = QtWidgets.QCheckBox("Save all samples automatically")
        self.chkEnabled.setToolTip(
            "Write every sample to disk while it is recorded (a crash loses at most about a second, a power cut about two)."
        )
        self.leFolder = QtWidgets.QLineEdit()
        self.leFolder.setPlaceholderText(default_folder())
        self.leFolder.setToolTip("Folder for the files. Empty: the default shown.")
        self.pbFolder = QtWidgets.QToolButton()
        self.pbFolder.setText("…")
        self.pbFolder.setToolTip("Choose the folder")
        self.pbOpen = QtWidgets.QToolButton()
        self.pbOpen.setText("Open")
        self.pbOpen.setToolTip("Show the folder in the file manager")
        folder = QtWidgets.QHBoxLayout()
        folder.setContentsMargins(0, 0, 0, 0)
        folder.setSpacing(4)
        folder.addWidget(self.leFolder, 1)
        folder.addWidget(self.pbFolder)
        folder.addWidget(self.pbOpen)
        self.cbEvery = QtWidgets.QComboBox()
        for h, text in self.EVERY:
            self.cbEvery.addItem(text, h)
        self.cbEvery.setToolTip("Start a new file at every full hour / 6 hours / day (UTC, like the time axis).")
        self.cbFinish = QtWidgets.QComboBox()
        for key, text in self.FINISH:
            self.cbFinish.addItem(text, key)
        self.cbFinish.setToolTip(
            "What happens to a file when the next one starts. The file being written is always plain CSV.\n"
            "Compressed: about 4x smaller. Parquet: about 6x smaller and faster to read, e.g. with pandas,\n"
            "but the viewer 1.0.0 and the Android app cannot open it."
        )
        if not parquet.available():
            item = self.cbFinish.model().item(self.cbFinish.findData("parquet"))
            item.setEnabled(False)
            item.setText("Parquet (needs: pip install pyarrow)")
        self.cbKeep = QtWidgets.QComboBox()
        for h, text in self.KEEP:
            self.cbKeep.addItem(text, h)
        self.cbKeep.setToolTip(
            "Older samples leave the memory and the plots, but stay in the files. "
            "Only while saving automatically, so nothing is lost. Lets the viewer run for weeks."
        )
        self.chkClock = QtWidgets.QCheckBox("Opened recordings: times by the PC clock")
        self.chkClock.setToolTip(
            "While recording, the board's clock is compared with the computer's every minute (firmware 1.1.0 or newer).\n"
            "With this on, Open moves the times of the samples accordingly, e.g. to compare two boards. The files stay as they are."
        )
        self.lbStatus = QtWidgets.QLabel("–")
        self.lbStatus.setObjectName("note")
        self.lbStatus.setWordWrap(True)
        self.lbStatus.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)

        f = QtWidgets.QFormLayout(self)
        f.setContentsMargins(0, 0, 0, 0)
        f.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        f.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(8)
        f.addRow(self.chkEnabled)
        f.addRow("Folder", folder)
        f.addRow("New file", self.cbEvery)
        f.addRow("Finished files", self.cbFinish)
        f.addRow("In memory", self.cbKeep)
        f.addRow(self.lbStatus)
        f.addRow(self.chkClock)

        self.set_config(DEFAULT_RECORDING)
        self.chkEnabled.toggled.connect(self._emit)
        self.chkClock.toggled.connect(self._emit)
        self.cbFinish.currentIndexChanged.connect(self._emit)
        self.cbEvery.currentIndexChanged.connect(self._emit)
        self.cbKeep.currentIndexChanged.connect(self._emit)
        self.leFolder.editingFinished.connect(self._emit_if_changed)
        self.pbFolder.clicked.connect(self._choose_folder)
        self.pbOpen.clicked.connect(self._open_folder)

    def get_config(self) -> dict[str, Any]:
        return {
            "enabled": self.chkEnabled.isChecked(),
            "folder": self.leFolder.text().strip(),
            "every_h": self.cbEvery.currentData() or 1,
            "compress": self.cbFinish.currentData() == "gz",
            "parquet": self.cbFinish.currentData() == "parquet",
            "pc_clock": self.chkClock.isChecked(),
            "keep_h": self.cbKeep.currentData() or 0,
        }

    def set_config(self, cfg: dict[str, Any]) -> None:
        cfg = {**DEFAULT_RECORDING, **(cfg or {})}
        widgets = (self.chkEnabled, self.leFolder, self.cbEvery, self.cbFinish, self.cbKeep, self.chkClock)
        for w in widgets:
            w.blockSignals(True)
        self.chkEnabled.setChecked(bool(cfg["enabled"]))
        self.leFolder.setText(str(cfg["folder"]))
        self.cbEvery.setCurrentIndex(max(self.cbEvery.findData(int(cfg["every_h"])), 0))
        finish = "parquet" if cfg["parquet"] and parquet.available() else "gz" if cfg["compress"] or cfg["parquet"] else "csv"
        self.cbFinish.setCurrentIndex(self.cbFinish.findData(finish))
        self.chkClock.setChecked(bool(cfg["pc_clock"]))
        self.cbKeep.setCurrentIndex(max(self.cbKeep.findData(int(cfg["keep_h"])), 0))
        for w in widgets:
            w.blockSignals(False)
        self._last = self.get_config()
        self._enable()

    def show_status(self, text: str, ok: bool) -> None:
        self.lbStatus.setText(text)
        self.lbStatus.setStyleSheet("" if ok else f"color: {theme.current['bad']};")

    def _enable(self) -> None:
        on = self.chkEnabled.isChecked()
        for w in (self.leFolder, self.pbFolder, self.cbEvery, self.cbFinish, self.cbKeep):
            w.setEnabled(on)

    def _emit(self) -> None:
        self._enable()
        self._last = self.get_config()
        self.changed.emit(self._last)

    def _emit_if_changed(self) -> None:
        if self.get_config() != self._last:
            self._emit()

    def _choose_folder(self) -> None:
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Folder for the recordings", self.leFolder.text() or default_folder()
        )
        if path:
            self.leFolder.setText(os.path.normpath(path))
            self._emit_if_changed()

    def _open_folder(self) -> None:
        path = self.leFolder.text().strip() or default_folder()
        os.makedirs(path, exist_ok=True)
        from qtpy import QtGui

        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
