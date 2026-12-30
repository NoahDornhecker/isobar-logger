"""
Isobar Logger: standalone live viewer for the BMP280/BME280/BMP581 streamer
(Teensy 4.1, Raspberry Pi Pico / Pico 2 or XIAO ESP32-C6, over USB or, with the XIAO, WiFi).

Every raw sample is stored and plotted (no averaging, no decimation of the
data). The plots are the DataLogger's own SinglePlotWidget and MultiPlotWidget
from pyleco-extras, vendored in ./datalogger_plots. pyleco is not needed.
Long ranges are drawn as a min/max envelope with about one chunk per screen
pixel, taken from a pyramid that grows with the data (see _Envelope), so every
extremum stays visible and a frame costs the same with millions of points.
Zooming in shows the raw samples again.

The settings panel (left, F2) picks sensor, bus, oversampling, IIR filter and
sample rate. It shows datasheet predictions (conversion time, max rate, noise,
noise density, IIR bandwidth) next to the measured rate and noise.

Channels:
    t    time of day: seconds since midnight UTC (s), the time base of the pyleco
         DataLogger. Anchored to the PC clock when streaming starts, then counted with
         the board's micros() stamps; keeps counting past 86400 when the record runs
         over midnight
    p    pressure (Pa)
    T    temperature (degC)
    RH   relative humidity (%), BME280 only (NaN for the other sensors)
    dt   spacing to the previous sample (ms)
    seq  sample counter from the firmware
    t2, p2, T2, RH2, dt2, seq2
         the same for the optional second sensor (own samples, same time axis)
    dp12 p - p2, with p2 interpolated to the times of sensor 1 (Pa)
    pavg (p + p2) / 2 on the same times, with the zeroed offset taken out of p2, i.e.
         p - dp12 / 2 (Pa): about sqrt(2) less noise than one sensor
    p_lp, p_hp (p_lp2, p_hp2)
         display filters: moving average of p over the low-pass time, and p minus the
         moving average over the high-pass time (Pa). Both causal (no look-ahead), so
         they follow live data; the raw data and all files stay untouched

Usage:
    python isobar_logger.py               # pick the port in the toolbar
    python isobar_logger.py --port COM5   # connect immediately
    python isobar_logger.py --port 192.168.1.20   # a board on WiFi
    python isobar_logger.py --simulate    # no hardware: emulated sensors, honours the settings
"""

from __future__ import annotations

import argparse
import datetime as _dt
import logging
import math
import os
import queue
import socket
import sys
import threading
import time
from typing import Any, Iterable, Optional

import numpy as np
import pyqtgraph as pg
from pyqtgraph.dockarea import DockArea
from qtpy import QtCore, QtGui, QtWidgets
from qtpy.QtCore import Signal, Slot

import serial
import serial.tools.list_ports

from datalogger_plots.multi_plot_widget import MultiPlotWidget
from datalogger_plots.plot_widget import PlotGroupWidget
from datalogger_plots.single_plot_widget import SinglePlotWidget
import boards
import theme
import wifi
from leco import LecoPublisher, LecoSettings
from recording import AutoSaver, RecordingSettings, read_records
from events import EventDetector, EventLog, Markers, clock_text, mean_spacing, read_events, write_events
from analysis import AnalysisPanel
from dropouts import Dropouts, summary
from alarms import AlarmMonitor, AlarmSettings, PULSE_SHOW_S, STOPPED_S
from wifi import WifiSettings
from sensor_specs import SPECS, predict, snap_down

log = logging.getLogger("isobar_logger")
log.addHandler(logging.StreamHandler())
log.setLevel(logging.INFO)

SIM_PORT = "SIMULATOR"
RAW_KEYS = ("t", "p", "T", "RH", "dt", "seq")  # what the board delivers (and the files hold)
FILTER_KEYS = ("p_lp", "p_hp")  # display filters, computed in the viewer
STORE_KEYS = RAW_KEYS + FILTER_KEYS  # columns of one sensor's store
KEYS1 = STORE_KEYS + ("dp12", "pavg")  # sensor 1 store, plus difference to and average with sensor 2
CH2_KEYS = {f"{k}2": k for k in STORE_KEYS}  # public name -> column of the sensor 2 store
KEYS = STORE_KEYS + tuple(CH2_KEYS) + ("dp12", "pavg")  # what the plots can show
UNITS = {"t": "s", "p": "Pa", "T": "°C", "RH": "%", "dt": "ms", "dp12": "Pa", "pavg": "Pa", "p_lp": "Pa", "p_hp": "Pa"}
UNITS.update({f"{k}2": u for k, u in UNITS.items() if k in STORE_KEYS})
# Plot titles follow the selected channels (see plot_title).
TITLES = {"t": "Time", "p": "Pressure", "T": "Temperature", "RH": "Humidity",
          "dt": "Sample spacing", "seq": "Sample number", "dp12": "Pressure difference (1 − 2)",
          "pavg": "Pressure, average of 1 and 2",
          "p_lp": "Pressure, low-passed", "p_hp": "Pressure, high-passed",
          "index": "Index"}
TITLES.update({f"{k}2": f"{TITLES[k]} (sensor 2)" for k in STORE_KEYS})
DEFAULT_FILTERS = {"lp_s": 0.1, "hp_s": 10.0}  # display filter times (s)
DIFF_MAX_GAP_S = 0.1  # no p - p2 where sensor 2 has a gap longer than this
# Boards the firmware runs on (#INFO board=...): display name, highest chip-select pin.
BOARDS = {"teensy41": ("Teensy 4.1", 54), "pico": ("Raspberry Pi Pico", 28),
          "pico2": ("Raspberry Pi Pico 2", 28), "xiao_c6": ("XIAO ESP32-C6", 21), "sim": ("Simulator", 54)}
CS_HINTS = {"xiao_c6": "Free pins: 0, 1, 2, 21 (D0–D3) and 16, 17 (D6, D7)."}
ESPRESSIF_VID = 0x303A
USB_VIDS = (0x16C0, 0x2E8A, ESPRESSIF_VID)  # PJRC (Teensy), Raspberry Pi (Pico), Espressif (XIAO)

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


def plot_title(plot: Any) -> str:
    """Dock title for a plot, from the channels it shows."""
    def name(key: str) -> str:
        return TITLES.get(key, key)
    if isinstance(plot, MultiPlotWidget):
        lines = list(plot.lines)  # the channels drawn
        return ", ".join(name(k) for k in lines) if lines else "Multi-axis plot"
    x_key, y_key = plot.keys
    if not y_key:
        return "Plot"
    if x_key in ("t", "t2", "index", ""):
        return name(y_key)
    return f"{name(y_key)} vs {name(x_key)}"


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


def parse_kv(line: str) -> dict[str, str]:
    return dict(kv.split("=", 1) for kv in line.split()[1:] if "=" in kv)


def osr_text(info: dict[str, str]) -> str:
    """'×p / ×T', plus ' / ×H' when a BME280 measures humidity."""
    text = f"×{info.get('osr_p')} / ×{info.get('osr_t')}"
    if int(info.get("osr_h", 0) or 0) > 0:
        text += f" / ×{info['osr_h']} (p / T / RH)"
    return text


# --------------------------------------------------------------------------- data


def _minmax_chunks(data: np.ndarray, a: int, b: int, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """First index, min and max of consecutive chunks of k samples of data[a:b] (last one partial)."""
    c = (b - a) // k
    block = data[a : a + c * k].reshape(c, k)
    starts, lo, hi = a + k * np.arange(c), np.fmin.reduce(block, axis=1), np.fmax.reduce(block, axis=1)
    if a + c * k < b:
        seg = data[a + c * k : b]
        starts = np.append(starts, a + c * k)
        lo, hi = np.append(lo, np.fmin.reduce(seg)), np.append(hi, np.fmax.reduce(seg))
    return starts, lo, hi


def _interleave(starts, lo, hi) -> tuple[np.ndarray, np.ndarray]:
    """Two points per chunk at its first index: the minimum, then the maximum."""
    idx = np.repeat(np.asarray(starts, dtype=np.int64), 2)
    val = np.empty(len(idx))
    val[0::2], val[1::2] = lo, hi
    return idx, val


class _Envelope:
    """Min/max pyramid of one column, so long records plot without scanning every sample.

    Level L holds the min and max of consecutive chunks of BASE * 4**L samples. It is
    extended incrementally as data arrives; a query over any index range then needs only
    a few thousand chunk values plus the partial chunks at both ends (read raw), and still
    contains every extremum (the same picture as pyqtgraph's "peak" downsampling). Finer
    chunks are cheap to compute from the raw data on the fly, so they are not kept
    (memory: about 1 % of the column).
    """

    BASE = 256
    LEVELS = 8  # chunks of up to 256 * 4**7 = 4.2 M samples

    def __init__(self) -> None:
        self.mins = [np.empty(0) for _ in range(self.LEVELS)]
        self.maxs = [np.empty(0) for _ in range(self.LEVELS)]
        self.count = [0] * self.LEVELS  # complete chunks per level

    def chunk(self, level: int) -> int:
        return self.BASE * 4**level

    @staticmethod
    def _store(arr: np.ndarray, at: int, values: np.ndarray) -> np.ndarray:
        need = at + len(values)
        if need > len(arr):
            grown = np.empty(max(need, 2 * len(arr), 64))
            grown[:at] = arr[:at]
            arr = grown
        arr[at:need] = values
        return arr

    def update(self, data: np.ndarray) -> None:
        """Bring the pyramid up to date with `data` (the column's first n values)."""
        src_min = src_max = data
        size = self.BASE
        for lv in range(self.LEVELS):
            done, total = self.count[lv], len(src_min) // size
            if total > done:
                lo, hi = src_min[done * size : total * size], src_max[done * size : total * size]
                new_min = np.fmin.reduce(lo.reshape(-1, size), axis=1)
                new_max = np.fmax.reduce(hi.reshape(-1, size), axis=1)
                self.mins[lv] = self._store(self.mins[lv], done, new_min)
                self.maxs[lv] = self._store(self.maxs[lv], done, new_max)
                self.count[lv] = total
            src_min, src_max = self.mins[lv][: self.count[lv]], self.maxs[lv][: self.count[lv]]
            size = 4

    def truncate(self, index: int) -> None:
        """Forget the chunks from sample `index` on (their values changed)."""
        for lv in range(self.LEVELS):
            self.count[lv] = min(self.count[lv], index // self.chunk(lv))

    def query(self, data: np.ndarray, a: int, b: int, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Chunks (first index, min, max) of data[a:b], using the largest stored chunk size <= k (>= BASE)."""
        lv = 0
        while lv < self.LEVELS - 1 and self.chunk(lv + 1) <= k:
            lv += 1
        k = self.chunk(lv)
        ca, cb = -(-a // k), b // k
        if cb <= ca:  # no complete chunk inside
            return _minmax_chunks(data, a, b, b - a)
        parts = []
        if a < ca * k:  # partial chunk at the start
            parts.append(_minmax_chunks(data, a, ca * k, ca * k - a))
        parts.append((np.arange(ca, cb) * k, self.mins[lv][ca:cb], self.maxs[lv][ca:cb]))
        if cb * k < b:  # partial chunk at the end
            parts.append(_minmax_chunks(data, cb * k, b, b - cb * k))
        return tuple(np.concatenate(x) for x in zip(*parts))  # type: ignore[return-value]


class DataStore:
    """Append-only column store backed by growing numpy arrays."""

    # Ranges up to this many samples (or 4 per pixel) are returned raw; longer ones as a
    # min/max envelope of 1 to 4 chunks per pixel.
    RAW_LIMIT = 8000
    # Columns that need no more than float32 (saves memory on long records). t, p and seq
    # stay float64: t needs microseconds at 1e5 s, p and seq must stay exact.
    FLOAT32 = {"T", "RH", "dt", "dp12", "p_hp"}

    def __init__(self, keys: Iterable[str] = KEYS1, capacity: int = 1 << 16) -> None:
        self.keys = tuple(keys)
        self.clear(capacity)

    def _dtype(self, key: str):
        return np.float32 if key in self.FLOAT32 else np.float64

    def clear(self, capacity: int = 1 << 16) -> None:
        self._cap = capacity
        self._buf = {k: np.empty(capacity, dtype=self._dtype(k)) for k in self.keys}
        self.n = 0
        self._env: dict[str, _Envelope] = {}
        # Index where the current time base starts. "t" restarts at 0 when the
        # port is reconnected without clearing, so it is only sorted from here on.
        self._run_start = 0

    def extend(self, cols: dict[str, np.ndarray]) -> None:
        m = len(cols["t"])
        if m and self.n and cols["t"][0] < self._buf["t"][self.n - 1]:
            self._run_start = self.n
        need = self.n + m
        if need > self._cap:
            new_cap = max(need, 2 * self._cap)
            for k in self.keys:
                nb = np.empty(new_cap, dtype=self._dtype(k))
                nb[: self.n] = self._buf[k][: self.n]
                self._buf[k] = nb
            self._cap = new_cap
        for k in self.keys:
            self._buf[k][self.n : need] = cols[k] if k in cols else np.nan
        self.n = need

    def get(self, key: str, start: Optional[int] = None, stop: Optional[int] = None) -> np.ndarray:
        return self._buf[key][: self.n][start:stop]

    def drop_front(self, k: int) -> None:
        """Forget the first k samples (memory limit; they are on disk by then)."""
        k = min(max(k, 0), self.n)
        if k == 0:
            return
        m = self.n - k
        for key in self.keys:
            self._buf[key][:m] = self._buf[key][k : self.n].copy()
        self.n = m
        self._run_start = max(self._run_start - k, 0)
        self._env = {}  # rebuilt on the next long query

    def put(self, key: str, start: int, values: np.ndarray) -> None:
        self._buf[key][start : start + len(values)] = values
        if key in self._env:
            self._env[key].truncate(start)

    def index_at(self, t: float) -> int:
        """Index of the first sample at or after time `t` (within the current time base)."""
        tt = self._buf["t"][self._run_start : self.n]
        return self._run_start + int(np.searchsorted(tt, t, side="left"))

    def start_of_last(self, seconds: float) -> Optional[int]:
        """Index of the first sample within the last `seconds` (None: everything)."""
        if seconds <= 0 or self.n == 0:
            return None
        t = self._buf["t"][self._run_start : self.n]
        return self._run_start + int(np.searchsorted(t, t[-1] - seconds, side="left"))

    def envelope(self, key: str, a: int, b: int, width: int) -> tuple[np.ndarray, np.ndarray]:
        """Indices and values to plot `key` over [a, b) on `width` pixels: raw if short,
        else a min/max envelope (two points per chunk, 1 to 4 chunks per pixel)."""
        data = self._buf[key][: self.n]
        m = b - a
        if m <= max(self.RAW_LIMIT, 4 * width):
            return np.arange(a, b), data[a:b]
        k = m // width
        if k < _Envelope.BASE:  # fine chunks: cheap enough from the raw data
            return _interleave(*_minmax_chunks(data, a, b, k))
        env = self._env.get(key)
        if env is None:
            env = self._env[key] = _Envelope()
        env.update(data)
        return _interleave(*env.query(data, a, b, k))

    def limits(self, key: str) -> tuple[float, float]:
        """Min and max of the whole column (NaN if empty)."""
        if self.n == 0:
            return math.nan, math.nan
        _, v = self.envelope(key, 0, self.n, 64)
        if not np.isfinite(v).any():
            return math.nan, math.nan
        return float(np.nanmin(v)), float(np.nanmax(v))


def window_means(t: np.ndarray, x: np.ndarray, cs: np.ndarray, ref: float, window: float, first: int) -> np.ndarray:
    """Causal moving average of x over (t_i - window, t_i] for i >= first.

    cs is the running sum of x - ref (cs[i] = sum of x[:i+1] - ref), so every window costs
    one search and one subtraction however long it is. Exact for uneven spacing and gaps:
    windows are found by time."""
    if window <= 0:
        return np.asarray(x[first:], dtype=np.float64)
    k = np.arange(first, len(x))
    s = np.searchsorted(t, t[first:] - window, side="right")
    return (cs[k] - cs[s] + (x[s] - ref)) / (k - s + 1) + ref


def moving_mean(t: np.ndarray, x: np.ndarray, window: float, first: int = 0) -> np.ndarray:
    """window_means for a plain array (computes the running sum itself)."""
    ref = float(x[0])
    return window_means(t, x, np.cumsum(np.asarray(x, dtype=np.float64) - ref), ref, window, first)


def utc_midnight(epoch: float) -> float:
    """Epoch time of the midnight (UTC) that starts the UTC day of `epoch`."""
    return float(epoch - epoch % 86400)


class TimeBase:
    """One unwrapped time axis for both sensors: seconds since midnight UTC.

    That is the time base of the pyleco DataLogger ("time": seconds since midnight UTC of
    the day it started collecting), so both records line up directly.

    Both stream micros() stamps of the same board clock (32 bit, wraps every 71.6 min).
    Each sensor is unwrapped separately, relative to the first stamp of the run, so the
    two time axes line up. A run is anchored to the PC clock when its first batch arrives
    (the newest sample of that batch is taken as "now"); from then on the board's clock
    counts, so the spacing stays exact. `midnight` is the midnight of the day the record
    started: after midnight t keeps counting past 86400 instead of jumping back. A new run
    (streaming restarted) never starts before the last one ended.
    """

    def __init__(self, t_end: Optional[float] = None, midnight: Optional[float] = None) -> None:
        self.t_end = t_end  # None: nothing recorded yet
        self.midnight = midnight  # epoch s; set by the first sample of the record
        self.new_run()

    def new_run(self) -> None:
        self.origin_raw: Optional[int] = None
        self.origin_t = 0.0
        self.last_raw: dict[int, int] = {}
        self.last_u: dict[int, int] = {}

    def unwrap(self, ch: int, raw: np.ndarray) -> tuple[np.ndarray, np.ndarray, bool]:
        """Times (s), spacings (us) and whether this is the sensor's first batch of the run."""
        if self.origin_raw is None:
            self.origin_raw = int(raw[0])
            now = time.time()
            if self.midnight is None:
                self.midnight = utc_midnight(now)
            span = ((int(raw[-1]) - int(raw[0])) % (1 << 32)) / 1e6
            self.origin_t = now - self.midnight - span
            if self.t_end is not None:
                self.origin_t = max(self.origin_t, self.t_end)
        first = ch not in self.last_raw
        if first:
            prev_raw = int(raw[0])
            # signed: the other sensor's first stamp may be slightly earlier than the origin
            prev_u = ((int(raw[0]) - self.origin_raw + (1 << 31)) % (1 << 32)) - (1 << 31)
        else:
            prev_raw, prev_u = self.last_raw[ch], self.last_u[ch]
        d = np.diff(raw, prepend=prev_raw) % (1 << 32)
        u = prev_u + np.cumsum(d)
        self.last_raw[ch] = int(raw[-1])
        self.last_u[ch] = int(u[-1])
        t = self.origin_t + u / 1e6
        self.t_end = float(t[-1]) if self.t_end is None else max(self.t_end, float(t[-1]))
        return t, d, first


# ------------------------------------------------------------------------ sources


class _Reader(QtCore.QThread):
    batch = Signal(object)  # (sensor 1|2, int64 array (m, 5): seq, t_us, p_raw, T_raw, H_raw (-1: none))
    message = Signal(str)  # '#...' lines
    failed = Signal(str)

    def __init__(self, init_commands: list[str], parent=None) -> None:
        super().__init__(parent)
        self._stop = False
        self._cmds: "queue.Queue[str]" = queue.Queue()
        for c in init_commands:
            self._cmds.put(c)

    def stop(self) -> None:
        self._stop = True

    def send(self, cmd: str) -> None:
        self._cmds.put(cmd)


class _LineReader(_Reader):
    """Turns the board's text lines into batches and messages (USB and WiFi)."""

    EMIT_S = 0.02

    def __init__(self, init_commands: list[str], parent=None) -> None:
        super().__init__(init_commands, parent)
        self._buf = b""
        self._rows: dict[int, list[tuple[int, int, int, int, int]]] = {1: [], 2: []}
        self._last_emit = time.monotonic()
        self._skip: dict[int, int] = {}  # sensor -> last number received; repeated lines up to it are dropped
        self._newest: dict[int, int] = {}

    def _flush(self) -> None:
        for ch in (1, 2):
            if self._rows[ch]:
                self._newest[ch] = self._rows[ch][-1][0]
                self.batch.emit((ch, np.asarray(self._rows[ch], dtype=np.int64)))
                self._rows[ch] = []

    def _control(self, line: str) -> None:
        self.message.emit(line)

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

    def _emit_due(self) -> None:
        now = time.monotonic()
        if (self._rows[1] or self._rows[2]) and now - self._last_emit > self.EMIT_S:
            self._flush()
            self._last_emit = now


class SerialReader(_LineReader):
    def __init__(self, port: str, init_commands: list[str], parent=None) -> None:
        super().__init__(init_commands, parent)
        self.port = port

    def run(self) -> None:
        try:
            ser = serial.Serial(timeout=0.01)
            ser.port = self.port
            if boards.vid(self.port) == ESPRESSIF_VID:
                ser.rts = False  # RTS without DTR resets this board, which happens when Windows closes the port
            ser.open()
        except Exception as exc:
            self.failed.emit(f"Cannot open {self.port}: {exc}")
            return
        try:
            ser.write(b"x\n")
            time.sleep(0.1)
            ser.reset_input_buffer()
            while not self._stop:
                while not self._cmds.empty():
                    ser.write(self._cmds.get().encode() + b"\n")
                chunk = ser.read(max(1, ser.in_waiting))
                if chunk:
                    self._feed(chunk)
                self._emit_due()
            self._flush()
        except Exception as exc:
            self.failed.emit(f"Serial error: {exc}")
        finally:
            try:
                ser.write(b"x\n")
                ser.close()
            except Exception:
                pass


class WifiReader(_LineReader):
    """A board on the network (firmware/src/net.h).

    The first connection has to work within FIRST_S. After that a lost connection is set up again
    until the viewer disconnects. The board keeps the samples of about the last 7 s, so short
    interruptions leave no hole: "resume" continues where the data stopped.
    """

    linked = Signal(bool, str)  # connected again / connection lost, address
    signal_strength = Signal(int)  # dBm, about once a second

    FIRST_S = 20.0  # a board that was just switched on or used over USB has to join the network first
    SILENT_S = 4.0  # the board sends at least one line per second
    RESUME_S = 1800.0  # longer interruptions start a new run (the board's clock wraps after 71 min)

    def __init__(self, address: str, config: list[str], init_commands: list[str], board_id: str = "",
                 parent=None) -> None:
        super().__init__([], parent)
        self.address = address
        self.config = config  # sent when the board starts a new run by itself (it was switched off)
        self.first_commands = init_commands
        self.board_id = board_id  # expected; from the first connection on it must stay the same
        self._ended: Optional[str] = None  # the board said goodbye
        self._resumed: Optional[bool] = None

    def _control(self, line: str) -> None:
        if line.startswith("#LINK"):
            try:
                self.signal_strength.emit(int(parse_kv(line)["rssi"]))
            except (KeyError, ValueError):
                pass
        elif line.startswith("#BYE"):
            self._ended = line[4:].strip()
        elif line.startswith("#RESUME"):
            self._resumed = line.split()[-1] == "1"
        else:
            self.message.emit(line)

    def _open(self) -> socket.socket:
        """Connect and read the greeting. Raises OSError if there is no such board."""
        sock = socket.create_connection(wifi.split_address(self.address),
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
            self.message.emit(text)
            sock.settimeout(0.01)
            return sock
        except BaseException:
            sock.close()
            raise

    def _find(self) -> None:
        """The board may have got another address."""
        for b in wifi.discover() if self.board_id else ():
            if b["id"] == self.board_id and wifi.address_text(b) != self.address:
                self.address = wifi.address_text(b)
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
                    self.failed.emit(f"No connection to {self.address}: {exc}")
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
                self.failed.emit(f"Disconnected: {self._ended}")
                return
            if not self._stop:
                lost_at = time.monotonic()
                self.linked.emit(False, self.address)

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
            self.message.emit("#RESTART")
            for c in [*self.config, "s"]:
                sock.sendall(c.encode() + b"\n")
        self.linked.emit(True, self.address)

    def _stream(self, sock: socket.socket) -> None:
        heard = time.monotonic()
        while not self._stop and self._ended is None:
            while not self._cmds.empty():
                sock.sendall(self._cmds.get().encode() + b"\n")
            try:
                chunk = sock.recv(65536)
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


class _SimSensor:
    """One emulated sensor. Present on the simulated bus: BMP581 at 0x47 and 0x46,
    BMP280 at 0x76, BME280 at 0x77."""

    PRESENT = {"bmp581": ("0x47", "0x46"), "bmp280": ("0x76",), "bme280": ("0x77",)}

    def __init__(self, ch: int) -> None:
        self.ch = ch
        self.cfg = dict(DEFAULT_SETTINGS)
        if ch == 2:
            self.cfg["sensor"] = "off"
        self.on = False
        self.addr: Optional[str] = None
        self.seq = 0
        self.t_last: Optional[float] = None
        # sensor 2 stands a bit farther from the doors: weaker, slightly later, own clock
        self.gain, self.delay, self.clock = (1.0, 0.0, 1.0) if ch == 1 else (0.6, 0.012, 0.9995)

    def apply(self, other_addr: Optional[str]) -> str:
        c = self.cfg
        tag = "" if self.ch == 1 else "2"
        self.on = False
        self.addr = None
        off = f"#INFO{tag} sensor=%s chip_id=0x00 bus=none mode=- osr_p=1 osr_t=1 osr_h=0 iir=0 rate=0 " \
              f"conv_ms=0.00 p_lsb=1 T_lsb=1 H_lsb=0 ok=0 board=sim"
        if c["sensor"] == "off":
            return off % "off"
        sensor = "bmp581" if c["sensor"] == "auto" else c["sensor"]
        free = [a for a in self.PRESENT[sensor] if a != other_addr]
        addr = (free[0] if free else None) if c["addr"] == "auto" else c["addr"]
        if addr is None or addr not in free:
            return off % "none"
        sp = SPECS[sensor]
        c["osr_p"] = snap_down(int(c["osr_p"]), sp.osr)
        c["osr_t"] = snap_down(int(c["osr_t"]), sp.osr)
        c["iir"] = snap_down(int(c["iir"]), sp.iir)
        c["osr_h"] = snap_down(int(c["osr_h"]), sp.osr_h) if sp.osr_h else 0
        bmx = sensor in ("bmp280", "bme280")
        self.humidity = c["osr_h"] > 0
        conv = sp.conv_ms(c["osr_p"], c["osr_t"], c["osr_h"])
        if bmx:
            conv += 0.15  # I2C overhead between back-to-back forced conversions
        fmax = 1e3 / conv
        self.fs = (fmax if float(c["rate"]) <= 0 else min(float(c["rate"]), fmax * 0.93)) * self.clock
        self.sigma0 = sp.noise_pa(c["osr_p"], 0)
        k = int(c["iir"])
        self.a = 0.0 if k == 0 else ((k - 1) / k if bmx else k / (k + 1))
        self.p_lsb = 1 / 256 if bmx else 1 / 64
        self.T_lsb = 0.01 if bmx else 1 / 65536
        self.H_lsb = 1 / 1024 if sensor == "bme280" else 0.0
        self.y = None
        self.on = True
        self.addr = addr
        mode = "forced-timed" if float(c["rate"]) > 0 else ("forced-b2b" if bmx else "continuous")
        chip_id = {"bmp581": "0x50", "bmp280": "0x58", "bme280": "0x60"}[sensor]
        return (
            f"#INFO{tag} sensor={sp.name} chip_id={chip_id} "
            f"bus=sim addr={addr} mode={mode} osr_p={c['osr_p']} osr_t={c['osr_t']} osr_h={c['osr_h']} "
            f"iir={c['iir']} rate={float(c['rate']):g} "
            f"conv_ms={sp.conv_ms(c['osr_p'], c['osr_t'], c['osr_h']):.2f} "
            f"p_lsb={self.p_lsb:.10g} T_lsb={self.T_lsb:.10g} H_lsb={self.H_lsb:.10g} ok=1 board=sim"
        )

    def generate(self, t_now: float, doors: list[tuple[float, float]], rng) -> Optional[np.ndarray]:
        if self.t_last is None:
            self.t_last = t_now
        m = int((t_now - self.t_last) * self.fs) if self.on else 0
        if m <= 0:
            if not self.on:
                self.t_last = t_now
            return None
        t = self.t_last + np.arange(1, m + 1) / self.fs
        self.t_last = t[-1]
        x = 101325.0 + 0.3 * t / 60 + self.sigma0 * rng.standard_normal(m)
        if self.ch == 2:
            x += 4.0  # sensors differ by a few Pa
        for ts, amp in doors[-3:]:
            tau = t - ts - self.delay
            on = tau > 0
            x[on] += self.gain * amp * (1 - np.exp(-tau[on] / 0.05)) * np.exp(-tau[on] / 0.6)
        if self.a > 0:  # sensor IIR
            y = np.empty_like(x)
            prev = x[0] if self.y is None else self.y
            for i in range(m):
                prev = self.a * prev + (1 - self.a) * x[i]
                y[i] = prev
            self.y = prev
            x = y
        T = 22.5 + 0.01 * np.sin(t / 30) + 0.002 * rng.standard_normal(m)
        if self.humidity:
            RH = 45.0 + 0.5 * np.sin(t / 45) + 0.02 * rng.standard_normal(m)
            H = np.round(RH / self.H_lsb).astype(np.int64)
        else:
            H = np.full(m, -1, dtype=np.int64)
        rows = np.column_stack(
            [
                np.arange(self.seq, self.seq + m),
                (t * 1e6).astype(np.int64) & 0xFFFFFFFF,
                np.round(x / self.p_lsb).astype(np.int64),
                np.round(T / self.T_lsb).astype(np.int64),
                H,
            ]
        )
        self.seq += m
        return rows


class SimReader(_Reader):
    """Emulates the firmware with up to two sensors (see _SimSensor for what is on the bus).

    Honours sensor/osr/iir/rate: rate from the datasheet conversion times, white
    noise from the datasheet tables (IIR off), the sensor's first-order IIR
    applied on top, plus slow drift and door events every 4-8 s that both sensors see.
    """

    def __init__(self, init_commands: list[str], parent=None) -> None:
        super().__init__(init_commands, parent)
        self.sensors = {1: _SimSensor(1), 2: _SimSensor(2)}
        self.streaming = False

    def _info(self, ch: int) -> None:
        other = self.sensors[3 - ch]
        self.message.emit(self.sensors[ch].apply(other.addr if other.on else None))

    def _command(self, cmd: str) -> None:
        cmd = cmd.strip()
        if cmd == "s":
            self.streaming = True
            for ch in (1, 2):
                self.sensors[ch].seq = 0
                self._info(ch)
        elif cmd == "x":
            self.streaming = False
        elif cmd == "i":
            self._info(1)
            self._info(2)
        elif cmd == "scan":
            self.message.emit("#FOUND sim bmp581@0x47 bmp581@0x46 bmp280@0x76 bme280@0x77")
        elif cmd.startswith("set"):
            ch = 2 if cmd.startswith("set2") else 1
            for k, v in parse_kv(cmd).items():
                self.sensors[ch].cfg[{"clk": "clk_khz"}.get(k, k)] = v
            self._info(ch)

    def run(self) -> None:
        rng = np.random.default_rng()
        self._info(1)
        self._info(2)
        t0 = time.perf_counter()
        next_door = 3.0
        doors: list[tuple[float, float]] = []
        while not self._stop:
            while not self._cmds.empty():
                self._command(self._cmds.get())
            time.sleep(0.02)
            t_now = time.perf_counter() - t0
            while t_now > next_door:
                doors.append((next_door, rng.choice([-1, 1]) * rng.uniform(2, 12)))
                next_door += rng.uniform(4, 8)
            for ch in (1, 2):
                rows = self.sensors[ch].generate(t_now, doors, rng)
                if rows is not None and self.streaming:
                    self.batch.emit((ch, rows))


# ------------------------------------------------------------------- small widgets


class Segmented(QtWidgets.QWidget):
    """Segmented control with a QComboBox-like API (currentText / setCurrentText)."""

    currentTextChanged = Signal(str)

    def __init__(self, values: list[str], labels: Optional[list[str]] = None, parent=None) -> None:
        super().__init__(parent)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._group = QtWidgets.QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QtWidgets.QToolButton] = {}
        labels = labels or values
        for i, (value, label) in enumerate(zip(values, labels)):
            b = QtWidgets.QToolButton()
            b.setText(label)
            b.setCheckable(True)
            b.setProperty("segment", "first" if i == 0 else ("last" if i == len(values) - 1 else "mid"))
            b.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
            b.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
            b.toggled.connect(lambda on, v=value: on and self.currentTextChanged.emit(v))
            self._group.addButton(b)
            lay.addWidget(b)
            self._buttons[value] = b
        self._buttons[values[0]].setChecked(True)

    def minimumSizeHint(self) -> QtCore.QSize:
        # QToolButton reports a minimum below what its text needs; never squeeze the labels.
        hint = super().minimumSizeHint()
        hint.setWidth(sum(b.sizeHint().width() for b in self._buttons.values()))
        return hint

    def currentText(self) -> str:
        for v, b in self._buttons.items():
            if b.isChecked():
                return v
        return ""

    def setCurrentText(self, value: str) -> None:
        if value in self._buttons:
            self._buttons[value].setChecked(True)


class FitWidthScrollArea(QtWidgets.QScrollArea):
    """Vertical scrolling only: as wide as its content needs, so nothing is ever clipped.

    Follows the content when sections appear or disappear (e.g. the second sensor's).
    """

    def setWidget(self, widget: QtWidgets.QWidget) -> None:
        super().setWidget(widget)
        widget.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.widget() and event.type() == QtCore.QEvent.Type.LayoutRequest:
            self.updateGeometry()
        return super().eventFilter(obj, event)

    def minimumSizeHint(self) -> QtCore.QSize:
        hint = super().minimumSizeHint()
        w = self.widget()
        if w is not None:
            bar = self.verticalScrollBar().sizeHint().width()
            hint.setWidth(w.minimumSizeHint().width() + bar + 2 * self.frameWidth())
        return hint


def section_title(text: str) -> QtWidgets.QLabel:
    lb = QtWidgets.QLabel(text)
    lb.setObjectName("sectionTitle")
    return lb


def rule() -> QtWidgets.QFrame:
    f = QtWidgets.QFrame()
    f.setObjectName("rule")
    return f


def fmt_pa(p: float) -> str:
    """101 325.42 with a thin space as thousands separator."""
    return f"{p:,.2f}".replace(",", " ")


class ReadoutBar(QtWidgets.QFrame):
    """Live readout above the plots: pressure large, the rest small.

    In a narrow window the small columns give way one by one (DROP_ORDER), so the readout
    never forces the window wider than the screen. Use want() to show or hide a column.
    """

    DROP_ORDER = ("sensor", "sigma", "rate", "RH", "d12", "p2", "T", "dp")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("readout")
        bezel = QtWidgets.QFrame()
        bezel.setObjectName("bezel")
        bezel.setFixedWidth(3)

        self.lbP = QtWidgets.QLabel("–")
        self.lbP.setObjectName("readoutBig")
        self.lbP.setMinimumWidth(240)
        self.lbP.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignBaseline)
        unit = QtWidgets.QLabel("Pa")
        unit.setObjectName("readoutUnit")

        big = QtWidgets.QHBoxLayout()
        big.setSpacing(6)
        big.addWidget(self.lbP, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        big.addWidget(unit, 0, QtCore.Qt.AlignmentFlag.AlignBottom)

        self.values: dict[str, QtWidgets.QLabel] = {}
        self.columns: dict[str, QtWidgets.QWidget] = {}
        small = QtWidgets.QHBoxLayout()
        small.setSpacing(36)
        for key, label, tip in (
            ("dp", "Δp vs 10 s median", "Last sample minus the median of the last 10 s. Doors show up here."),
            ("T", "Temperature", ""),
            ("RH", "Humidity", "Relative humidity (BME280)."),
            ("p2", "Sensor 2", "Latest pressure of the second sensor."),
            ("d12", "p − p2", "Sensor 1 minus sensor 2, median of the last second."),
            ("rate", "Sample rate", "From the mean of the last 500 sample spacings, without gaps."),
            ("sigma", "Noise σ (2 s)", "Std. dev. of p over the last 2 s, linear trend removed."),
        ):
            box = QtWidgets.QWidget()
            col = QtWidgets.QVBoxLayout(box)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(0)
            v = QtWidgets.QLabel("–")
            v.setObjectName("readoutValue")
            v.setToolTip(tip)
            lb = QtWidgets.QLabel(label)
            lb.setObjectName("readoutLabel")
            col.addWidget(v)
            col.addWidget(lb)
            small.addWidget(box)
            self.values[key] = v
            self.columns[key] = box
        # what the app wants shown; _fit() may hide more when the window is narrow
        self._wanted = {key: True for key in self.columns}
        self._wanted["RH"] = False  # shown while a BME280 delivers humidity
        self._wanted["p2"] = self._wanted["d12"] = False  # shown while a second sensor runs

        self.lbSensor = QtWidgets.QLabel("Not connected")
        self.lbSensor.setObjectName("readoutSensor")
        self.lbSensor.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.lbSensor.setWordWrap(True)
        self.lbSensor.setMinimumWidth(self.SENSOR_W)

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 10, 16, 10)
        lay.setSpacing(16)
        lay.addWidget(bezel)
        lay.addLayout(big)
        lay.addSpacing(24)
        lay.addLayout(small)
        lay.addStretch(1)
        lay.addWidget(self.lbSensor)
        self.columns["sensor"] = self.lbSensor
        self._wanted["sensor"] = True
        # The layout's minimum must not propagate to the window: only the big value is required.
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(self.lbP.minimumWidth() + 80)
        self._fit()

    # Widest text each column shows, so its width does not change with the values.
    SAMPLES = {"dp": "+000.00 Pa", "T": "00.00 °C", "RH": "000.0 %", "p2": "000 000.00 Pa",
               "d12": "+000.00 Pa", "rate": "0000.0 Sa/s", "sigma": "00.00 Pa"}
    SENSOR_W = 170  # the sensor description wraps; this is what it gets when shown

    def want(self, key: str, on: bool) -> None:
        if self._wanted.get(key) != on:
            self._wanted[key] = on
            self._fit()

    def wanted(self, key: str) -> bool:
        return self._wanted.get(key, False)

    def _col_width(self, key: str) -> int:
        v = self.values[key]
        v.ensurePolished()
        label = self.columns[key].layout().itemAt(1).widget()
        label.ensurePolished()
        return max(v.fontMetrics().horizontalAdvance(self.SAMPLES[key]),
                   label.fontMetrics().horizontalAdvance(label.text())) + 4

    def _fit(self) -> None:
        """Show the wanted columns that fit into the current width, dropping in DROP_ORDER."""
        lay = self.layout()
        m = lay.contentsMargins()
        sp = lay.spacing()
        self.lbP.ensurePolished()
        big = self.lbP.fontMetrics().horizontalAdvance("000 000.00") + 40  # value + unit
        base = m.left() + m.right() + 3 + big + 24 + 4 * sp
        show = dict(self._wanted)

        def needed() -> int:
            cols = [k for k in self.values if show[k]]
            w = base + sum(self._col_width(k) for k in cols) + 36 * max(len(cols) - 1, 0)
            return w + (sp + self.SENSOR_W if show["sensor"] else 0)

        for key in self.DROP_ORDER:
            if needed() <= self.width():
                break
            show[key] = False
        for key, w in self.columns.items():
            if not w.isHidden() != show[key]:
                w.setVisible(show[key])
        for key in self.values:  # fixed widths: no jumping when values change
            self.columns[key].setMinimumWidth(self._col_width(key))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():  # height changes come from our own fitting
            self._fit()

    def show_values(
        self,
        p: Optional[float],
        dp: Optional[float],
        T: Optional[float],
        rate: Optional[float],
        sigma: Optional[float],
        RH: Optional[float] = None,
        p2: Optional[float] = None,
        d12: Optional[float] = None,
    ) -> None:
        self.lbP.setText("–" if p is None else fmt_pa(p))
        self.values["dp"].setText("–" if dp is None else f"{dp:+.2f} Pa")
        self.values["T"].setText("–" if T is None else f"{T:.2f} °C")
        self.values["RH"].setText("–" if RH is None or not math.isfinite(RH) else f"{RH:.1f} %")
        self.values["p2"].setText("–" if p2 is None else f"{fmt_pa(p2)} Pa")
        self.values["d12"].setText("–" if d12 is None or not math.isfinite(d12) else f"{d12:+.2f} Pa")
        self.values["rate"].setText("–" if rate is None else f"{rate:.1f} Sa/s")
        self.values["sigma"].setText("–" if sigma is None else f"{sigma:.2f} Pa")


# ------------------------------------------------------------------- settings panel


class SettingsPanel(QtWidgets.QWidget):
    """Acquisition settings with datasheet predictions and live measurements."""

    applyRequested = Signal(dict)
    scanRequested = Signal()
    zeroOffsetRequested = Signal(bool)  # True: zero p - p2 now, False: back to no offset
    boardNamed = Signal(str)  # new name for the board shown

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self.detected = "bmp581"  # used for the option lists when sensor = auto

        self.cbSensor = Segmented(["auto", "bmp280", "bme280", "bmp581"], ["Auto", "BMP280", "BME280", "BMP581"])
        self.cbBus = Segmented(["i2c", "spi"], ["I²C", "SPI"])
        self.cbAddr = QtWidgets.QComboBox()
        self.sbCs = QtWidgets.QSpinBox()
        self.sbCs.setRange(0, 54)
        self.sbClk = QtWidgets.QSpinBox()
        self.sbClk.setRange(0, 20000)
        self.sbClk.setSingleStep(100)
        self.sbClk.setSuffix(" kHz")
        self.sbClk.setSpecialValueText("Default")
        self.sbClk.setToolTip("Default: I²C 1 MHz (XIAO 400 kHz, at most 800 kHz), SPI 10 MHz. BMP280/BME280 SPI ≤ 10 MHz, BMP581 ≤ 12 MHz.")
        self.cbOsrP = QtWidgets.QComboBox()
        self.cbOsrT = QtWidgets.QComboBox()
        self.cbOsrH = QtWidgets.QComboBox()
        self.cbOsrH.setToolTip("BME280 humidity oversampling. Off skips the humidity conversion (faster).")
        self.lbOsrH = QtWidgets.QLabel("Humidity OSR")
        self.cbIir = QtWidgets.QComboBox()
        self.segRate = Segmented(["max", "fixed"], ["Max", "Fixed"])
        self.segRate.setToolTip("Max: as fast as the oversampling allows. Fixed: timed forced conversions.")
        self.sbRate = QtWidgets.QDoubleSpinBox()
        self.sbRate.setRange(0.01, 1000.0)
        self.sbRate.setDecimals(2)
        self.sbRate.setSuffix(" Hz")
        self.sbRate.setValue(100.0)
        self.chkClear = QtWidgets.QCheckBox("Clear data on apply")
        self.chkClear.setChecked(True)

        self.pbApply = QtWidgets.QPushButton("Apply settings")
        self.pbApply.setObjectName("primary")
        self.pbApply.setShortcut("Ctrl+Return")
        self.pbApply.setToolTip("Send the settings to the logger board (Ctrl+Enter).")
        self.pbScan = QtWidgets.QPushButton("Scan bus")
        self.pbScan.setToolTip("List the sensors on the selected bus.")
        self.lbFound = QtWidgets.QLabel("–")
        self.lbFound.setWordWrap(True)
        self.lbApplied = QtWidgets.QLabel("–")
        self.lbApplied.setWordWrap(True)
        self.lbApplied2 = QtWidgets.QLabel("Off")
        self.lbApplied2.setWordWrap(True)
        self._found: dict[str, list[str]] = {}

        # Second sensor: own connection, the acquisition settings above
        self.cbSensor2 = Segmented(
            ["off", "auto", "bmp280", "bme280", "bmp581"], ["Off", "Auto", "BMP280", "BME280", "BMP581"]
        )
        self.cbSensor2.setToolTip("Auto: use a second sensor whenever one is found. Off: never.")
        self.cbBus2 = Segmented(["i2c", "spi"], ["I²C", "SPI"])
        self.cbAddr2 = QtWidgets.QComboBox()
        self.cbAddr2.setToolTip("Auto picks the first sensor that sensor 1 is not using.")
        self.sbCs2 = QtWidgets.QSpinBox()
        self.sbCs2.setRange(0, 54)
        self.lbNote2 = QtWidgets.QLabel(
            "Uses the acquisition settings above. On the same I²C bus the two sensors need different "
            "addresses (BMP581: SDO low = 0x46, high = 0x47) and share the bus clock."
        )
        self.lbNote2.setObjectName("note")
        self.lbNote2.setWordWrap(True)

        def form() -> QtWidgets.QFormLayout:
            f = QtWidgets.QFormLayout()
            f.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            f.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)  # label above when narrow
            f.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
            f.setHorizontalSpacing(14)
            f.setVerticalSpacing(8)
            return f

        f_conn = form()
        f_conn.addRow("Sensor", self.cbSensor)
        f_conn.addRow("Bus", self.cbBus)
        f_conn.addRow("I²C address", self.cbAddr)
        f_conn.addRow("SPI chip select", self.sbCs)
        f_conn.addRow("Bus clock", self.sbClk)

        f_acq = form()
        f_acq.addRow("Pressure OSR", self.cbOsrP)
        f_acq.addRow("Temperature OSR", self.cbOsrT)
        f_acq.addRow(self.lbOsrH, self.cbOsrH)
        f_acq.addRow("IIR filter", self.cbIir)
        f_acq.addRow("Rate", self.segRate)
        f_acq.addRow("", self.sbRate)

        self.boxS2 = QtWidgets.QWidget()
        box_lay = QtWidgets.QVBoxLayout(self.boxS2)
        box_lay.setContentsMargins(0, 0, 0, 0)
        box_lay.setSpacing(10)
        f_s2 = form()
        f_s2.addRow("Sensor", self.cbSensor2)
        f_s2.addRow("Bus", self.cbBus2)
        f_s2.addRow("I²C address", self.cbAddr2)
        f_s2.addRow("SPI chip select", self.sbCs2)
        self.lbOffset = QtWidgets.QLabel("none")
        self.lbOffset.setToolTip(
            "Two sensors differ by a fixed offset of typically a few to tens of Pa. Zero takes the median of "
            "p − p2 over the last 10 s as the offset and subtracts it from p − p2 (all of it, and from then on), "
            "so p − p2 shows changes between the sensors, and the average (pavg) sits at sensor 1's level. "
            "p and p2 themselves stay as measured."
        )
        self.pbZero = QtWidgets.QPushButton("Zero")
        self.pbZero.setToolTip("Take the current p − p2 (median of the last 10 s) as the offset")
        self.pbZeroReset = QtWidgets.QPushButton("Reset")
        self.pbZeroReset.setToolTip("No offset: p − p2 as measured")
        for b in (self.pbZero, self.pbZeroReset):
            b.setStyleSheet("QPushButton { padding: 3px 10px; }")  # compact: keeps the panel narrow
        off = QtWidgets.QHBoxLayout()
        off.setContentsMargins(0, 0, 0, 0)
        off.setSpacing(6)
        off.addWidget(self.lbOffset, 1)
        off.addWidget(self.pbZero)
        off.addWidget(self.pbZeroReset)
        f_s2.addRow("p − p2 offset", off)
        self.pbZero.clicked.connect(lambda: self.zeroOffsetRequested.emit(True))
        self.pbZeroReset.clicked.connect(lambda: self.zeroOffsetRequested.emit(False))

        buttons = QtWidgets.QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.pbApply, 2)
        buttons.addWidget(self.pbScan, 1)

        # Prediction / measurement grid
        self.pred: dict[str, QtWidgets.QLabel] = {}
        self.meas: dict[str, QtWidgets.QLabel] = {}
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        for col, text in ((1, "Datasheet"), (2, "Measured")):
            h = QtWidgets.QLabel(text)
            h.setObjectName("colHead")
            h.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
            grid.addWidget(h, 0, col)
        rows = [
            ("conv", "Conversion"),
            ("rate", "Sample rate"),
            ("sigma", "Noise σ"),
            ("dens", "Noise density"),
            ("f3db", "IIR −3 dB"),
        ]
        for i, (key, label) in enumerate(rows, start=1):
            grid.addWidget(QtWidgets.QLabel(label), i, 0)
            self.pred[key] = QtWidgets.QLabel("–")
            self.meas[key] = QtWidgets.QLabel("")
            for lb in (self.pred[key], self.meas[key]):
                lb.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
                lb.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(self.pred[key], i, 1)
            grid.addWidget(self.meas[key], i, 2)
        self.meas["conv"].setToolTip("Measured: standard deviation of the sample spacing.")
        self.meas["sigma"].setToolTip("Std. dev. of p over the last ~2 s after removing a linear trend.")
        self.meas["dens"].setToolTip("Measured σ / √(f/2). Underestimates the raw density when the IIR is on.")
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        self.lbNote = QtWidgets.QLabel("")
        self.lbNote.setObjectName("note")
        self.lbNote.setWordWrap(True)

        self.leBoard = QtWidgets.QLineEdit()
        self.leBoard.setMaxLength(boards.NAME_MAX)
        self.leBoard.setToolTip(
            "Name of this board, e.g. where it stands. It is remembered by the board's ID, so it stays "
            "right when the COM port or address changes, and goes into the header and the name of the files."
        )
        self.leBoard.editingFinished.connect(lambda: self.boardNamed.emit(boards.clean(self.leBoard.text())))
        self.lbBoardId = QtWidgets.QLabel("")
        self.lbBoardId.setWordWrap(True)
        self.lbBoardId.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbBoardId.setToolTip("Factory ID of the board. It belongs to the board, not to the sensor on it.")
        self.show_boards({}, "Connect a board to name it")
        f_dev = form()
        f_dev.addRow("Board name", self.leBoard)
        f_dev.addRow("Board ID", self.lbBoardId)
        f_dev.addRow("Sensor 1", self.lbApplied)
        self.lbApplied2Label = QtWidgets.QLabel("Sensor 2")
        f_dev.addRow(self.lbApplied2Label, self.lbApplied2)
        f_dev.addRow("On the bus", self.lbFound)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(section_title("Connection"))
        layout.addLayout(f_conn)
        layout.addWidget(rule())
        layout.addWidget(section_title("Acquisition"))
        layout.addLayout(f_acq)
        box_lay.addWidget(rule())
        box_lay.addWidget(section_title("Second sensor"))
        box_lay.addLayout(f_s2)
        box_lay.addWidget(self.lbNote2)
        layout.addWidget(self.boxS2)
        layout.addWidget(self.chkClear)
        layout.addLayout(buttons)
        layout.addWidget(rule())
        layout.addWidget(section_title("Performance"))
        layout.addLayout(grid)
        layout.addWidget(self.lbNote)
        layout.addWidget(rule())
        layout.addWidget(section_title("Device"))
        layout.addLayout(f_dev)
        self.boxWifi = QtWidgets.QWidget()  # only for boards that have WiFi
        wifi_lay = QtWidgets.QVBoxLayout(self.boxWifi)
        wifi_lay.setContentsMargins(0, 0, 0, 0)
        wifi_lay.setSpacing(10)
        self.wifi = WifiSettings()
        wifi_lay.addWidget(rule())
        wifi_lay.addWidget(section_title("WiFi"))
        wifi_lay.addWidget(self.wifi)
        self.boxWifi.setVisible(False)
        layout.addWidget(self.boxWifi)
        layout.addWidget(rule())
        layout.addWidget(section_title("Display filters"))
        f_filt = form()
        self.sbLowpass = QtWidgets.QDoubleSpinBox()
        self.sbLowpass.setRange(0.0, 600.0)
        self.sbLowpass.setDecimals(3)
        self.sbLowpass.setSingleStep(0.05)
        self.sbLowpass.setSuffix(" s")
        self.sbLowpass.setSpecialValueText("Off")
        self.sbLowpass.setToolTip("p_lp: moving average of p over this time. Smooths the noise.")
        self.sbHighpass = QtWidgets.QDoubleSpinBox()
        self.sbHighpass.setRange(0.1, 86400.0)
        self.sbHighpass.setDecimals(1)
        self.sbHighpass.setSuffix(" s")
        self.sbHighpass.setToolTip("p_hp: p minus its moving average over this time. Removes the weather drift.")
        f_filt.addRow("Low-pass (p_lp)", self.sbLowpass)
        f_filt.addRow("High-pass (p_hp)", self.sbHighpass)
        layout.addLayout(f_filt)
        lbFilt = QtWidgets.QLabel(
            "Extra channels for the plots, also for sensor 2 (p_lp2, p_hp2). Causal, so they follow live data. "
            "The recorded data and the files stay raw."
        )
        lbFilt.setObjectName("note")
        lbFilt.setWordWrap(True)
        layout.addWidget(lbFilt)
        layout.addWidget(rule())
        layout.addWidget(section_title("Recording"))
        self.recording = RecordingSettings()
        layout.addWidget(self.recording)
        layout.addWidget(rule())
        layout.addWidget(section_title("Alarms"))
        self.alarms = AlarmSettings()
        layout.addWidget(self.alarms)
        layout.addWidget(rule())
        layout.addWidget(section_title("LECO"))
        self.leco = LecoSettings()
        layout.addWidget(self.leco)
        layout.addStretch(1)

        # Signals
        self.cbSensor.currentTextChanged.connect(self._sensor_changed)
        self.cbBus.currentTextChanged.connect(self._bus_changed)
        self.segRate.currentTextChanged.connect(self._rate_mode_changed)
        for w in (self.cbOsrP, self.cbOsrT, self.cbOsrH, self.cbIir):
            w.currentIndexChanged.connect(self.update_prediction)
        self.sbRate.valueChanged.connect(self.update_prediction)
        self.pbApply.clicked.connect(lambda: self.applyRequested.emit(self.get_settings()))
        self.pbScan.clicked.connect(self._found.clear)
        self.pbScan.clicked.connect(self.scanRequested.emit)
        self.cbSensor2.currentTextChanged.connect(self._sensor2_changed)
        self.cbBus2.currentTextChanged.connect(self._sensor2_changed)

        self.set_settings(DEFAULT_SETTINGS)
        self.set_filters(DEFAULT_FILTERS)
        self._s2_running = False
        self._update_s2_visibility()

    # ---- option lists ------------------------------------------------------

    @property
    def effective_sensor(self) -> str:
        s = self.cbSensor.currentText()
        return self.detected if s == "auto" else s

    def _fill(self, combo: QtWidgets.QComboBox, values: Iterable[int], fmt) -> None:
        current = combo.currentData()
        values = tuple(values)
        combo.blockSignals(True)
        combo.clear()
        for v in values:
            combo.addItem(fmt(v), v)
        if current is not None:
            combo.setCurrentIndex(values.index(snap_down(int(current), values)))
        combo.blockSignals(False)

    def _sensor_changed(self) -> None:
        sp = SPECS[self.effective_sensor]
        self._fill(self.cbOsrP, sp.osr, lambda v: f"×{v}")
        self._fill(self.cbOsrT, sp.osr, lambda v: f"×{v}")
        self._fill(self.cbIir, sp.iir, lambda v: "Off" if v == 0 else f"Coefficient {v}")
        # Always filled (hidden for sensors without humidity) so the choice survives switching.
        self._fill(self.cbOsrH, SPECS["bme280"].osr_h, lambda v: "Off" if v == 0 else f"×{v}")
        self.cbOsrH.setVisible(bool(sp.osr_h))
        self.lbOsrH.setVisible(bool(sp.osr_h))
        self._fill_addrs(self.cbAddr, self.cbSensor.currentText())
        self.update_prediction()

    @staticmethod
    def _fill_addrs(combo: QtWidgets.QComboBox, sensor: str) -> None:
        """'Auto' plus the I2C addresses of `sensor` (all of them for auto / off)."""
        cur = combo.currentData() or combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        # Firmware probe order; the BMP280 and BME280 share 0x77/0x76.
        auto_addrs = tuple(dict.fromkeys(a for k in ("bmp581", "bmp280", "bme280") for a in SPECS[k].addrs))
        combo.addItem("Auto", "auto")
        for a in auto_addrs if sensor not in SPECS else SPECS[sensor].addrs:
            combo.addItem(a, a)
        idx = combo.findData(str(cur).lower() if cur else "auto")
        combo.setCurrentIndex(max(idx, 0))
        combo.blockSignals(False)

    def _sensor2_changed(self) -> None:
        on = self.cbSensor2.currentText() != "off"
        spi = self.cbBus2.currentText() == "spi"
        self._fill_addrs(self.cbAddr2, self.cbSensor2.currentText())
        self.cbBus2.setEnabled(on)
        self.cbAddr2.setEnabled(on and not spi)
        self.sbCs2.setEnabled(on and spi)

    def _bus_changed(self) -> None:
        spi = self.cbBus.currentText() == "spi"
        self.cbAddr.setEnabled(not spi)
        self.sbCs.setEnabled(spi)

    def _rate_mode_changed(self) -> None:
        self.sbRate.setEnabled(self.segRate.currentText() == "fixed")
        self.update_prediction()

    # ---- settings in/out ------------------------------------------------------

    def get_settings(self) -> dict[str, Any]:
        return {
            "sensor": self.cbSensor.currentText(),
            "bus": self.cbBus.currentText(),
            "addr": self.cbAddr.currentData() or "auto",
            "cs": self.sbCs.value(),
            "clk_khz": self.sbClk.value(),
            "osr_p": self.cbOsrP.currentData() or 1,
            "osr_t": self.cbOsrT.currentData() or 1,
            "osr_h": self.cbOsrH.currentData() if self.cbOsrH.currentData() is not None else 1,
            "iir": self.cbIir.currentData() or 0,
            "rate": 0.0 if self.segRate.currentText() == "max" else self.sbRate.value(),
            "s2_mode": self.cbSensor2.currentText(),
            "s2_bus": self.cbBus2.currentText(),
            "s2_addr": self.cbAddr2.currentData() or "auto",
            "s2_cs": self.sbCs2.value(),
        }

    def set_settings(self, s: dict[str, Any]) -> None:
        s = {**DEFAULT_SETTINGS, **(s or {})}
        self.cbSensor.blockSignals(True)
        self.cbSensor.setCurrentText(str(s["sensor"]))
        self.cbSensor.blockSignals(False)
        self.cbBus.setCurrentText(str(s["bus"]))
        self._bus_changed()
        for combo, key in (
            (self.cbOsrP, "osr_p"),
            (self.cbOsrT, "osr_t"),
            (self.cbOsrH, "osr_h"),
            (self.cbIir, "iir"),
        ):
            combo.blockSignals(True)
            combo.addItem("", int(s[key]))  # seed the value for _fill's snapping
            combo.setCurrentIndex(combo.count() - 1)
            combo.blockSignals(False)
        self.cbAddr.clear()
        self.cbAddr.addItem(str(s["addr"]), str(s["addr"]))
        self._sensor_changed()
        self.sbCs.setValue(int(s["cs"]))
        self.sbClk.setValue(int(s["clk_khz"]))
        rate = float(s["rate"])
        if rate > 0:
            self.sbRate.setValue(rate)
        self.segRate.setCurrentText("fixed" if rate > 0 else "max")
        self._rate_mode_changed()
        self.cbSensor2.blockSignals(True)
        self.cbSensor2.setCurrentText(str(s["s2_mode"]))
        self.cbSensor2.blockSignals(False)
        self.cbBus2.blockSignals(True)
        self.cbBus2.setCurrentText(str(s["s2_bus"]))
        self.cbBus2.blockSignals(False)
        self.cbAddr2.clear()
        self.cbAddr2.addItem(str(s["s2_addr"]), str(s["s2_addr"]))
        self.sbCs2.setValue(int(s["s2_cs"]))
        self._sensor2_changed()

    # ---- device feedback ----------------------------------------------------

    def set_board(self, board: str) -> None:
        """Chip-select range of the connected board (the firmware also rejects pins in use)."""
        top = BOARDS.get(board, ("", 54))[1]
        for sb in (self.sbCs, self.sbCs2):
            sb.setRange(0, top)
            sb.setToolTip(CS_HINTS.get(board, f"Any free GPIO (0–{top}) that is not an I²C or SPI line."))
        self.boxWifi.setVisible(board in wifi.WIFI_BOARDS)

    def show_boards(self, names: dict[str, str], hint: str = "", editable: bool = False) -> None:
        """The connected board, or the boards an opened recording comes from (ID -> name)."""
        self.leBoard.setText(boards.label(names.values()))
        self.leBoard.setEnabled(editable)
        self.leBoard.setPlaceholderText(hint)
        self.lbBoardId.setText("\n".join(names) or "–")

    def get_filters(self) -> dict[str, float]:
        return {"lp_s": float(self.sbLowpass.value()), "hp_s": float(self.sbHighpass.value())}

    def set_filters(self, f: dict[str, float]) -> None:
        f = {**DEFAULT_FILTERS, **(f or {})}
        for sb, key in ((self.sbLowpass, "lp_s"), (self.sbHighpass, "hp_s")):
            sb.blockSignals(True)
            sb.setValue(float(f[key]))
            sb.blockSignals(False)

    def show_offset(self, offset: float) -> None:
        self.lbOffset.setText("none" if offset == 0 else f"{offset:+.2f} Pa")

    def device_info(self, info: dict[str, str]) -> None:
        if info.get("board"):
            self.set_board(info["board"])
        if info.get("ok") != "1":
            self.lbApplied.setText(f"<span style='color:{theme.current['bad']}'>No sensor answering</span>")
            return
        name = info.get("sensor", "").lower()
        if name in SPECS and name != self.detected:
            self.detected = name
            if self.cbSensor.currentText() == "auto":
                self._sensor_changed()
        where = info.get("addr") or (f"CS {info['cs']}" if "cs" in info else "")
        rate = float(info.get("rate", 0) or 0)
        self.lbApplied.setText(
            f"{info.get('sensor')} on {info.get('bus', '').upper().replace('I2C', 'I²C')} {where}<br>"
            f"{info.get('mode', '')}, OSR {osr_text(info)}, "
            f"IIR {info.get('iir')}, {'max rate' if rate <= 0 else f'{rate:g} Hz'}"
        )

    def _update_s2_visibility(self) -> None:
        """Second-sensor controls only while one runs or a scan found two or more sensors."""
        found = sum(len(v) for v in self._found.values())
        show = self._s2_running or found >= 2
        for w in (self.boxS2, self.lbApplied2Label, self.lbApplied2):
            w.setVisible(show)

    def device_info2(self, info: dict[str, str]) -> None:
        self._s2_running = info.get("ok") == "1"
        self._update_s2_visibility()
        if info.get("sensor") == "off":
            self.lbApplied2.setText("Off")
            return
        if info.get("ok") != "1":
            self.lbApplied2.setText(f"<span style='color:{theme.current['bad']}'>No sensor answering</span>")
            return
        where = info.get("addr") or (f"CS {info['cs']}" if "cs" in info else "")
        self.lbApplied2.setText(
            f"{info.get('sensor')} on {info.get('bus', '').upper().replace('I2C', 'I²C')} {where}<br>"
            f"{info.get('mode', '')}, OSR {osr_text(info)}, IIR {info.get('iir')}"
        )

    def found(self, line: str) -> None:
        """One '#FOUND <bus> ...' line; a scan may send one per bus."""
        parts = line.split()[1:]
        if not parts:
            return
        self._found[parts[0]] = [
            p.replace("bmp", "BMP").replace("bme", "BME").replace("@", " at ") for p in parts[1:]
        ]
        names = [n for v in self._found.values() for n in v]
        self.lbFound.setText("<br>".join(names) if names else "Nothing found")
        self._update_s2_visibility()

    @Slot()
    def update_prediction(self) -> None:
        s = self.get_settings()
        try:
            pr = predict(
                self.effective_sensor, int(s["osr_p"]), int(s["osr_t"]), int(s["iir"]), s["rate"], int(s["osr_h"])
            )
        except (KeyError, ValueError, ZeroDivisionError):
            return
        self.pred["conv"].setText(f"{pr.conv_ms:.2f} ms")
        self.pred["rate"].setText(f"{pr.rate:.1f} Sa/s")
        self.pred["sigma"].setText(f"{'≈' if pr.noise_is_estimate else ''}{pr.noise_pa:.2f} Pa")
        self.pred["dens"].setText(f"{pr.density * 1e3:.0f} mPa/√Hz")
        self.pred["f3db"].setText("Off" if pr.f3db is None else f"{pr.f3db:.3g} Hz")
        notes = []
        if s["rate"] > 0 and s["rate"] > pr.max_rate:
            notes.append(f"{s['rate']:g} Hz is above the {pr.max_rate:.1f} Hz this oversampling allows.")
        if self.effective_sensor in ("bmp280", "bme280") and s["rate"] <= 0:
            notes.append(f"The {SPECS[self.effective_sensor].name} runs slightly below 1/t_conv because of bus overhead.")
        if pr.noise_is_estimate:
            notes.append("≈ σ with the IIR filter is estimated from a first-order filter model.")
        self.lbNote.setText(" ".join(notes))
        self.lbNote.setVisible(bool(notes))

    def measured(self, rate: Optional[float], jitter_us: Optional[float], sigma: Optional[float]) -> None:
        self.meas["rate"].setText("" if rate is None else f"{rate:.1f} Sa/s")
        self.meas["conv"].setText("" if jitter_us is None else f"±{jitter_us:.0f} µs")
        self.meas["sigma"].setText("" if sigma is None else f"{sigma:.2f} Pa")
        if sigma is not None and rate:
            self.meas["dens"].setText(f"{sigma / math.sqrt(rate / 2) * 1e3:.0f} mPa/√Hz")
        else:
            self.meas["dens"].setText("")


# ---------------------------------------------------------------------- main window


class MainWindow(QtWidgets.QMainWindow):
    """Implements the DataLoggerGuiProtocol expected by the vendored plot widgets."""

    _loaded = Signal(object)  # result of open_files' worker thread
    _boards_found = Signal(object)  # boards on WiFi, from the search thread

    class Signals(QtCore.QObject):
        started = Signal()
        update_plots = Signal()
        closing = Signal()

    def __init__(self, port: Optional[str] = None, simulate: bool = False) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 860)

        self.signals = self.Signals()
        # sensor 1 (+ dp12) and sensor 2; p_cs is the running sum behind the display filters
        self.store = DataStore(KEYS1 + ("p_cs",))
        self.store2 = DataStore(STORE_KEYS + ("p_cs",))
        self._cs_ref = {1: 0.0, 2: 0.0}
        self.p2_offset = float(QtCore.QSettings().value("p2_offset", 0.0) or 0.0)  # subtracted from p - p2
        self.current_units: dict[str, str] = dict(UNITS)
        self.plots: list[PlotGroupWidget] = []
        self.reader: Optional[_Reader] = None
        self.info: dict[str, str] = {}
        self.info2: dict[str, str] = {"sensor": "off"}
        self.lsb = {1: (1.0, 1.0, 0.0), 2: (1.0, 1.0, 0.0)}  # p, T, H per sensor
        self.board = ("", "")  # ID and name of the board connected now or last
        self.boards: dict[str, str] = {}  # boards the samples in memory come from, ID -> name
        self._clear_on_next_info = False
        self._pending_infos = 0
        self._changed_since_apply = False
        self.timebase = TimeBase()  # seconds since midnight, see TimeBase
        self._saver: Optional[threading.Thread] = None
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setInterval(200)
        self._save_timer.timeout.connect(self._save_progress)
        # Optional LECO publishing (see leco.py)
        self.leco = LecoPublisher(self)
        self._pub_timer = QtCore.QTimer(self)
        self._pub_timer.timeout.connect(self._publish)
        self._pub_done = {1: 0, 2: 0, "d": 0}  # samples already published (sensor 1, 2, dp12)
        self._filt_done = {1: 0, 2: 0}  # samples with p_lp / p_hp filled in
        self.filters = dict(DEFAULT_FILTERS)
        # Crash-safe recording (see recording.py), about once a second
        self.recorder = AutoSaver(self)
        self._rec_timer = QtCore.QTimer(self)
        self._rec_timer.setInterval(1000)
        self._rec_timer.timeout.connect(self._record)
        # Live pulse detection (see events.py)
        self.detector = EventDetector()
        self.markers = Markers()
        self._detect_timer = QtCore.QTimer(self)
        self._detect_timer.setInterval(250)
        self._detect_timer.timeout.connect(self._detect)
        self._loaded.connect(self._show_loaded)
        self._boards_found.connect(self._show_boards_found)
        # Alarms (see alarms.py)
        self.alarm_monitor = AlarmMonitor()
        self._last_batch: dict[int, float] = {}
        self._connected_at = 0.0
        self._link_lost: Optional[str] = None  # port whose connection failed while streaming
        self._pulse_alarm: tuple[float, str] = (0.0, "")  # until (monotonic), text
        self._alarm_timer = QtCore.QTimer(self)
        self._alarm_timer.setInterval(500)
        self._alarm_timer.timeout.connect(self._check_alarms)
        self._reset_stream_state()

        self._build_ui()

        # Plot refresh, the timer the plot widgets expect as `main_window.timer`.
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._rec_timer.start()
        self._detect_timer.start()
        self._alarm_timer.start()

        self._restore_plots()
        if not self.plots:
            self.spawn_plot(type="SinglePlotWidget", x_key="t", y_key="p", autoCut=0)
            self.spawn_plot(type="SinglePlotWidget", x_key="t", y_key="dt", autoCut=0)

        if simulate:
            self.cbPort.setCurrentText(SIM_PORT)
            self.actionConnect.setChecked(True)
        elif port:
            self.cbPort.setCurrentText(port)
            self.actionConnect.setChecked(True)

    # ---- DataLoggerGuiProtocol --------------------------------------------------

    # Plot ranges are given as indices into the sensor 1 store (see window_start). For
    # sensor 2 channels they are translated through time; negative indices ("the last n
    # samples") apply to the sensor 2 store directly.

    def _resolve(self, key: str) -> tuple[DataStore, str]:
        if key in CH2_KEYS:
            return self.store2, CH2_KEYS[key]
        return self.store, key

    def _index2(self, i: Optional[int]) -> Optional[int]:
        if i is None or i < 0:
            return i
        if i >= self.store.n:
            return self.store2.n
        return self.store2.index_at(float(self.store.get("t")[i]))

    def get_data(self, key: str, start: Optional[int] = None, stop: Optional[int] = None):
        store, k = self._resolve(key)
        if store is self.store2:
            start, stop = self._index2(start), self._index2(stop)
        return store.get(k, start, stop)

    def get_xy_data(
        self,
        y_key: str,
        x_key: Optional[str] = None,
        start: Optional[int] = None,
        stop: Optional[int] = None,
    ):
        ys, yk = self._resolve(y_key)
        if ys is self.store2:
            start, stop = self._index2(start), self._index2(stop)
        y = ys.get(yk, start, stop)
        if x_key is None:
            return (y,)
        if x_key in ("t", "t2"):  # one time axis for both sensors
            return (ys.get("t", start, stop), y)
        xs, xk = self._resolve(x_key)
        if xs is ys:
            return (xs.get(xk, start, stop), y)
        # x from the other sensor: interpolate it to the times of y
        tx = xs.get("t")
        if len(tx) < 2:
            return (np.full(len(y), np.nan), y)
        return (np.interp(ys.get("t", start, stop), tx, xs.get(xk), left=np.nan, right=np.nan), y)

    def _window(self, store: DataStore, start: Optional[int]) -> int:
        """First index of a plot window in `store` (start as the plot widgets pass it)."""
        if store is self.store2:
            start = self._index2(start)
        if start is None:
            return 0
        if start < 0:
            return max(store.n + start, 0)
        return min(start, store.n)

    def get_plot_data(
        self,
        y_key: str,
        x_key: Optional[str] = None,
        start: Optional[int] = None,
        x_range: Optional[tuple[float, float]] = None,
        width: int = 1000,
    ):
        """What a plot draws: like get_xy_data, but long ranges come as a min/max envelope.

        `x_range` (the visible x range while the user has zoomed or panned) limits the data to
        what is visible, so zooming in shows the raw samples again. `width` is the plot width in
        pixels; the envelope has about one chunk (two points) per pixel. X axes other than time
        and index get the raw data.
        """
        if x_key not in (None, "index", "t", "t2"):
            return self.get_xy_data(y_key, x_key, start)
        ys, yk = self._resolve(y_key)
        w0 = self._window(ys, start)
        a, b = w0, ys.n
        if x_range is not None and b > a:
            x0, x1 = x_range
            if x_key in (None, "index"):
                lo, hi = w0 + math.floor(x0) - 1, w0 + math.ceil(x1) + 2
            else:
                lo, hi = ys.index_at(x0) - 1, ys.index_at(x1) + 1
            a, b = max(a, lo), min(b, hi)
            if b <= a:
                return (np.empty(0), np.empty(0))
        idx, y = ys.envelope(yk, a, b, max(width, 100))
        x = (idx - w0).astype(np.float64) if x_key in (None, "index") else ys.get("t")[idx]
        return (x, y)

    def get_data_between(self, y_key: str, x_key: str, x0: float, x1: float) -> np.ndarray:
        """Values of `y_key` with x0 <= x <= x1 (the plots' evaluation between two lines)."""
        if x_key not in ("t", "t2"):
            x, y = self.get_xy_data(y_key, x_key)
            return y[(x0 <= x) & (x <= x1)]
        store, k = self._resolve(y_key)
        a, b = store.index_at(x0), store.index_at(np.nextafter(x1, np.inf))
        return store.get(k, a, b)

    def get_limits(self, key: str) -> tuple[float, float]:
        """Min and max of all data of `key` (the plots' global limit lines)."""
        store, k = self._resolve(key)
        return store.limits(k)

    def has_sensor2(self) -> bool:
        """A second sensor is running, or its data is still stored."""
        return self.info2.get("ok") == "1" or self.store2.n > 0

    def get_data_keys(self) -> Iterable[str]:
        return KEYS if self.has_sensor2() else STORE_KEYS

    def _refresh_keys(self, had_sensor2: bool) -> None:
        """Update the plots' channel lists when sensor 2 appears or goes away."""
        if self.has_sensor2() != had_sensor2:
            for plot in self.plots:
                plot.updateKeys()
            self.analysis.refresh_keys()

    def get_series(self, key: str, seconds: float) -> tuple[np.ndarray, np.ndarray]:
        """Times and values of `key` over the last `seconds` (0: all), for the analysis."""
        store, k = self._resolve(key)
        stop = self._diff_done if k in ("dp12", "pavg") else store.n  # filled in behind
        start = store.start_of_last(seconds) if seconds > 0 else None
        return store.get("t", start, stop), store.get(k, start, stop)

    def datasheet_density(self, key: str) -> Optional[float]:
        """Datasheet noise density (Pa/√Hz) of a pressure channel at the running settings."""
        def density(info: dict[str, str]) -> Optional[float]:
            name = info.get("sensor", "").lower()
            if info.get("ok") != "1" or name not in SPECS:
                return None
            try:
                return predict(name, int(info.get("osr_p", 1)), int(info.get("osr_t", 1)), int(info.get("iir", 0)),
                               float(info.get("rate", 0) or 0), int(info.get("osr_h", 0) or 0)).density
            except (KeyError, ValueError, ZeroDivisionError):
                return None
        if key == "p":
            return density(self.info)
        if key == "p2":
            return density(self.info2)
        if key == "dp12":
            d1, d2 = density(self.info), density(self.info2)
            return math.hypot(d1, d2) if d1 and d2 else None
        if key == "pavg":
            d1, d2 = density(self.info), density(self.info2)
            return math.hypot(d1, d2) / 2 if d1 and d2 else None
        return None

    def window_start(self, seconds: float) -> Optional[int]:
        """Start index for a plot showing the last `seconds` of data."""
        return self.store.start_of_last(seconds)

    # ---- UI ------------------------------------------------------------------

    def _build_ui(self) -> None:
        tb = self.addToolBar("Main")
        tb.setObjectName("main_toolbar")
        tb.setMovable(False)
        tb.setIconSize(QtCore.QSize(18, 18))
        tb.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toolbar = tb

        self.cbPort = QtWidgets.QComboBox()
        self.cbPort.setMinimumContentsLength(12)
        self.cbPort.setEditable(True)
        self.cbPort.setToolTip("Serial port of the board, its network address (XIAO on WiFi), or SIMULATOR to try the app "
                               "without hardware.")
        tb.addWidget(self.cbPort)
        self.actionRefresh = tb.addAction("")
        self.actionRefresh.setToolTip("Refresh the port list and look for boards on WiFi")
        self.actionRefresh.triggered.connect(self._refresh_ports)

        self.actionConnect = QtGui.QAction("Connect", self)
        self.actionConnect.setCheckable(True)
        self.actionConnect.setShortcut("Ctrl+R")
        self.actionConnect.setToolTip("Connect and start streaming (Ctrl+R)")
        self.actionConnect.toggled.connect(self._toggle_connection)
        tb.addAction(self.actionConnect)
        tb.widgetForAction(self.actionConnect).setObjectName("connectButton")
        tb.addSeparator()

        self.actionClear = tb.addAction("Clear")
        self.actionClear.setToolTip("Discard all stored samples (Ctrl+L)")
        self.actionClear.setShortcut("Ctrl+L")
        self.actionClear.triggered.connect(self.clear_data)
        self.actionOpen = tb.addAction("Open")
        self.actionOpen.setToolTip("Open saved recordings, e.g. the auto-save files of a day (Ctrl+O)")
        self.actionOpen.setShortcut("Ctrl+O")
        self.actionOpen.triggered.connect(self.open_files)
        self.actionSave = tb.addAction("Save CSV")
        self.actionSave.setToolTip("Save all samples to CSV (Ctrl+S)")
        self.actionSave.setShortcut("Ctrl+S")
        self.actionSave.triggered.connect(self.save_data)
        self.actionNote = tb.addAction("Note")
        self.actionNote.setToolTip("Add a note at this moment, e.g. “door open” (Ctrl+N)")
        self.actionNote.setShortcut("Ctrl+N")
        self.actionNote.triggered.connect(self.add_note)
        tb.addSeparator()
        self.actionPlot = tb.addAction("Plot")
        self.actionPlot.setToolTip("Add a single plot (Ctrl+P)")
        self.actionPlot.setShortcut("Ctrl+P")
        self.actionPlot.triggered.connect(lambda: self.spawn_plot(type="SinglePlotWidget", x_key="t", y_key="p"))
        self.actionMulti = tb.addAction("Multi-axis")
        self.actionMulti.setToolTip("Add a plot with several y axes (Ctrl+M)")
        self.actionMulti.setShortcut("Ctrl+M")
        self.actionMulti.triggered.connect(lambda: self.spawn_plot(type="MultiPlotWidget", x_key="t"))
        self.actionClosePlots = tb.addAction("Close plots")
        self.actionClosePlots.setToolTip("Close all plots")
        self.actionClosePlots.triggered.connect(self.clear_plots)

        spacer = QtWidgets.QWidget()
        spacer.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)

        # Settings dock
        self.settings = SettingsPanel()
        self.settings.set_settings(self._load_settings())
        self.settings.applyRequested.connect(self.apply_settings)
        self.settings.scanRequested.connect(lambda: self._send("scan"))
        self.settings.zeroOffsetRequested.connect(self.zero_offset)
        self.settings.boardNamed.connect(self._name_board)
        self.settings.wifi.commandRequested.connect(self._send)
        self.settings.wifi.connectRequested.connect(self._switch_to)
        self.settings.show_offset(self.p2_offset)
        self.settings.set_filters(dict(QtCore.QSettings().value("filters") or {}))
        self.filters = self.settings.get_filters()
        for sb in (self.settings.sbLowpass, self.settings.sbHighpass):
            sb.editingFinished.connect(self._filters_changed)
        self.settings.alarms.set_config(dict(QtCore.QSettings().value("alarms") or {}))
        self.settings.alarms.changed.connect(self._alarms_changed)
        self.settings.recording.set_config(dict(QtCore.QSettings().value("recording") or {}))
        self.recorder.configure(self.settings.recording.get_config())
        self.settings.recording.changed.connect(self._recording_changed)
        self.leco.status.connect(self.settings.leco.show_status)
        self.settings.leco.changed.connect(self._leco_changed)
        self.settings.leco.set_config(dict(QtCore.QSettings().value("leco") or {}))
        if self.settings.leco.get_config()["enabled"]:
            QtCore.QTimer.singleShot(0, lambda: self._leco_changed(self.settings.leco.get_config()))
        scroll = FitWidthScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidget(self.settings)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.dockSettings = QtWidgets.QDockWidget("Settings", self)
        self.dockSettings.setObjectName("settings_dock")
        self.dockSettings.setFeatures(
            QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        self.dockSettings.setWidget(scroll)
        # FitWidthScrollArea keeps the dock as wide as the panel needs; F2 hides it in a small window.
        self.addDockWidget(QtCore.Qt.DockWidgetArea.LeftDockWidgetArea, self.dockSettings)
        self.actionSettings = self.dockSettings.toggleViewAction()
        self.actionSettings.setText("Settings")
        self.actionSettings.setShortcut("F2")
        self.actionSettings.setToolTip("Show or hide the settings (F2)")
        tb.addAction(self.actionSettings)

        # Event log dock (bottom)
        self.eventLog = EventLog(lambda t: clock_text(self.timebase.midnight, t))
        self.eventLog.set_settings(dict(QtCore.QSettings().value("events") or {}))
        self.detector.threshold = self.eventLog.get_settings()["threshold"]
        self.eventLog.settingsChanged.connect(self._events_changed)
        self.eventLog.activated.connect(self.show_time)
        self.eventLog.cleared.connect(self.markers.clear)
        self.dockEvents = QtWidgets.QDockWidget("Events", self)
        self.dockEvents.setObjectName("events_dock")
        self.dockEvents.setFeatures(
            QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        self.dockEvents.setWidget(self.eventLog)
        self.addDockWidget(QtCore.Qt.DockWidgetArea.BottomDockWidgetArea, self.dockEvents)
        self.resizeDocks([self.dockEvents], [170], QtCore.Qt.Orientation.Vertical)
        self.actionEvents = self.dockEvents.toggleViewAction()
        self.actionEvents.setText("Events")
        self.actionEvents.setShortcut("F3")
        self.actionEvents.setToolTip("Show or hide the event log (F3)")
        tb.addAction(self.actionEvents)

        # Noise / stability analysis dock (right, hidden until asked for)
        self.analysis = AnalysisPanel(self.get_series, lambda: list(self.get_data_keys()),
                                      self.datasheet_density, self.current_units)
        self.dockAnalysis = QtWidgets.QDockWidget("Noise and stability", self)
        self.dockAnalysis.setObjectName("analysis_dock")
        self.dockAnalysis.setFeatures(
            QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        self.dockAnalysis.setWidget(self.analysis)
        self.addDockWidget(QtCore.Qt.DockWidgetArea.RightDockWidgetArea, self.dockAnalysis)
        self.dockAnalysis.hide()
        self.dockAnalysis.visibilityChanged.connect(lambda on: on and QtCore.QTimer.singleShot(0, self.analysis.update_now))
        self.actionAnalysis = self.dockAnalysis.toggleViewAction()
        self.actionAnalysis.setText("Analysis")
        self.actionAnalysis.setShortcut("F4")
        self.actionAnalysis.setToolTip("Noise spectrum and Allan deviation (F4)")
        tb.addAction(self.actionAnalysis)

        self.actionTheme = tb.addAction("Light theme")
        self.actionTheme.setShortcut("Ctrl+T")
        self.actionTheme.setToolTip("Switch between dark and light (Ctrl+T)")
        self.actionTheme.triggered.connect(self.toggle_theme)
        # icon only (tooltips say what they do), so the toolbar fits a 1440 px window
        for action in (self.actionClosePlots, self.actionTheme):
            tb.widgetForAction(action).setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly)

        # Central area: readout above the plot docks
        self.readout = ReadoutBar()
        self.dockArea = DockArea()
        central = QtWidgets.QWidget()
        central.setObjectName("central")
        vl = QtWidgets.QVBoxLayout(central)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)
        vl.addWidget(self.readout)
        plots_holder = QtWidgets.QWidget()
        ph = QtWidgets.QVBoxLayout(plots_holder)
        ph.setContentsMargins(8, 8, 8, 8)
        ph.addWidget(self.dockArea)
        vl.addWidget(plots_holder, 1)
        self.setCentralWidget(central)

        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        self.lbStatus = QtWidgets.QLabel("Not connected")
        self.lbCount = QtWidgets.QLabel("0 samples")
        self.lbGaps = QtWidgets.QLabel("No gaps")
        self.lbRec = QtWidgets.QLabel("")
        self.lbAlarm = QtWidgets.QLabel("")
        self.lbAlarm.setVisible(False)
        sb.addWidget(self.lbAlarm)
        sb.addWidget(self.lbStatus, 1)
        sb.addPermanentWidget(self.lbRec)
        sb.addPermanentWidget(self.lbCount)
        sb.addPermanentWidget(self.lbGaps)

        self._refresh_ports()
        port = QtCore.QSettings().value("port", "", str)
        if port:
            self.cbPort.setCurrentText(port)
        state = QtCore.QSettings().value("window_state")
        if state is not None:
            self.restoreState(state)
        self._restyle()

    def _restyle(self) -> None:
        """Icons, docks and plots after a theme change."""
        t = theme.current
        ic = theme.icon
        self.actionRefresh.setIcon(ic("refresh", t["text2"]))
        self.actionClear.setIcon(ic("trash"))
        self.actionSave.setIcon(ic("save"))
        self.actionOpen.setIcon(ic("open"))
        self.actionNote.setIcon(ic("note"))
        self.actionPlot.setIcon(ic("plot"))
        self.actionMulti.setIcon(ic("multi"))
        self.actionClosePlots.setIcon(ic("close"))
        self.actionSettings.setIcon(ic("sliders"))
        self.actionEvents.setIcon(ic("flag"))
        self.actionAnalysis.setIcon(ic("spectrum"))
        self.analysis.restyle()
        self.markers.restyle()
        self.actionTheme.setIcon(ic("theme"))
        self.actionTheme.setText("Light theme" if theme.current_name == "dark" else "Dark theme")
        self._update_connect_button()
        for plot in self.plots:
            plot._dock.restyle()  # type: ignore[attr-defined]
            self._style_plot(plot)

    def _update_connect_button(self) -> None:
        on = self.reader is not None
        self.actionConnect.setIcon(theme.dot_icon(theme.current["good"] if on else theme.current["text2"]))
        self.actionConnect.setText("Disconnect" if on else "Connect")

    @Slot()
    def toggle_theme(self) -> None:
        name = "light" if theme.current_name == "dark" else "dark"
        theme.apply(QtWidgets.QApplication.instance(), name)
        QtCore.QSettings().setValue("theme", name)
        self._restyle()

    @Slot()
    def _refresh_ports(self) -> None:
        current = self.cbPort.currentText()
        self.cbPort.clear()
        ports = sorted(serial.tools.list_ports.comports(), key=lambda p: p.device)
        ports.sort(key=lambda p: p.vid not in USB_VIDS)  # logger boards first
        known = boards.names()
        for p in ports:
            self.cbPort.addItem(p.device, p.device)
            name = known.get(boards.norm(p.serial_number))
            tip = f"{name}: {p.description}" if name else p.description
            self.cbPort.setItemData(self.cbPort.count() - 1, tip, QtCore.Qt.ItemDataRole.ToolTipRole)
        for board_id, b in wifi.known().items():
            self._add_wifi_port(b["address"], known.get(board_id, ""), b.get("board", ""))
        self.cbPort.addItem(SIM_PORT)
        if current:
            self.cbPort.setCurrentText(current)
        threading.Thread(target=self._search_boards, daemon=True).start()

    def _add_wifi_port(self, address: str, name: str, board: str, at: Optional[int] = None) -> None:
        what = f"{BOARDS.get(board, (board, 0))[0]} on WiFi"
        i = self.cbPort.count() if at is None else at
        self.cbPort.insertItem(i, address, address)
        self.cbPort.setItemData(i, f"{name}: {what}" if name else what, QtCore.Qt.ItemDataRole.ToolTipRole)

    def _search_boards(self) -> None:
        """Worker thread: boards that answer on the network."""
        try:
            self._boards_found.emit(wifi.discover())
        except Exception as exc:  # no network, or the window is gone
            log.info("Search for boards on WiFi: %s", exc)

    @Slot(object)
    def _show_boards_found(self, found: list) -> None:
        names, before = boards.names(), wifi.known()
        current = self.cbPort.currentText()
        for b in found:
            address, old = wifi.address_text(b), before.get(b["id"], {}).get("address")
            wifi.remember(b["id"], address, b["board"])
            if old and old != address:
                if self.reader is None and current == old:
                    current = address
                if (i := self.cbPort.findText(old)) >= 0:
                    self.cbPort.removeItem(i)
            if self.cbPort.findText(address) < 0:
                self._add_wifi_port(address, names.get(b["id"], ""), b["board"], max(self.cbPort.findText(SIM_PORT), 0))
        self.cbPort.setCurrentText(current)

    @Slot(str)
    def _switch_to(self, address: str) -> None:
        """Go on over WiFi with the board that is connected by USB."""
        self.actionConnect.setChecked(False)
        if self.cbPort.findText(address) < 0:
            self._add_wifi_port(address, self.board[1], self.info.get("board", ""), 0)
        self.cbPort.setCurrentText(address)
        self.actionConnect.setChecked(True)

    # ---- settings ----------------------------------------------------------------

    @staticmethod
    def _load_settings() -> dict[str, Any]:
        s = QtCore.QSettings().value("sensor_settings")
        return dict(s) if isinstance(s, dict) else dict(DEFAULT_SETTINGS)

    @Slot(dict)
    def apply_settings(self, s: dict[str, Any]) -> None:
        QtCore.QSettings().setValue("sensor_settings", s)
        if self.reader is None:
            self.statusBar().showMessage("Settings saved. They are sent when you connect.", 4000)
            return
        self._clear_on_next_info = self.settings.chkClear.isChecked()
        self._pending_infos = 3  # #INFO2 (released), #INFO, #INFO2
        self._changed_since_apply = False
        if isinstance(self.reader, WifiReader):
            self.reader.config = self._config_commands(s)
        for cmd in self._config_commands(s):
            self._send(cmd)

    @staticmethod
    def _config_commands(s: dict[str, Any]) -> list[str]:
        """Sensor 2 is switched off first, so it releases a sensor it may have taken over on auto
        (older firmware lets sensor 2 pick up sensor 1's device while sensor 1 has lost it); then
        sensor 1 gets its device and sensor 2 looks for a second one."""
        return ["set2 sensor=off", settings_to_command(s), settings_to_command2(s)]

    def _send(self, cmd: str) -> None:
        if self.reader is not None:
            self.reader.send(cmd)
        else:
            self.statusBar().showMessage("Connect first.", 3000)

    # ---- plots -----------------------------------------------------------------

    def spawn_plot(
        self, autoCut: Optional[int] = 0, type: str = "", name: Optional[str] = None, **kwargs
    ) -> PlotGroupWidget:
        # `name` (stored by older versions) is ignored: the title follows the channels.
        cls = MultiPlotWidget if type == "MultiPlotWidget" else SinglePlotWidget
        plot = cls(self, autoCut=autoCut or 0, grid=True, log=log, **kwargs)  # type: ignore
        plot.pbOptions.setToolTip("Plot options")
        dock = theme.ThemedDock(plot_title(plot), widget=plot, closable=True)
        plot._dock = dock  # type: ignore[attr-defined]
        self.dockArea.addDock(dock)
        self.plots.append(plot)

        self.signals.closing.connect(dock.close)
        self.signals.closing.connect(plot.close)
        self.signals.started.connect(plot.updateKeys)
        self.signals.update_plots.connect(plot.update)
        dock.sigClosed.connect(lambda _d, p=plot: self._plot_closed(p))
        if isinstance(plot, SinglePlotWidget):
            # The widget's own dots/lines toggle uses hard-coded colours; re-apply the theme after it.
            plot.actionDots.toggled.connect(lambda _c, p=plot: self._style_plot(p))
        self._style_plot(plot)
        return plot

    def _style_plot(self, plot: PlotGroupWidget) -> None:
        theme.style_plot(plot.plotWidget)
        if isinstance(plot, SinglePlotWidget):
            color = theme.current["series1"]
            trace = plot.reference
            if plot.actionDots.isChecked():
                trace.setPen(None)
                trace.setSymbol("o")
                trace.setSymbolSize(5)
                trace.setSymbolPen(None)
                trace.setSymbolBrush(pg.mkBrush(color))
            else:
                trace.setSymbol(None)
                trace.setPen(pg.mkPen(color, width=1))

    def _plot_closed(self, plot: PlotGroupWidget) -> None:
        for sig, slot in (
            (self.signals.update_plots, plot.update),
            (self.signals.started, plot.updateKeys),
            (self.signals.closing, plot.close),
        ):
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        if plot in self.plots:
            self.plots.remove(plot)
        plot.clear_plot()

    @Slot()
    def clear_plots(self) -> None:
        for plot in list(self.plots):
            plot._dock.close()  # type: ignore[attr-defined]

    def _store_plots(self) -> None:
        cfg = []
        for plot in self.plots:
            cfg.append(plot.get_configuration())
        QtCore.QSettings().setValue("plot_configuration", cfg)

    def _restore_plots(self) -> None:
        try:
            cfg = QtCore.QSettings().value("plot_configuration")
            for c in cfg or []:
                self.spawn_plot(**dict(c))
        except Exception as exc:
            log.exception("Restoring plots failed.", exc_info=exc)
            self.clear_plots()

    # ---- connection ------------------------------------------------------------

    def _reset_stream_state(self) -> None:
        # Continue the time axis after the stored data (reconnect without clearing).
        ends = [float(st.get("t", -1)[0]) for st in (self.store, self.store2) if st.n]
        if ends:
            self.timebase = TimeBase(max(ends), self.timebase.midnight)
        else:
            self.timebase = TimeBase()
        self._last_seq: dict[int, int] = {}
        self.gaps = {1: 0, 2: 0}  # lines lost on USB or WiFi
        self.dropouts = {1: Dropouts(), 2: Dropouts()}  # samples the board never took
        self.dropouts[1].reset(self.store.n)
        self.dropouts[2].reset(self.store2.n)
        self._diff_done = self.store.n  # sensor 1 samples that have p - p2 filled in
        if hasattr(self, "_pub_done"):
            self._pub_done = {1: self.store.n, 2: self.store2.n, "d": self._diff_done}

    @Slot(bool)
    def _toggle_connection(self, checked: bool) -> None:
        if checked:
            port = self.cbPort.currentText().strip()
            if not port:
                self.actionConnect.setChecked(False)
                return
            QtCore.QSettings().setValue("port", port)
            self._record()  # rows so far belong to the board connected before
            on_wifi = wifi.is_address(port)
            self._set_board("" if port == SIM_PORT else wifi.id_at(port) if on_wifi else boards.read_id(port))
            self._wifi_asked = False
            self.settings.wifi.set_link("" if port == SIM_PORT else "wifi" if on_wifi else "usb")
            self._connected_at = time.monotonic()
            self._last_batch = {}
            self._link_lost = None
            self._reset_stream_state()
            s = self.settings.get_settings()
            QtCore.QSettings().setValue("sensor_settings", s)
            config = self._config_commands(s)
            init = config + ["scan", "s"]
            if port == SIM_PORT:
                self.reader = SimReader(init, self)
            elif on_wifi:
                self.reader = WifiReader(port, config, init, self.board[0], self)
                self.reader.linked.connect(self._on_link)
                self.reader.signal_strength.connect(self.settings.wifi.signal)
            else:
                self.reader = SerialReader(port, init, self)
            self.reader.batch.connect(self._on_batch)
            self.reader.message.connect(self._on_message)
            self.reader.failed.connect(self._on_failed)
            self.reader.finished.connect(self._on_reader_finished)
            self.reader.start()
            self.cbPort.setEnabled(False)
            self.lbStatus.setText(f"Connecting to {port}")
            self._update_connect_button()
            self.signals.started.emit()
        else:
            self._stop_reader()
            self._link_lost = None  # stopped on purpose
            self._check_alarms()

    # ---- board ID and name ---------------------------------------------------------

    def _set_board(self, board_id: str) -> None:
        self.board = self.recorder.board = (board_id, boards.names().get(board_id, ""))
        if not self.store.n and not self.store2.n:
            self.boards = {}
        if board_id:
            self.boards[board_id] = self.board[1]
            self.settings.show_boards({board_id: self.board[1]}, "Not named", editable=True)
        else:
            self.settings.show_boards({}, "This port has no board ID")

    @Slot(str)
    def _name_board(self, name: str) -> None:
        """The name was edited in the settings panel."""
        board_id, old = self.board
        if not board_id or name == old:
            return
        if name and boards.taken_by(name, board_id):
            self.statusBar().showMessage(f"Another board is already called “{name}”.", 6000)
            self.settings.show_boards({board_id: old}, "Not named", editable=True)
            return
        self._record()  # rows so far go to the file with the old name
        boards.set_name(board_id, name)
        self._set_board(board_id)
        if self.reader is not None and self.info.get("ok") == "1":
            self._show_streaming()

    def _show_streaming(self) -> None:
        board = BOARDS.get(self.info.get("board", ""), (self.info.get("board", ""), 0))[0]
        what = ", ".join(s for s in (self.board[1], board) if s)
        self.lbStatus.setText(f"Streaming from {self.cbPort.currentText()}" + (f" ({what})" if what else ""))

    @Slot(bool, str)
    def _on_link(self, up: bool, address: str) -> None:
        """The WiFi connection broke, or is back."""
        if self.sender() is not self.reader:
            return
        if up:
            self._link_lost = None
            if self.info.get("ok") == "1":
                self._show_streaming()
        else:
            self._link_lost = address
            self.lbStatus.setText(f"WiFi connection to {address} lost. Trying again …")

    def _stop_reader(self) -> None:
        self.settings.wifi.set_link("")
        if self.reader is not None:
            self.reader.stop()
            self.reader.wait(4000)
            self.reader = None
        self.actionConnect.blockSignals(True)
        self.actionConnect.setChecked(False)
        self.actionConnect.blockSignals(False)
        self.cbPort.setEnabled(True)
        self.lbStatus.setText("Not connected")
        self.readout.lbSensor.setText("Not connected")
        self._update_connect_button()

    @Slot()
    def _on_reader_finished(self) -> None:
        if self.reader is not None and self.reader.isFinished():
            self.reader = None
            self._stop_reader()

    @Slot(str)
    def _on_failed(self, msg: str) -> None:
        log.error(msg)
        self.lbStatus.setText(msg)
        if self._last_batch:  # was streaming: the link broke (unplugged, board reset, ...)
            self._link_lost = self.cbPort.currentText()

    @staticmethod
    def _lsb(info: dict[str, str]) -> tuple[float, float, float]:
        return float(info.get("p_lsb", 1.0)), float(info.get("T_lsb", 1.0)), float(info.get("H_lsb", 0.0) or 0.0)

    @staticmethod
    def _where(info: dict[str, str]) -> str:
        bus = info.get("bus", "").upper().replace("I2C", "I²C")
        at = info.get("addr") or (f"CS {info['cs']}" if "cs" in info else "")
        return f"{info.get('sensor')} on {bus} {at}"

    def _sensor_text(self) -> str:
        if self.info.get("ok") != "1":
            text = "No sensor answering"
        else:
            text = (
                f"{self._where(self.info)}\n"
                f"OSR {osr_text(self.info)}, IIR {self.info.get('iir')}, "
                f"{self.info.get('conv_ms')} ms per conversion"
            )
        if self.info2.get("ok") == "1":
            text += f"\nSensor 2: {self._where(self.info2)}"
        return text

    def _info_received(self, changed: bool) -> None:
        """Clear on apply once both sensors have reported, if anything changed."""
        self._changed_since_apply |= changed
        if self._pending_infos > 0:
            self._pending_infos -= 1
            if self._pending_infos > 0:
                return
        if self._clear_on_next_info and self._changed_since_apply:
            self.clear_data()
        self._clear_on_next_info = False
        self._changed_since_apply = False

    @Slot(str)
    def _on_message(self, line: str) -> None:
        log.info(line)
        if line.startswith("#INFO"):
            self._record()  # rows so far belong to the old sensor description (file header)
        if line.startswith("#INFO2"):
            info = parse_kv(line)
            changed = any(self.info2.get(k) != v for k, v in info.items())
            had = self.has_sensor2()
            self.info2 = info
            self._refresh_keys(had)
            self.lsb[2] = self._lsb(info)
            on = info.get("ok") == "1"
            for key in ("p2", "d12"):
                self.readout.want(key, on)
            self.settings.device_info2(info)
            self._update_leco_variables()
            self.readout.lbSensor.setText(self._sensor_text())
            self._info_received(changed)
        elif line.startswith("#INFO"):
            info = parse_kv(line)
            changed = any(self.info.get(k) != v for k, v in info.items())
            self.info = info
            self.lsb[1] = self._lsb(info)
            humidity = info.get("ok") == "1" and self.lsb[1][2] > 0 and int(info.get("osr_h", 0) or 0) > 0
            self.readout.want("RH", humidity)
            self.settings.device_info(info)
            self._update_leco_variables()
            self.readout.lbSensor.setText(self._sensor_text())
            if info.get("ok") == "1":
                self._show_streaming()
            else:
                self.lbStatus.setText("Connected, but no sensor answers. Check wiring and settings.")
            self._info_received(changed)
            if info.get("board") in wifi.WIFI_BOARDS and not self._wifi_asked:
                self._wifi_asked = True
                self._send("wifi")
        elif line.startswith("#HELLO"):  # WiFi: which board this is
            kv = parse_kv(line)
            address = self.reader.address if isinstance(self.reader, WifiReader) else ""
            wifi.remember(kv.get("id", ""), address, kv.get("board", ""))
            if address and address != self.cbPort.currentText():  # it has moved
                self.cbPort.setCurrentText(address)
                QtCore.QSettings().setValue("port", address)
            if kv.get("id", "") != self.board[0]:
                self._set_board(kv.get("id", ""))
        elif line.startswith("#RESTART"):  # the board was switched off meanwhile: new run
            self._record()
            self.timebase.new_run()
            self._last_seq.clear()
        elif line.startswith(("#WIFI", "#NET")):
            kv = self.settings.wifi.received(line) or {}
            if kv.get("id") and not self.board[0]:
                self._set_board(kv["id"])
            if kv.get("state") == "connected":
                port = kv.get("port", str(wifi.PORT))
                wifi.remember(kv["id"], wifi.address_text({"ip": kv.get("ip", ""), "port": port}),
                              self.info.get("board", ""))
        elif line.startswith("#FOUND"):
            self.settings.found(line)
        elif line.startswith("#ERR"):
            msg = line[4:].strip()
            self.lbStatus.setText(msg[:1].upper() + msg[1:])

    @Slot(object)
    def _on_batch(self, batch: tuple[int, np.ndarray]) -> None:
        ch, rows = batch
        seq = rows[:, 0]
        self._last_batch[ch] = time.monotonic()

        # Firmware restarted streaming (seq reset): new run for both sensors.
        last = self._last_seq.get(ch)
        if last is not None and seq[0] < last:
            self.timebase.new_run()
            self._last_seq.clear()
            last = None

        t, d_us, first = self.timebase.unwrap(ch, rows[:, 1])
        dt_ms = d_us.astype(np.float64) / 1e3
        if first:
            dt_ms[0] = np.nan

        dseq = np.diff(seq, prepend=seq[0] - 1 if last is None else last)
        self.gaps[ch] += int(np.sum(np.clip(dseq - 1, 0, None)))
        self._last_seq[ch] = int(seq[-1])

        p_lsb, T_lsb, H_lsb = self.lsb[ch]
        cols = {
            "t": t,
            "p": rows[:, 2] * p_lsb,
            "T": rows[:, 3] * T_lsb,
            "RH": np.where(rows[:, 4] >= 0, rows[:, 4] * H_lsb, np.nan) if H_lsb > 0 else np.full(len(rows), np.nan),
            "dt": dt_ms,
            "seq": seq,
        }
        had = self.has_sensor2()
        (self.store if ch == 1 else self.store2).extend(cols)
        if ch == 2:
            self._refresh_keys(had)
        self._update_diff()
        self._update_filters(ch)

    def _update_filters(self, ch: int) -> None:
        """Fill p_lp and p_hp for the new samples of one sensor."""
        st = self.store if ch == 1 else self.store2
        a = self._filt_done[ch]
        if st.n <= a:
            return
        p = st.get("p")
        cs = st.get("p_cs")
        if a == 0 or not np.isfinite(cs[a - 1]):  # (re)start the running sum
            self._cs_ref[ch] = float(p[0])
            st.put("p_cs", 0, np.cumsum(p - self._cs_ref[ch]))
        else:
            st.put("p_cs", a, cs[a - 1] + np.cumsum(p[a:] - self._cs_ref[ch]))
        self._fill_filters(st, ch, a)
        self._filt_done[ch] = st.n

    def _fill_filters(self, st: DataStore, ch: int, a: int) -> None:
        t, p, cs = st.get("t"), st.get("p"), st.get("p_cs")
        ref = self._cs_ref[ch]
        st.put("p_lp", a, window_means(t, p, cs, ref, self.filters["lp_s"], a))
        st.put("p_hp", a, p[a:] - window_means(t, p, cs, ref, self.filters["hp_s"], a))

    @Slot()
    def _filters_changed(self) -> None:
        f = self.settings.get_filters()
        if f == self.filters:
            return
        self.filters = f
        QtCore.QSettings().setValue("filters", f)
        # new windows over all samples; the running sums stay (vectorised: ~1 s for 10 M samples)
        for ch, st in ((1, self.store), (2, self.store2)):
            if self._filt_done[ch] > 0:
                self._fill_filters(st, ch, 0)

    def _update_diff(self) -> None:
        """Fill dp12 = p - p2 and pavg for the sensor 1 samples that sensor 2 already covers."""
        if self.store2.n < 2 or self._diff_done >= self.store.n:
            return
        t2 = self.store2.get("t")
        t1 = self.store.get("t", self._diff_done)
        k = int(np.searchsorted(t1, t2[-1], side="right"))
        if k == 0:
            return
        tt = t1[:k]
        j0 = max(int(np.searchsorted(t2, tt[0])) - 1, 0)
        xs, ys = t2[j0:], self.store2.get("p", j0)
        if len(xs) < 2:
            return
        p2 = np.interp(tt, xs, ys, left=np.nan, right=np.nan)
        idx = np.clip(np.searchsorted(xs, tt), 1, len(xs) - 1)
        p2[xs[idx] - xs[idx - 1] > DIFF_MAX_GAP_S] = np.nan
        p1 = self.store.get("p", self._diff_done, self._diff_done + k)
        d = p1 - p2 - self.p2_offset
        self.store.put("dp12", self._diff_done, d)
        self.store.put("pavg", self._diff_done, p1 - 0.5 * d)  # (p + p2 + offset) / 2
        self._diff_done += k

    @Slot(bool)
    def zero_offset(self, zero: bool) -> None:
        """Zero p - p2 now (median of the last 10 s), or go back to no offset."""
        if zero:
            st, nd = self.store, self._diff_done
            if nd == 0:
                self.statusBar().showMessage("No p − p2 yet: both sensors need to deliver data.", 4000)
                return
            a = st.index_at(float(st.get("t", nd - 1, nd)[0]) - 10.0)
            last = st.get("dp12", min(a, nd - 1), nd)
            if not np.isfinite(last).any():
                self.statusBar().showMessage("No p − p2 in the last 10 s.", 4000)
                return
            delta = float(np.nanmedian(last))
        else:
            delta = -self.p2_offset
        self.p2_offset += delta
        if abs(self.p2_offset) < 1e-9:
            self.p2_offset = 0.0
        QtCore.QSettings().setValue("p2_offset", self.p2_offset)
        if self._diff_done:
            self.store.put("dp12", 0, self.store.get("dp12", 0, self._diff_done) - delta)
            self.store.put("pavg", 0, self.store.get("pavg", 0, self._diff_done) + 0.5 * delta)
        self.settings.show_offset(self.p2_offset)
        self.statusBar().showMessage(
            f"p − p2 offset: {self.p2_offset:+.3f} Pa" if self.p2_offset else "p − p2 without offset", 4000
        )

    @Slot()
    def _update_titles(self) -> None:
        for plot in self.plots:
            title = plot_title(plot)
            label = plot._dock.label  # type: ignore[attr-defined]
            if label.text() != title:
                label.setText(title)
                label.setToolTip(title)

    def _tick(self) -> None:
        self.signals.update_plots.emit()
        self._update_titles()
        self.markers.sync(self.plots)
        n = self.store.n
        count = f"{n:,} samples"
        if self.store2.n:
            count += f" + {self.store2.n:,} (sensor 2)"
        self.lbCount.setText(count.replace(",", " "))
        self._show_gaps()
        p2 = d12 = None
        if self.store2.n:
            p2 = float(self.store2.get("p", -1)[0])
        if self._diff_done > 0:
            last = self.store.get("dp12", max(self._diff_done - 500, 0), self._diff_done)
            if np.isfinite(last).any():
                d12 = float(np.nanmedian(last))
        rate = jitter = sigma = p = dp = T = RH = None
        if n > 0:
            p = float(self.store.get("p", -1)[0])
            T = float(self.store.get("T", -1)[0])
            RH = float(self.store.get("RH", -1)[0])
        if n > 10:
            dt = self.store.get("dt", -min(n, 500))
            mean = mean_spacing(dt)
            if mean > 0:
                rate = 1e3 / mean
                jitter = float(np.nanstd(dt) * 1e3)
                m = int(min(n, max(10, 2 * rate)))  # last ~2 s
                t = self.store.get("t", -m)
                pp = self.store.get("p", -m)
                coef = np.polyfit(t - t[0], pp, 1)
                sigma = float(np.std(pp - np.polyval(coef, t - t[0]), ddof=2))
                m10 = int(min(n, 10 * rate))
                dp = p - float(np.median(self.store.get("p", -m10)))
        self.settings.measured(rate, jitter, sigma)
        self.readout.show_values(p, dp, T, rate, sigma, RH, p2, d12)

    def _show_gaps(self) -> None:
        for ch, st in ((1, self.store), (2, self.store2)):
            self.dropouts[ch].update(st)
        self.lbGaps.setText(summary(self.gaps[1] + self.gaps[2], list(self.dropouts.values())))
        tip = ("Lost lines: numbered by the board, but never arrived over USB or WiFi.\n"
               "Missed samples: never taken, because the sensor connection hung or the board was busy.\n"
               "They show as spikes in dt.")
        for ch, w in self.dropouts.items():
            if w.last:
                t, dt = w.last
                name = f"Sensor {ch}: " if self.store2.n else ""
                tip += (f"\n\n{name}{w.missed} missed in {w.gaps} gap{'s' * (w.gaps != 1)}, longest {w.longest:.1f} ms, "
                        f"last at {clock_text(self.timebase.midnight, t)} ({dt:.1f} ms)")
        self.lbGaps.setToolTip(tip)

    # ---- recording -----------------------------------------------------------------

    @Slot(dict)
    def _recording_changed(self, cfg: dict) -> None:
        QtCore.QSettings().setValue("recording", cfg)
        if cfg["enabled"] and not self.recorder.enabled:
            # Start with what comes from now on: what is in memory may be partly saved already.
            self.recorder.reset(self.store.n, self.store2.n)
        self.recorder.configure(cfg)
        self._record()

    @Slot()
    def _record(self) -> None:
        """Hand the new rows to the file writer; apply the memory limit."""
        self.recorder.write({1: self.store, 2: self.store2}, {1: self.info, 2: self.info2}, self.timebase.midnight)
        text, ok = self.recorder.status()
        self.settings.recording.show_status(text, ok)
        if not self.recorder.enabled:
            self.lbRec.setText("")
        elif ok:
            path = self.recorder.paths[1] or self.recorder.paths[2]
            self.lbRec.setText("Auto-save on" if path is None else f"Saving to {os.path.basename(path)}")
            self.lbRec.setStyleSheet("")
        else:
            self.lbRec.setText("Auto-save failed")
            self.lbRec.setStyleSheet(f"color: {theme.current['bad']};")
        self.lbRec.setToolTip(text)
        self._trim_memory()

    def _trim_memory(self) -> None:
        """Drop samples older than the 'In memory' limit; only what is on disk already."""
        keep_h = float(self.recorder.cfg.get("keep_h", 0) or 0)
        # only while recording live: an opened record is shown whole
        if not self.recorder.enabled or keep_h <= 0 or self.store.n == 0 or self.reader is None:
            return
        t_cut = float(self.store.get("t", -1)[0]) - keep_h * 3600
        k1 = min(self.store.index_at(t_cut), self.recorder.written[1])
        k2 = min(self.store2.index_at(t_cut), self.recorder.written[2]) if self.store2.n else 0
        if max(k1, k2) < max(50_000, self.store.n // 50):  # in steps, not every second
            return
        self.store.drop_front(k1)
        self.store2.drop_front(k2)
        self.recorder.shift(k1, k2)
        self._diff_done = max(self._diff_done - k1, 0)
        self._filt_done = {1: max(self._filt_done[1] - k1, 0), 2: max(self._filt_done[2] - k2, 0)}
        self._pub_done = {1: max(self._pub_done[1] - k1, 0), 2: max(self._pub_done[2] - k2, 0),
                          "d": max(self._pub_done["d"] - k1, 0)}
        self.dropouts[1].shift(k1)
        self.dropouts[2].shift(k2)
        self._on_trimmed(k1, k2)

    def _on_trimmed(self, k1: int, k2: int) -> None:
        """Hook for state that holds indices into the stores."""

    # ---- alarms --------------------------------------------------------------------

    @Slot(dict)
    def _alarms_changed(self, cfg: dict) -> None:
        QtCore.QSettings().setValue("alarms", cfg)
        self._update_leco_variables()
        self._check_alarms()

    def _alarm_conditions(self) -> dict[str, Optional[str]]:
        cfg = self.settings.alarms.get_config()
        live = self.reader is not None
        now = time.monotonic()
        cond: dict[str, Optional[str]] = {"pressure": None, "stopped1": None, "stopped2": None, "link": None, "pulse": None}
        if cfg["pressure"] and live and self.store.n:
            m = float(np.mean(self.store.get("p", self.store.start_of_last(1.0))))
            limit = lambda v: f"{v:,.0f}".replace(",", " ")  # noqa: E731
            if m < cfg["p_min"]:
                cond["pressure"] = f"Pressure {fmt_pa(m)} Pa below {limit(cfg['p_min'])} Pa"
            elif m > cfg["p_max"]:
                cond["pressure"] = f"Pressure {fmt_pa(m)} Pa above {limit(cfg['p_max'])} Pa"
        if cfg["stopped"]:
            if live and not self._link_lost and now - self._connected_at > STOPPED_S + 1:
                for ch, info in ((1, self.info), (2, self.info2)):
                    last = self._last_batch.get(ch)
                    rate = float(info.get("rate", 0) or 0)  # fixed rate: allow five sample intervals
                    limit = max(STOPPED_S, 5.0 / rate) if rate > 0 else STOPPED_S
                    if info.get("ok") == "1" and (last is None or now - last > limit):
                        cond[f"stopped{ch}"] = f"Sensor {ch} stopped sending data"
            if self._link_lost:
                cond["link"] = f"Connection to {self._link_lost} lost"
        if cfg["pulse"] and live and now < self._pulse_alarm[0]:
            cond["pulse"] = self._pulse_alarm[1]
        return cond

    @Slot()
    def _check_alarms(self) -> None:
        changes = self.alarm_monitor.update(self._alarm_conditions())
        t = float(self.store.get("t", -1)[0]) if self.store.n else None
        for c in changes:
            if t is not None:
                text = c["text"] if c["started"] else f"{c['text']}: cleared after {c['lasted']:.0f} s"
                self.add_event({"kind": "alarm", "t": t, "text": text})
            if c["started"] and self.settings.alarms.get_config()["sound"]:
                QtWidgets.QApplication.beep()
        on = self.alarm_monitor.on
        if on:
            self.lbAlarm.setText("ALARM: " + self.alarm_monitor.banner())
            self.lbAlarm.setStyleSheet(
                f"color: {theme.current['on_accent']}; background: {theme.current['bad']}; font-weight: 600;"
                " padding: 1px 8px; border-radius: 3px;"
            )
        self.lbAlarm.setVisible(on)

    # ---- events --------------------------------------------------------------------

    @Slot(dict)
    def _events_changed(self, s: dict) -> None:
        QtCore.QSettings().setValue("events", s)
        self.detector.threshold = float(s["threshold"])

    @Slot()
    def _detect(self) -> None:
        if not self.eventLog.get_settings()["detect"]:
            # keep the position current, so switching on does not report old pulses
            if self.store.n:
                self.detector.done_t = float(self.store.get("t", -1)[0])
                self.detector.open = None
            return
        try:
            found = self.detector.update(self.store, self.store2 if self.store2.n else None)
        except Exception as exc:  # never let the analysis disturb the recording
            log.exception("Event detection failed.", exc_info=exc)
            return
        for e in found:
            self.add_event(e)

    def add_event(self, e: dict, save: bool = True) -> None:
        """An entry for the log (pulse, note or alarm): table, plot marker, events file."""
        cfg = self.settings.alarms.get_config()
        if (e.get("kind") == "pulse" and cfg["pulse"] and self.reader is not None
                and abs(e.get("peak", 0.0)) >= cfg["pulse_pa"]):
            text = f"Pulse {e['peak']:+.1f} Pa at {clock_text(self.timebase.midnight, e['t'])}"
            self._pulse_alarm = (time.monotonic() + PULSE_SHOW_S, text)
        self.eventLog.add(e)
        self.markers.add(float(e["t"]), e.get("kind", "pulse"), e.get("text", "") if e.get("kind") == "note" else "")
        if save:
            self.recorder.add_events([e], self.timebase.midnight)

    @Slot()
    def add_note(self) -> None:
        """Note at the newest sample's time; the time is taken on the key press, not after typing."""
        if self.store.n == 0:
            self.statusBar().showMessage("No data yet: a note needs a time on the record.", 4000)
            return
        t = float(self.store.get("t", -1)[0])
        clock = clock_text(self.timebase.midnight, t)
        text, ok = QtWidgets.QInputDialog.getText(self, "Note", f"Note at {clock}:")
        text = text.strip()
        if ok and text:
            self.add_event({"kind": "note", "t": t, "text": text})
            self.statusBar().showMessage(f"Note at {clock}: {text}", 4000)

    @Slot(float)
    def show_time(self, t: float) -> None:
        """Zoom the time-axis plots to t (3 s before to 5 s after); 'A' in a plot returns to live."""
        for plot in self.plots:
            if plot.keys[0] in ("t", "t2"):
                vb = plot.plotWidget.getViewBox()
                vb.setAutoVisible(y=True)
                vb.setXRange(t - 3, t + 5, padding=0)
                vb.enableAutoRange(axis="y")

    # ---- data handling -----------------------------------------------------------

    # ---- LECO publishing --------------------------------------------------------

    @Slot(dict)
    def _leco_changed(self, cfg: dict) -> None:
        QtCore.QSettings().setValue("leco", cfg)
        self._update_leco_variables()
        if cfg["enabled"]:
            self._pub_done = {1: self.store.n, 2: self.store2.n, "d": self._diff_done}  # only new data
            self.leco.start(cfg)
            self._pub_timer.start(max(int(round(1000 / cfg["rate"])), 5))
        else:
            self._pub_timer.stop()
            self.leco.stop()

    def _update_leco_variables(self) -> None:
        humidity = self.readout.wanted("RH")
        self.settings.leco.show_variables(humidity, self.info2.get("ok") == "1", self._alarms_enabled())

    def _alarms_enabled(self) -> bool:
        cfg = self.settings.alarms.get_config()
        return bool(cfg["pressure"] or cfg["stopped"] or cfg["pulse"])

    @Slot()
    def _publish(self) -> None:
        """Send the statistics of the samples since the last message (see leco.py)."""
        if not self.leco.active:
            return
        data: dict[str, float] = {}

        def put(key: str, value) -> None:
            value = float(value)
            if math.isfinite(value):  # nothing for channels without data (e.g. RH of a BMP581)
                data[key] = value

        st, a, n = self.store, self._pub_done[1], self.store.n
        if n > a:
            p = st.get("p", a, n)
            pm = float(np.mean(p))
            put("p", pm)
            put("p_min", np.min(p))
            put("p_max", np.max(p))
            # same as the readout: against the median of the last 10 s
            put("dp", pm - float(np.median(st.get("p", st.start_of_last(10.0)))))
            put("T", np.mean(st.get("T", a, n)))
            rh = st.get("RH", a, n)
            if np.isfinite(rh).any():
                put("RH", np.nanmean(rh))
            self._pub_done[1] = n
        st2, a2, n2 = self.store2, self._pub_done[2], self.store2.n
        if n2 > a2:
            put("p2", np.mean(st2.get("p", a2, n2)))
            put("T2", np.mean(st2.get("T", a2, n2)))
            self._pub_done[2] = n2
        ad, nd = self._pub_done["d"], self._diff_done
        if nd > ad:
            d = st.get("dp12", ad, nd)
            if np.isfinite(d).any():
                put("dp12", np.nanmean(d))
                put("pavg", np.nanmean(st.get("pavg", ad, nd)))
            self._pub_done["d"] = nd
        if self._alarms_enabled():
            data["alarm"] = 1.0 if self.alarm_monitor.on else 0.0
        self.leco.publish(data)

    @Slot()
    def clear_data(self) -> None:
        self._record()  # what is not on disk yet
        self.recorder.reset()
        self.detector.reset()
        self.eventLog.clear()
        had = self.has_sensor2()
        self.store.clear()
        self.store2.clear()
        self.boards = {self.board[0]: self.board[1]} if self.reader is not None and self.board[0] else {}
        self._filt_done = {1: 0, 2: 0}
        self._refresh_keys(had)
        self._reset_stream_state()
        for plot in self.plots:
            plot.clear_plot()

    @Slot()
    def save_data(self) -> None:
        if self.store.n == 0:
            self.statusBar().showMessage("No samples yet. Connect to record some.", 4000)
            return
        if self._saver is not None and self._saver.is_alive():
            self.statusBar().showMessage("Still saving the last file.", 4000)
            return
        stamp = _dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        sensor = self.info.get("sensor", "BMP")
        tag = boards.file_tag(next(iter(self.boards.values()))) if len(self.boards) == 1 else ""
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save raw data", f"{stamp}_{sensor}{tag}.csv", "CSV (*.csv)"
        )
        if not path:
            return
        fmt = ["%.6f", "%.6f", "%.6f", "%.4f", "%.3f", "%d"]
        two = self.store2.n > 0
        midnight = self.timebase.midnight or utc_midnight(time.time())
        day = _dt.datetime.fromtimestamp(midnight, _dt.timezone.utc).strftime("%Y-%m-%d")
        time_line = f"t_s = seconds since midnight UTC of {day}\n"
        cols = "t_s,p_Pa,T_degC,RH_pct,dt_ms,seq"
        header = f"saved {stamp}\n" + " ".join(f"{k}={v}" for k, v in self.info.items()) + "\n"
        board_lines = "".join(f"{line}\n" for line in boards.header_lines(self.boards))
        header += board_lines
        # The columns as they are now (views; recording goes on meanwhile and is not included).
        jobs = []
        if two:
            header += "sensor2: " + " ".join(f"{k}={v}" for k, v in self.info2.items()) + "\n"
            if self.p2_offset:
                header += f"dp12 = p - p2 - {self.p2_offset:.4f} Pa (offset zeroed in the viewer)\n"
            jobs.append((path, header + time_line + cols + ",dp12_Pa", [self.store.get(k) for k in RAW_KEYS + ("dp12",)], fmt + ["%.6f"]))
            # Sensor 2 keeps its own sample times (same time axis as sensor 1).
            path2 = path[:-4] + "_sensor2.csv" if path.lower().endswith(".csv") else path + "_sensor2.csv"
            header2 = f"saved {stamp}\n" + " ".join(f"{k}={v}" for k, v in self.info2.items()) + "\n" + board_lines
            jobs.append((path2, header2 + time_line + cols, [self.store2.get(k) for k in RAW_KEYS], fmt))
        else:
            jobs.append((path, header + time_line + cols, [self.store.get(k) for k in RAW_KEYS], fmt))
        msg = f"Saved {self.store.n:,} samples to {path}"
        if two:
            msg += f" and {self.store2.n:,} of sensor 2 to {path2}"
        if self.eventLog.events:
            stem = path[:-4] if path.lower().endswith(".csv") else path
            try:
                write_events(stem + "_events.csv", sorted(self.eventLog.events, key=lambda e: e["t"]), midnight)
                msg += f", {len(self.eventLog.events)} events to {os.path.basename(stem)}_events.csv"
            except OSError as exc:
                msg += f" (events file failed: {exc})"
        self._save_total = sum(len(c[0]) for _, _, c, _ in jobs)
        self._save_done = 0
        self._save_result: Optional[str] = None
        self._save_msg = msg
        # Writing millions of lines takes a while (about 1.5 s per million): do it in the background.
        self._saver = threading.Thread(target=self._write_csvs, args=(jobs,), daemon=True)
        self._saver.start()
        self.actionSave.setEnabled(False)
        self._save_timer.start()

    # ---- opening recordings --------------------------------------------------------

    @Slot()
    def open_files(self) -> None:
        if self.reader is not None:
            self.statusBar().showMessage("Disconnect first: opening a recording replaces the data in the viewer.", 5000)
            return
        unsaved = self.store.n - (self.recorder.written[1] if self.recorder.enabled else 0)
        if unsaved > 0 and QtWidgets.QMessageBox.question(
            self, "Open recording",
            f"{unsaved:,} samples in the viewer are not saved. Discard them?".replace(",", " "),
        ) != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        folder = QtCore.QSettings().value("open_folder", "", str) or self.recorder.folder
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "Open recordings", folder, "Recordings (*.csv *.csv.gz);;All files (*)"
        )
        if not paths:
            return
        QtCore.QSettings().setValue("open_folder", os.path.dirname(paths[0]))
        self.load_files(paths)

    def load_files(self, paths: list[str]) -> None:
        """Read in a worker thread (pandas: ~1 s per million lines), then show (_show_loaded)."""
        self.actionOpen.setEnabled(False)
        self.actionConnect.setEnabled(False)
        self.lbStatus.setText(f"Opening {len(paths)} file{'s' * (len(paths) > 1)}…")

        def work() -> None:
            try:
                self._loaded.emit(read_records(paths))
            except Exception as exc:  # shown in the status bar
                self._loaded.emit(exc)

        threading.Thread(target=work, daemon=True).start()

    @Slot(object)
    def _show_loaded(self, rec: Any) -> None:
        self.actionOpen.setEnabled(True)
        self.actionConnect.setEnabled(True)
        if isinstance(rec, Exception) or rec["cols1"] is None:
            msg = f"Opening failed: {rec}" if isinstance(rec, Exception) else "No sensor 1 data in these files."
            self.lbStatus.setText(msg)
            return
        self.clear_data()
        had = self.has_sensor2()
        self.store.extend(rec["cols1"])
        if rec["cols2"] is not None:
            self.store2.extend(rec["cols2"])
        self.info = dict(rec["info1"])
        self.info2 = dict(rec["info2"]) if rec["cols2"] is not None else {"sensor": "off"}
        known = boards.names()
        self.boards = {i: n or known.get(i, "") for i, n in rec["boards"].items()}
        self.board = self.recorder.board = ("", "")  # none connected
        self.settings.show_boards(self.boards, "Not named" if self.boards else "Not in the recording")
        ends = [float(st.get("t", -1)[0]) for st in (self.store, self.store2) if st.n]
        self.timebase = TimeBase(max(ends), rec["midnight"])  # a later connect continues after it
        self._reset_stream_state()
        for ch, st in ((1, self.store), (2, self.store2)):  # check the whole record
            self.dropouts[ch].reset()
            self.dropouts[ch].update(st)
            self.gaps[ch] = self.dropouts[ch].lost
        self.recorder.reset(self.store.n, self.store2.n)  # on disk already
        self._diff_done = 0
        self._update_diff()
        self._pub_done = {1: self.store.n, 2: self.store2.n, "d": self._diff_done}
        self._update_filters(1)
        self._update_filters(2)
        self.detector.reset()  # works through the record in steps (pulses appear over a few seconds)
        for path in rec["events"]:  # notes and alarms come from the file; pulses are detected again
            try:
                for e in read_events(path):
                    if e.get("kind") in ("note", "alarm"):
                        self.add_event(e, save=False)
            except (OSError, ValueError, KeyError) as exc:
                log.warning("Events file %s: %s", path, exc)
        self._refresh_keys(had)
        for plot in self.plots:
            plot.updateKeys()
            plot.plotWidget.getViewBox().enableAutoRange()
        self.readout.want("p2", rec["cols2"] is not None)
        self.readout.want("d12", rec["cols2"] is not None)
        names = ", ".join(os.path.basename(p) for p in rec["files"][:3]) + (" …" if len(rec["files"]) > 3 else "")
        self.readout.lbSensor.setText(f"Recording: {names}")
        span = float(self.store.get("t", -1)[0]) - float(self.store.get("t", 0, 1)[0])
        dur = f"{span:.0f} s" if span < 120 else (f"{span / 60:.0f} min" if span < 7200 else f"{span / 3600:.1f} h")
        nf = len(rec["files"])
        where = boards.label(self.boards.values())
        self.lbStatus.setText(
            f"Showing {self.store.n:,} samples ({dur}) from {nf} file{'s' * (nf > 1)}".replace(",", " ")
            + (f" · {where}" if where else "")
        )

    def _write_csvs(self, jobs: list) -> None:
        """Worker thread: write the CSV files in chunks (no big temporary copy)."""
        try:
            for path, header, columns, fmt in jobs:
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write("".join(f"# {line}\n" for line in header.split("\n")))
                    n = len(columns[0])
                    for a in range(0, n, 100_000):
                        np.savetxt(f, np.column_stack([c[a : a + 100_000] for c in columns]), delimiter=",", fmt=fmt)
                        self._save_done += min(100_000, n - a)
            self._save_result = self._save_msg
        except Exception as exc:  # reported by _save_progress
            self._save_result = f"Saving failed: {exc}"

    @Slot()
    def _save_progress(self) -> None:
        if self._saver is not None and self._saver.is_alive():
            pct = 100 * self._save_done / max(self._save_total, 1)
            self.statusBar().showMessage(f"Saving… {pct:.0f} %")
            return
        self._save_timer.stop()
        self.actionSave.setEnabled(True)
        self.statusBar().showMessage(self._save_result or "", 6000)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._stop_reader()
        if self._saver is not None and self._saver.is_alive():
            self.statusBar().showMessage("Finishing the CSV file…")
            QtWidgets.QApplication.processEvents()
            self._saver.join()  # a half-written file would be worse than waiting
        self._rec_timer.stop()
        QtWidgets.QApplication.processEvents()  # the reader's last batch is still in the queue
        self._record()
        self.statusBar().showMessage("Closing the recording files…")
        QtWidgets.QApplication.processEvents()
        self.recorder.close()
        self._store_plots()
        QtCore.QSettings().setValue("sensor_settings", self.settings.get_settings())
        self._pub_timer.stop()
        self.leco.stop(quiet=True)
        QtCore.QSettings().setValue("window_state", self.saveState())
        self.signals.closing.emit()
        event.accept()


APP_NAME = "Isobar Logger"
ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")


def app_icon() -> QtGui.QIcon:
    """The app icon (icons/make_icon.py): the .ico holds hand-tuned small sizes, the SVG the rest."""
    ico = QtGui.QIcon(os.path.join(ICON_DIR, "app.ico"))
    svg = os.path.join(ICON_DIR, "app.svg")
    for size in (512, 1024):
        ico.addFile(svg, QtCore.QSize(size, size))
    return ico


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", help="serial port or network address to connect to on start")
    parser.add_argument("--simulate", action="store_true", help="use emulated sensors")
    parser.add_argument("--theme", choices=("dark", "light"), help="override the saved theme")
    args = parser.parse_args(argv)

    if sys.platform == "win32":
        # Own taskbar identity, so Windows shows this app's icon instead of Python's.
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("IsobarLogger.Viewer")
        except Exception:
            pass
    QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(
        QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QtWidgets.QApplication(sys.argv[:1])
    app.setOrganizationName(APP_NAME)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(app_icon())
    theme.load_fonts()
    theme.apply(app, args.theme or QtCore.QSettings().value("theme", "dark", str))
    win = MainWindow(port=args.port, simulate=args.simulate)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())