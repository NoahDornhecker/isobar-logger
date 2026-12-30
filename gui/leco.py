"""
Optional publishing of the live values via the LECO data protocol (pyleco).

A pyleco DataLogger (e.g. on another computer) can then record
the pressure next to its other variables. Subscribe to `<name>.p`, `<name>.T`, ...
(the name is set in the settings panel, default "IsobarLogger").

Every publish interval one message carries the statistics of the samples that arrived
since the last one. The DataLogger averages what it received between two of its data
points, so publishing about twice as fast as the DataLogger samples gives every data
point at least one value. The full-rate data stays in the viewer and its CSV files.

pyleco is only imported when publishing is switched on; without it the viewer works
as before.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Optional

from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal, Slot

import theme

DEFAULT_LECO: dict[str, Any] = {
    "enabled": False,
    "name": "IsobarLogger",
    "host": "localhost",
    "namespace": "",  # empty: ask the Coordinator
    "rate": 50.0,  # Hz; ~2x the DataLogger's rate, so each of its data points gets a value
}

VARIABLES_1 = ("p", "p_min", "p_max", "dp", "T")
VARIABLES_RH = ("RH",)
VARIABLES_2 = ("p2", "T2", "dp12", "pavg")
VARIABLES_ALARM = ("alarm",)  # 1 while an alarm is on (when alarms are enabled)


class LecoPublisher(QtCore.QObject):
    """Publishes dicts via a pyleco DataPublisher as `<namespace>.<name>`.

    The namespace comes from the settings or, if empty, from a short sign-in at the
    Coordinator (in a thread, so a missing Coordinator does not block the GUI; it is
    retried every few seconds).
    """

    status = Signal(str, bool)  # text, ok
    _namespace_found = Signal(int, object)  # attempt, namespace or exception

    RETRY_MS = 5000

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.publisher = None  # pyleco DataPublisher once the namespace is known
        self.full_name = ""
        self._cfg: dict[str, Any] = dict(DEFAULT_LECO)
        self._attempt = 0  # invalidates answers of earlier attempts
        self._retry = QtCore.QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._connect)
        self._namespace_found.connect(self._on_namespace)

    @property
    def active(self) -> bool:
        return self.publisher is not None

    def start(self, cfg: dict[str, Any]) -> None:
        self.stop(quiet=True)
        self._cfg = dict(cfg)
        try:
            import pyleco  # noqa: F401
        except ImportError:
            self.status.emit("pyleco is not installed. Install it with: pip install pyleco", False)
            return
        self._connect()

    def stop(self, quiet: bool = False) -> None:
        self._attempt += 1
        self._retry.stop()
        if self.publisher is not None:
            self.publisher.close()
            self.publisher = None
        if not quiet:
            self.status.emit("Off", True)

    def _connect(self) -> None:
        self._attempt += 1
        ns = self._cfg["namespace"].strip()
        if ns:
            self._open(ns)
            return
        host = self._cfg["host"]
        self.status.emit(f"Asking the Coordinator at {host} for the namespace…", True)
        threading.Thread(
            target=self._ask_namespace, args=(self._attempt, host, self._cfg["name"]), daemon=True
        ).start()

    def _ask_namespace(self, attempt: int, host: str, name: str) -> None:
        """Worker thread: sign in briefly to learn the namespace."""
        try:
            from pyleco.utils.communicator import Communicator

            # own name for the probe, so it never clashes with a running component
            with Communicator(name=f"{name}_probe{os.getpid()}", host=host, timeout=1) as com:
                ns = com.namespace
            self._namespace_found.emit(attempt, ns)
        except Exception as exc:
            self._namespace_found.emit(attempt, exc)

    @Slot(int, object)
    def _on_namespace(self, attempt: int, result: object) -> None:
        if attempt != self._attempt:
            return  # stopped or restarted meanwhile
        if isinstance(result, str) and result:
            self._open(result)
            return
        host = self._cfg["host"]
        if isinstance(result, (TimeoutError, ConnectionRefusedError)):
            text = f"No Coordinator answers at {host}:12300."
        else:
            text = f"Asking the Coordinator at {host}:12300 failed: {result}."
        self.status.emit(text + " Retrying every few seconds; or enter the namespace by hand.", False)
        self._retry.start(self.RETRY_MS)

    def _open(self, namespace: str) -> None:
        from pyleco.utils.data_publisher import DataPublisher

        self.full_name = f"{namespace}.{self._cfg['name']}"
        self.publisher = DataPublisher(full_name=self.full_name, host=self._cfg["host"])
        self.status.emit(
            f"Publishing as {self.full_name} at {self._cfg['rate']:g} Hz "
            f"(through the proxy server at {self._cfg['host']}:11100)",
            True,
        )

    def publish(self, data: dict[str, float]) -> None:
        if self.publisher is not None and data:
            try:
                self.publisher.send_data(data)
            except Exception as exc:  # never let publishing disturb the recording
                self.status.emit(f"Publishing failed: {exc}", False)


class LecoSettings(QtWidgets.QWidget):
    """Settings section: switch, name, host, namespace, rate, status."""

    changed = Signal(dict)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.chkEnabled = QtWidgets.QCheckBox("Publish live values")
        self.chkEnabled.setToolTip("Send the values to a pyleco DataLogger via the LECO data protocol.")
        self.leName = QtWidgets.QLineEdit()
        self.leName.setToolTip("Component name; the DataLogger subscribes to <name>.p, <name>.T, …")
        self.leHost = QtWidgets.QLineEdit()
        self.leHost.setToolTip("Computer running the Coordinator and the proxy server.")
        self.leNamespace = QtWidgets.QLineEdit()
        self.leNamespace.setPlaceholderText("from the Coordinator")
        self.leNamespace.setToolTip("Leave empty to ask the Coordinator (its namespace, usually the host name).")
        self.sbRate = QtWidgets.QDoubleSpinBox()
        self.sbRate.setRange(1.0, 200.0)
        self.sbRate.setDecimals(0)
        self.sbRate.setSuffix(" Hz")
        self.sbRate.setToolTip(
            "Messages per second, each with the statistics of the samples since the last one. "
            "About twice the DataLogger's rate gives each of its data points at least one value."
        )
        self.lbStatus = QtWidgets.QLabel("Off")
        self.lbStatus.setWordWrap(True)
        self.lbStatus.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbVars = QtWidgets.QLabel("")
        self.lbVars.setObjectName("note")
        self.lbVars.setWordWrap(True)
        self.lbVars.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)

        f = QtWidgets.QFormLayout(self)
        f.setContentsMargins(0, 0, 0, 0)
        f.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        f.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(8)
        f.addRow("", self.chkEnabled)
        f.addRow("Name", self.leName)
        f.addRow("Host", self.leHost)
        f.addRow("Namespace", self.leNamespace)
        f.addRow("Rate", self.sbRate)
        f.addRow("Status", self.lbStatus)
        f.addRow("", self.lbVars)

        self.set_config(DEFAULT_LECO)
        self.chkEnabled.toggled.connect(self._emit)
        for le in (self.leName, self.leHost, self.leNamespace):
            le.editingFinished.connect(self._emit_if_changed)
        self.sbRate.editingFinished.connect(self._emit_if_changed)
        self._last = self.get_config()

    def get_config(self) -> dict[str, Any]:
        return {
            "enabled": self.chkEnabled.isChecked(),
            "name": self.leName.text().strip() or DEFAULT_LECO["name"],
            "host": self.leHost.text().strip() or DEFAULT_LECO["host"],
            "namespace": self.leNamespace.text().strip(),
            "rate": float(self.sbRate.value()),
        }

    def set_config(self, cfg: dict[str, Any]) -> None:
        cfg = {**DEFAULT_LECO, **(cfg or {})}
        for w in (self.chkEnabled, self.leName, self.leHost, self.leNamespace, self.sbRate):
            w.blockSignals(True)
        self.chkEnabled.setChecked(bool(cfg["enabled"]))
        self.leName.setText(str(cfg["name"]))
        self.leHost.setText(str(cfg["host"]))
        self.leNamespace.setText(str(cfg["namespace"]))
        self.sbRate.setValue(float(cfg["rate"]))
        for w in (self.chkEnabled, self.leName, self.leHost, self.leNamespace, self.sbRate):
            w.blockSignals(False)
        self._last = self.get_config()
        self.show_variables(False, False)

    def show_variables(self, humidity: bool, sensor2: bool, alarm: bool = False) -> None:
        names = (VARIABLES_1 + (VARIABLES_RH if humidity else ()) + (VARIABLES_2 if sensor2 else ())
                 + (VARIABLES_ALARM if alarm else ()))
        name = self.get_config()["name"]
        self.lbVars.setText("DataLogger variables: " + ", ".join(f"{name}.{v}" for v in names))

    def show_status(self, text: str, ok: bool) -> None:
        self.lbStatus.setText(text)
        self.lbStatus.setProperty("error", not ok)
        self.lbStatus.setStyleSheet("" if ok else f"color: {theme.current['bad']};")

    def _emit(self) -> None:
        self._last = self.get_config()
        self.changed.emit(self._last)

    def _emit_if_changed(self) -> None:
        if self.get_config() != self._last:
            self._emit()
