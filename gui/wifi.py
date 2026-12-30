"""
Boards with WiFi (XIAO ESP32-C6): choosing their network over USB, and finding them on it.

The board stores the network itself; the viewer never saves the password. Once the board is on
the network it answers there with the same protocol as on USB (firmware/src/net.h), on TCP port
5810. It is found by a UDP broadcast ("ISOBAR?"), so its address may change. That only reaches
boards on the same local network as this computer.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import select
import socket
import time
from typing import Any, Optional

from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal

import theme

log = logging.getLogger(__name__)

PORT = 5810
WIFI_BOARDS = ("xiao_c6",)  # #INFO board=...


# ---------------------------------------------------------------------- addresses


def is_address(text: str) -> bool:
    """Whether the port box holds a network address (192.168.1.20, name.local, host:port)."""
    if re.fullmatch(r"COM\d+", text, re.I) or text.startswith("/"):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(:\d+)?|[A-Za-z0-9-]+:\d+|localhost", text))


def split_address(text: str) -> tuple[str, int]:
    host, _, port = text.partition(":")
    return host, int(port) if port else PORT


def parse_kv(line: str) -> dict[str, str]:
    return dict(kv.split("=", 1) for kv in line.split()[1:] if "=" in kv)


def to_hex(text: str) -> str:
    return text.encode("utf-8").hex().upper() or "-"


def from_hex(text: str) -> str:
    try:
        return "" if text == "-" else bytes.fromhex(text).decode("utf-8", errors="replace")
    except ValueError:
        return ""


# ------------------------------------------------------------------ finding boards


def _local_addresses() -> list[str]:
    """One address per network adapter: a broadcast only leaves through the adapter it is bound to."""
    try:
        found = {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        found = set()
    return sorted(a for a in found if not ipaddress.ip_address(a).is_loopback) or [""]


def discover(timeout: float = 0.8, targets: tuple[str, ...] = ("255.255.255.255",)) -> list[dict[str, str]]:
    """Boards that answer on the local network: dicts with ip, port, id, board."""
    socks = []
    for address in _local_addresses():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind((address, 0))
            socks.append(s)
        except OSError:
            s.close()
    boards: dict[str, dict[str, str]] = {}
    try:
        end = time.monotonic() + timeout
        again = 0.0
        while (now := time.monotonic()) < end:
            if now >= again:  # UDP may get lost: ask more than once
                again = now + timeout / 3
                for s in socks:
                    for t in targets:
                        try:
                            s.sendto(b"ISOBAR?\n", (t, PORT))
                        except OSError:
                            pass  # adapter without a connection
            for s in select.select(socks, [], [], min(end, again) - now if min(end, again) > now else 0)[0]:
                try:
                    data, (ip, _) = s.recvfrom(256)
                except OSError:
                    continue
                line = data.decode(errors="replace").strip()
                if line.startswith("#HELLO isobar"):
                    b = parse_kv(line)
                    if b.get("id"):
                        boards[b["id"]] = {"ip": ip, "port": b.get("port", str(PORT)), "id": b["id"],
                                           "board": b.get("board", "")}
    finally:
        for s in socks:
            s.close()
    return list(boards.values())


def address_text(board: dict[str, str]) -> str:
    return board["ip"] + ("" if board["port"] == str(PORT) else f":{board['port']}")


def known() -> dict[str, dict[str, str]]:
    """Boards seen on WiFi before, ID -> {address, board}."""
    d = QtCore.QSettings().value("wifi_boards")
    return {str(k): dict(v) for k, v in d.items()} if isinstance(d, dict) else {}


def remember(board_id: str, address: str, board: str) -> None:
    if not board_id or not address:
        return
    d = known()
    entry = {"address": address, "board": board}
    if d.get(board_id) != entry:
        # an address belongs to one board only: forget who had it before
        d = {k: v for k, v in d.items() if v.get("address") != address}
        d[board_id] = entry
        QtCore.QSettings().setValue("wifi_boards", d)


def id_at(address: str) -> str:
    """ID of the board last seen at this address."""
    return next((i for i, b in known().items() if b.get("address") == address), "")


# --------------------------------------------------------------- settings section


def quality(rssi: int) -> str:
    return "good" if rssi >= -60 else "fair" if rssi >= -72 else "weak"


class WifiSettings(QtWidgets.QWidget):
    """Settings section: network, password, what the board reports."""

    commandRequested = Signal(str)  # to the board
    connectRequested = Signal(str)  # switch from USB to this address

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._usb = False
        self._trying = ""  # network sent to the board, no result yet
        self._problem = ""  # why the last one did not work
        self._enterprise: set[str] = set()
        self._address = ""

        self.cbNet = QtWidgets.QComboBox()
        self.cbNet.setEditable(True)
        self.cbNet.setInsertPolicy(QtWidgets.QComboBox.InsertPolicy.NoInsert)
        self.cbNet.setMinimumContentsLength(10)
        self.cbNet.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cbNet.lineEdit().setPlaceholderText("Network name")
        self.cbNet.setToolTip("Network the board should join. Find lists what the board receives; "
                              "a hidden network can be typed in. The board only has 2.4 GHz WiFi.")
        self.pbFind = QtWidgets.QPushButton("Find")
        self.pbFind.setToolTip("List the networks the board receives")
        self.lePass = QtWidgets.QLineEdit()
        self.lePass.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.lePass.setMaxLength(64)
        self.lePass.setToolTip("Sent to the board over USB and stored there, unencrypted. The viewer does not "
                               "save it. Leave empty for an open network.")
        self.chkShow = QtWidgets.QCheckBox("Show password")
        self.pbJoin = QtWidgets.QPushButton("Save on board")
        self.pbJoin.setToolTip("Send the network to the board. It is saved there once the connection has worked.")
        self.pbForget = QtWidgets.QPushButton("Forget")
        self.pbForget.setToolTip("Delete the network from the board")
        self.lbState = QtWidgets.QLabel("–")
        self.lbState.setWordWrap(True)
        self.lbState.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.pbUse = QtWidgets.QPushButton("Switch to WiFi")
        self.pbUse.setToolTip("Disconnect USB and receive the data over WiFi. The board needs about 10 s to join "
                              "the network, because its radio is off while it is used over USB.")
        self.chkSleep = QtWidgets.QCheckBox("Radio sleep")
        self.chkSleep.setToolTip("Let the radio sleep between data packets while the data comes over WiFi. The case "
                                 "stays cooler, and the data arrives in steps of about 0.25 s. Saved on the board.")

        net = QtWidgets.QHBoxLayout()
        net.setSpacing(6)
        net.addWidget(self.cbNet, 1)
        net.addWidget(self.pbFind)
        buttons = QtWidgets.QHBoxLayout()
        buttons.setSpacing(6)
        buttons.addWidget(self.pbJoin, 2)
        buttons.addWidget(self.pbForget, 1)
        f = QtWidgets.QFormLayout(self)
        f.setContentsMargins(0, 0, 0, 0)
        f.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        f.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(8)
        f.addRow("Network", net)
        f.addRow("Password", self.lePass)
        f.addRow("", self.chkShow)
        f.addRow(buttons)
        f.addRow("", self.chkSleep)
        f.addRow("Status", self.lbState)
        f.addRow(self.pbUse)

        self.chkShow.toggled.connect(lambda on: self.lePass.setEchoMode(
            QtWidgets.QLineEdit.EchoMode.Normal if on else QtWidgets.QLineEdit.EchoMode.Password))
        self.pbFind.clicked.connect(self._find)
        self.pbJoin.clicked.connect(self._join)
        self.lePass.returnPressed.connect(self._join)
        self.pbForget.clicked.connect(lambda: self.commandRequested.emit("wifi forget"))
        self.chkSleep.clicked.connect(lambda on: self.commandRequested.emit(f"wifi sleep {'on' if on else 'off'}"))
        self.pbUse.clicked.connect(lambda: self.connectRequested.emit(self._address))
        self.set_link("")

    def set_link(self, link: str) -> None:
        """How the board is connected: "usb", "wifi" or "" (not at all)."""
        self._usb = link == "usb"
        for w in (self.cbNet, self.pbFind, self.lePass, self.chkShow, self.pbJoin, self.pbForget):
            w.setEnabled(self._usb)
        self.chkSleep.setEnabled(False)  # until the board reports it
        self.pbUse.setVisible(False)
        self._trying = self._problem = self._address = ""
        self.pbFind.setText("Find")
        if link == "wifi":
            self._show("Connected over WiFi. To change the network, connect the board by USB.")
        elif not link:
            self._show("Connect the board by USB to choose its network.")

    def signal(self, rssi: int) -> None:
        """Signal strength while the data comes over WiFi."""
        self._show(f"Connected over WiFi, signal {rssi} dBm ({quality(rssi)}). "
                   "To change the network, connect the board by USB.")

    def received(self, line: str) -> Optional[dict[str, Any]]:
        """A #WIFI, #NET or #NETS line. Returns the state for #WIFI."""
        kv = parse_kv(line)
        ssid = from_hex(kv.get("ssid", "-"))
        if line.startswith("#NETS"):
            self.pbFind.setText("Find")
            self.pbFind.setEnabled(self._usb)
            if kv.get("error") == "1":
                self._show("The board could not search for networks. Try again.", False)
            elif kv.get("n") == "0":
                self._show("The board receives no network. It only has 2.4 GHz WiFi.", False)
            else:
                self.cbNet.showPopup()
        elif line.startswith("#NET"):
            self.cbNet.addItem(ssid, kv.get("ssid"))
            tip = f"{kv.get('rssi')} dBm"
            if kv.get("sec") == "enterprise":
                self._enterprise.add(ssid)
                tip += ", needs a user name: not supported"
            elif kv.get("sec") == "open":
                tip += ", open"
            self.cbNet.setItemData(self.cbNet.count() - 1, tip, QtCore.Qt.ItemDataRole.ToolTipRole)
        elif line.startswith("#WIFI"):
            self._state(kv, ssid)
            return kv
        return None

    def _state(self, kv: dict[str, str], ssid: str) -> None:
        state = kv.get("state")
        if "sleep" in kv:  # not in older firmware
            self.chkSleep.setEnabled(True)
            self.chkSleep.setChecked(kv["sleep"] == "1")
        self._address = address_text(kv) if kv.get("ip") else ""
        if state == "connected":
            rssi = int(kv.get("rssi", 0) or 0)
            text = f"Connected to {ssid}, address {self._address}, signal {rssi} dBm ({quality(rssi)})."
            if self._trying == ssid:
                self._problem = self._trying = ""
                self.lePass.clear()
            if not self.cbNet.currentText():
                self.cbNet.setEditText(ssid)
            self._show(f"{self._problem} {text}".strip(), not self._problem)
        elif state == "paused":  # USB is in use; the address is from the last time on the network
            self._address = self._address or known().get(kv.get("id", ""), {}).get("address", "")
            if not self.cbNet.currentText():
                self.cbNet.setEditText(ssid)
            text = f"{ssid} is saved" + (f", address {self._address}" if self._address else "")
            self._show(f"{self._problem} {text}. The radio is off while the data comes over USB.".strip(),
                       not self._problem)
        elif state == "joining":
            if not self._problem:
                self._show(f"Joining {ssid} …")
        elif state == "failed":
            why = {
                "password": "the password is probably wrong",
                "notfound": "the board does not receive it (it only has 2.4 GHz WiFi)",
            }.get(kv.get("reason", ""), f"no connection (code {kv.get('code', '?')})")
            tail = "." if kv.get("saved") == "1" else ". It was not saved."
            self._problem = f"Could not join {ssid}: {why}{tail}"
            self._trying = ""
            self._show(self._problem, False)
        elif not self._problem:
            self._show("No network set")
        self.pbUse.setVisible(self._usb and bool(self._address))
        self.pbForget.setEnabled(self._usb and kv.get("saved") == "1")

    def _find(self) -> None:
        text = self.cbNet.currentText()
        self.cbNet.clear()
        self.cbNet.setEditText(text)
        self._enterprise.clear()
        self.pbFind.setText("Searching")
        self.pbFind.setEnabled(False)
        self.commandRequested.emit("wifi scan")

    def _join(self) -> None:
        ssid, password = self.cbNet.currentText(), self.lePass.text()
        i = self.cbNet.findText(ssid, QtCore.Qt.MatchFlag.MatchExactly | QtCore.Qt.MatchFlag.MatchCaseSensitive)
        name = (self.cbNet.itemData(i) if i >= 0 else None) or to_hex(ssid)  # as received, whatever its encoding
        n = len(password.encode("utf-8"))
        if not ssid or len(name) > 64:
            self._show("Choose a network first." if not ssid else "This network name is too long.", False)
        elif ssid in self._enterprise:
            self._show(f"{ssid} needs a user name (enterprise login). The board only supports networks with a "
                       "password.", False)
        elif n and not (8 <= n <= 63 or re.fullmatch(r"[0-9A-Fa-f]{64}", password)):
            self._show("A WiFi password has 8 to 63 characters.", False)
        else:
            self._trying, self._problem = ssid, ""
            self._show(f"Joining {ssid} …")
            self.commandRequested.emit(f"wifi join {name} {to_hex(password)}")

    def _show(self, text: str, ok: bool = True) -> None:
        self.lbState.setText(text)
        self.lbState.setStyleSheet("" if ok else f"color: {theme.current['bad']};")
