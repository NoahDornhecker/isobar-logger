"""
Which board recorded the data: the factory ID of the board and the name you gave it.

Every board reports a unique, unchangeable ID as its USB serial number (the Pico's comes from its
flash chip, the Teensy's from its processor, the XIAO's is its MAC address), so no firmware support
is needed. Over WiFi the XIAO sends the same ID itself. Names are stored per ID in the viewer's
settings and stay with the board when the COM port or the address changes.

In files a header line `# board_id=<id> board_name=<name>` tells the board; the name runs to the
end of the line. The ID belongs to the board, not to the sensor wired to it.
"""

from __future__ import annotations

import logging
import re
from typing import Iterable, Optional

import serial.tools.list_ports

log = logging.getLogger(__name__)

NAME_MAX = 24  # characters; the name is part of file names and the status bar


def norm(board_id: Optional[str]) -> str:
    """One spelling: the XIAO's USB serial number has colons, over WiFi it sends its ID without."""
    return re.sub(r"[\s:]+", "", board_id or "").upper()


def read_id(port: str) -> str:
    """ID of the board on a serial port, "" if there is none (simulator, other adapters)."""
    try:
        for p in serial.tools.list_ports.comports():
            if p.device.lower() == port.lower():
                return norm(p.serial_number)
    except Exception as exc:  # never a reason not to connect
        log.warning("No board ID for %s: %s", port, exc)
    return ""


def vid(port: str) -> Optional[int]:
    """USB vendor of a serial port."""
    try:
        return next((p.vid for p in serial.tools.list_ports.comports() if p.device.lower() == port.lower()), None)
    except Exception:
        return None


def clean(name: str) -> str:
    return " ".join(name.split())[:NAME_MAX].strip()


def names() -> dict[str, str]:
    """All named boards, ID -> name (viewer only)."""
    from qtpy import QtCore  # not at the top: the recorder without a window works without Qt

    d = QtCore.QSettings().value("boards")
    return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}


def set_name(board_id: str, name: str) -> None:
    """Name a board ("" forgets the name; viewer only)."""
    from qtpy import QtCore

    s = QtCore.QSettings()
    s.sync()  # another viewer may have named its board meanwhile
    d = names()
    d.pop(board_id, None)
    if name:
        d[board_id] = name
    s.setValue("boards", d)
    s.sync()


def taken_by(name: str, board_id: str) -> Optional[str]:
    """ID of another board that has this name already."""
    return next((i for i, n in names().items() if i != board_id and n.casefold() == name.casefold()), None)


def file_tag(name: str) -> str:
    """The name as the end of a file name: "_Window-sill", or "" without a name."""
    tag = re.sub(r'[<>:"/\\|?*_\s\x00-\x1f]+', "-", name).strip("-. ")
    if tag.lower() in ("sensor2", "events"):  # these endings mark the companion files
        tag += "-board"
    return f"_{tag}" if tag else ""


def header_line(board_id: str, name: str) -> str:
    return f"board_id={board_id}" + (f" board_name={name}" if name else "")


def header_lines(boards: dict[str, str]) -> tuple[str, ...]:
    """One line per board that contributed to the data."""
    return tuple(header_line(i, n) for i, n in boards.items())


def parse_line(body: str) -> Optional[tuple[str, str]]:
    """(ID, name) from a header line, None if it is a different line."""
    m = re.match(r"board_id=(\S+)(?: board_name=(.*))?$", body)
    return (m[1], (m[2] or "").strip()) if m else None


def label(board_names: Iterable[str]) -> str:
    """Names of several boards as text, unnamed ones left out."""
    return ", ".join(dict.fromkeys(n for n in board_names if n))
