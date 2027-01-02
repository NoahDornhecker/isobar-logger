"""
Connections to a board: USB serial port and WiFi (no Qt: also used by the recorder without a window).

A link runs in a thread of its own (run()) and reports through the functions on_batch, on_message, ...
"""

from __future__ import annotations

import logging
import queue
import socket
import time
from typing import Any, Callable, Optional

import numpy as np
import serial

import boards
import network
from clocksync import ClockReading, ClockSync
from network import parse_kv

log = logging.getLogger("isobar_logger")

ESPRESSIF_VID = 0x303A

DEFAULT_SETTINGS: dict[str, Any] = {
    "sensor": "auto",
    "bus": "i2c",
    "addr": "auto",
    "cs": 10,
    "clk_khz": 0,
    "osr_p": 1,
    "osr_t": 1,
    "osr_h": 1,  # BME280 humidity, 0 = off; ignored by the other sensors
    "iir": 0,
    "rate": 0.0,  # 0 = max
    # second sensor; it uses the acquisition settings above
    "s2_mode": "auto",  # off | auto | bmp280 | bme280 | bmp581; auto: use a second sensor if one is found
    "s2_bus": "i2c",
    "s2_addr": "auto",
    "s2_cs": 9,
}


def settings_to_command(s: dict[str, Any]) -> str:
    return (
        f"set sensor={s['sensor']} bus={s['bus']} addr={s['addr']} cs={int(s['cs'])} "
        f"clk={int(s['clk_khz']) * 1000} osr_p={int(s['osr_p'])} osr_t={int(s['osr_t'])} "
        f"osr_h={int(s.get('osr_h', 1))} iir={int(s['iir'])} rate={float(s['rate']):g}"
    )


def settings_to_command2(s: dict[str, Any]) -> str:
    """'set2 ...' for the second sensor: its own connection, the shared acquisition settings."""
    s = {**DEFAULT_SETTINGS, **s}
    if s["s2_mode"] == "off":
        return "set2 sensor=off"
    return settings_to_command(
        {**s, "sensor": s["s2_mode"], "bus": s["s2_bus"], "addr": s["s2_addr"], "cs": s["s2_cs"]}
    ).replace("set ", "set2 ", 1)


def _ignore(*_args: Any) -> None:
    pass


class Link:
    """One connection. run() works until stop() is called or the connection fails."""

    def __init__(self, init_commands: list[str]) -> None:
        self.on_batch: Callable[[tuple[int, np.ndarray]], None] = _ignore
        """(sensor 1|2, int64 array (m, 5): seq, t_us, p_raw, T_raw, H_raw (-1: none))"""
        self.on_message: Callable[[str], None] = _ignore  # '#...' lines
        self.on_failed: Callable[[str], None] = _ignore
        self.on_linked: Callable[[bool, str], None] = _ignore  # WiFi: connected again / connection lost, address
        self.on_signal: Callable[[int], None] = _ignore  # WiFi: dBm, about once a second
        self.on_clock: Callable[[ClockReading], None] = _ignore  # the board's clock compared with this computer's
        self._stop = False
        self._cmds: "queue.Queue[str]" = queue.Queue()
        for c in init_commands:
            self._cmds.put(c)

    def run(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        self._stop = True

    def send(self, cmd: str) -> None:
        self._cmds.put(cmd)


class _LineLink(Link):
    """Turns the board's text lines into batches and messages (USB and WiFi)."""

    EMIT_S = 0.02

    def __init__(self, init_commands: list[str]) -> None:
        super().__init__(init_commands)
        self._buf = b""
        self._rows: dict[int, list[tuple[int, int, int, int, int]]] = {1: [], 2: []}
        self._last_emit = time.monotonic()
        self._skip: dict[int, int] = {}  # sensor -> last number received; repeated lines up to it are dropped
        self._newest: dict[int, int] = {}
        self._clock = ClockSync()
        self._heard_at = 0.0  # time.perf_counter() when the last bytes came

    def _flush(self) -> None:
        for ch in (1, 2):
            if self._rows[ch]:
                self._newest[ch] = self._rows[ch][-1][0]
                self.on_batch((ch, np.asarray(self._rows[ch], dtype=np.int64)))
                self._rows[ch] = []

    def _control(self, line: str) -> None:
        if line.startswith("#SYNC"):
            self._clock.answer(line, self._heard_at)
            return
        if line.startswith("#INFO "):
            self._clock.available = "fw" in parse_kv(line)  # older firmware does not know the question
        self.on_message(line)

    def _feed(self, chunk: bytes) -> None:
        *lines, self._buf = (self._buf + chunk).split(b"\n")
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            if ln.startswith(b"#"):
                self._flush()  # keep order: data before the message stays before it
                self._control(ln.decode(errors="replace"))
                continue
            ch = 1
            if ln.startswith(b"2:"):  # second sensor
                ch, ln = 2, ln[2:]
            parts = ln.split(b",")
            if len(parts) not in (4, 5):  # H_raw only from a BME280 with humidity on
                continue
            try:
                h = int(parts[4]) if len(parts) == 5 else -1
                row = (int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3]), h)
            except ValueError:
                continue
            if ch in self._skip:
                if row[0] <= self._skip[ch]:
                    continue
                del self._skip[ch]
            self._rows[ch].append(row)

    def _ask_clock(self, send: Callable[[bytes], Any]) -> None:
        question, reading = self._clock.tick()
        if question is not None:
            send(question)
        if reading is not None:
            self.on_clock(reading)

    def _emit_due(self) -> None:
        now = time.monotonic()
        if (self._rows[1] or self._rows[2]) and now - self._last_emit > self.EMIT_S:
            self._flush()
            self._last_emit = now


class SerialLink(_LineLink):
    def __init__(self, port: str, init_commands: list[str]) -> None:
        super().__init__(init_commands)
        self.port = port

    def run(self) -> None:
        try:
            ser = serial.Serial(timeout=0.01)
            ser.port = self.port
            if boards.vid(self.port) == ESPRESSIF_VID:
                ser.rts = False  # RTS without DTR resets this board, which happens when Windows closes the port
            ser.open()
        except Exception as exc:
            self.on_failed(f"Cannot open {self.port}: {exc}")
            return
        try:
            ser.write(b"x\n")
            time.sleep(0.1)
            ser.reset_input_buffer()
            while not self._stop:
                while not self._cmds.empty():
                    ser.write(self._cmds.get().encode() + b"\n")
                self._ask_clock(ser.write)
                chunk = ser.read(max(1, ser.in_waiting))
                if chunk:
                    self._heard_at = time.perf_counter()
                    self._feed(chunk)
                self._emit_due()
            self._flush()
        except Exception as exc:
            self.on_failed(f"Serial error: {exc}")
        finally:
            try:
                ser.write(b"x\n")
                ser.close()
            except Exception:
                pass


class WifiLink(_LineLink):
    """A board on the network (firmware/src/net.h).

    The first connection has to work within FIRST_S. After that a lost connection is set up again
    until the viewer disconnects. The board keeps the samples of about the last 7 s, so short
    interruptions leave no hole: "resume" continues where the data stopped.
    """

    FIRST_S = 20.0  # a board that was just switched on or used over USB has to join the network first
    SILENT_S = 4.0  # the board sends at least one line per second
    RESUME_S = 1800.0  # longer interruptions start a new run (the board's clock wraps after 71 min)

    def __init__(self, address: str, config: list[str], init_commands: list[str], board_id: str = "") -> None:
        super().__init__([])
        self.address = address
        self.config = config  # sent when the board starts a new run by itself (it was switched off)
        self.first_commands = init_commands
        self.board_id = board_id  # expected; from the first connection on it must stay the same
        self._ended: Optional[str] = None  # the board said goodbye
        self._resumed: Optional[bool] = None

    def _control(self, line: str) -> None:
        if line.startswith("#LINK"):
            try:
                self.on_signal(int(parse_kv(line)["rssi"]))
            except (KeyError, ValueError):
                pass
        elif line.startswith("#BYE"):
            self._ended = line[4:].strip()
        elif line.startswith("#RESUME"):
            self._resumed = line.split()[-1] == "1"
        else:
            super()._control(line)

    def _open(self) -> socket.socket:
        """Connect and read the greeting. Raises OSError if there is no such board."""
        sock = socket.create_connection(network.split_address(self.address),
                                        timeout=0.7 if self._connected_before else 2)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(2)
            line = b""
            while not line.endswith(b"\n"):
                c = sock.recv(1)  # byte by byte: samples may follow directly
                if not c or len(line) > 200:
                    raise OSError("no Isobar Logger answers there")
                line += c
            text = line.decode(errors="replace").strip()
            if not text.startswith("#HELLO isobar"):
                raise OSError("no Isobar Logger answers there")
            board_id = parse_kv(text).get("id", "")
            if self._connected_before and board_id != self.board_id:
                raise OSError("another board has this address now")
            self.board_id = board_id
            self.on_message(text)
            sock.settimeout(0.01)
            return sock
        except BaseException:
            sock.close()
            raise

    def _find(self) -> None:
        """The board may have got another address."""
        for b in network.discover() if self.board_id else ():
            if b["id"] == self.board_id and network.address_text(b) != self.address:
                self.address = network.address_text(b)
                return

    def _pause(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self._stop and time.monotonic() < end:
            time.sleep(0.05)

    def run(self) -> None:
        self._connected_before = False
        begin = time.monotonic()
        lost_at = 0.0
        tries = 0
        while not self._stop:
            try:
                sock = self._open()
            except OSError as exc:
                if not self._connected_before and time.monotonic() - begin > self.FIRST_S:
                    self.on_failed(f"No connection to {self.address}: {exc}")
                    return
                tries += 1
                if tries % 5 == 1:  # takes a moment; every second counts while the board's buffer fills
                    self._find()
                self._pause(0.1)
                continue
            try:
                if not self._connected_before:
                    self._connected_before = True
                    for c in self.first_commands:
                        sock.sendall(c.encode() + b"\n")
                else:
                    self._resume(sock, time.monotonic() - lost_at)
                self._stream(sock)
            except OSError as exc:
                log.info("WiFi: %s", exc)
            finally:
                self._flush()
                self._close(sock)
            if self._ended is not None:
                self.on_failed(f"Disconnected: {self._ended}")
                return
            if not self._stop:
                lost_at = time.monotonic()
                self.on_linked(False, self.address)

    def _resume(self, sock: socket.socket, outage: float) -> None:
        self._buf = b""
        self._resumed = None
        if outage < self.RESUME_S:
            self._skip = dict(self._newest)
            sock.sendall(b"resume\n")
            end = time.monotonic() + 3
            while self._resumed is None and not self._stop:
                if time.monotonic() > end:
                    raise OSError("the board does not answer")
                try:
                    chunk = sock.recv(65536)
                except (TimeoutError, socket.timeout):
                    continue
                if not chunk:
                    raise OSError("closed by the board")
                self._feed(chunk)
        if not self._resumed:  # it was switched off, or the interruption was too long
            self._skip = {}
            self._newest = {}
            self._clock.restart()
            self.on_message("#RESTART")
            for c in [*self.config, "s"]:
                sock.sendall(c.encode() + b"\n")
        self.on_linked(True, self.address)

    def _stream(self, sock: socket.socket) -> None:
        heard = time.monotonic()
        while not self._stop and self._ended is None:
            while not self._cmds.empty():
                sock.sendall(self._cmds.get().encode() + b"\n")
            self._ask_clock(sock.sendall)
            try:
                chunk = sock.recv(65536)
                self._heard_at = time.perf_counter()
                if not chunk:
                    raise OSError("closed by the board")
                heard = time.monotonic()
                self._feed(chunk)
            except (TimeoutError, socket.timeout):
                if time.monotonic() - heard > self.SILENT_S:
                    raise OSError("no sign of life from the board") from None
            self._emit_due()

    def _close(self, sock: socket.socket) -> None:
        try:
            if self._stop and self._ended is None:
                sock.sendall(b"x\n")
                sock.shutdown(socket.SHUT_WR)
                sock.settimeout(0.3)
                end = time.monotonic() + 0.5
                while time.monotonic() < end and sock.recv(65536):  # until the board has closed, too
                    pass
        except OSError:
            pass
        sock.close()
