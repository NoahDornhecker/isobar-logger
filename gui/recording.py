"""
Crash-safe recording: every sample goes to disk while it is recorded.

The viewer hands the new rows to an AutoSaver about once a second; a worker thread
appends them to CSV files and flushes them, so a crash, a power cut or a full memory
loses at most the last second or two. The files have the same format as "Save CSV"
(one file per sensor, '#' header lines, then t_s,p_Pa,T_degC,RH_pct,dt_ms,seq), so
analyze_doors.py and the viewer's "Open" read them directly. p - p2 is not written: it
follows from the two files (the viewer recomputes it when opening them).

A new file starts
  - every hour, 6 hours or day (aligned to UTC, like the time axis),
  - when the sensor settings or the board change (the header describes them),
  - when the data is cleared.
Finished files can be compressed to .csv.gz (about 4x smaller; pandas reads them as they
are). The file being written is always plain CSV, so it is readable after a crash.

Disk use: about 55 bytes per sample, i.e. 2.4 GB per day at 500 Sa/s (0.6 GB compressed).
"""

from __future__ import annotations

import datetime as _dt
import gzip
import io
import os
import queue
import shutil
import threading
import time
from typing import Any, Optional

import numpy as np
from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal

import boards
import theme

COLUMNS = "t_s,p_Pa,T_degC,RH_pct,dt_ms,seq"
FORMAT = ["%.6f", "%.6f", "%.6f", "%.4f", "%.3f", "%d"]
FILE_KEYS = ("t", "p", "T", "RH", "dt", "seq")
COMPRESS_ON_EXIT_MAX = 300e6  # bytes; larger files are left plain when the app closes (compressing would take long)


def default_folder() -> str:
    docs = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.StandardLocation.DocumentsLocation)
    return os.path.join(docs or os.path.expanduser("~"), "Isobar logs")


DEFAULT_RECORDING: dict[str, Any] = {
    "enabled": True,
    "folder": "",  # empty: default_folder()
    "every_h": 1,  # new file every 1, 6 or 24 h
    "compress": True,
    "keep_h": 0,  # samples kept in memory: 0 = all, else the last keep_h hours
}


def time_line(midnight: float) -> str:
    day = _dt.datetime.fromtimestamp(midnight, _dt.timezone.utc).strftime("%Y-%m-%d")
    return f"t_s = seconds since midnight UTC of {day}"


def header_text(stamp: str, info: dict[str, str], midnight: float, extra: tuple[str, ...] = ()) -> str:
    lines = [f"saved {stamp}", " ".join(f"{k}={v}" for k, v in info.items()), *extra, time_line(midnight), COLUMNS]
    return "".join(f"# {line}\n" for line in lines)


def compress_file(path: str) -> str:
    """path -> path.gz (the plain file is removed once the copy is complete)."""
    tmp = path + ".gz.part"
    with open(path, "rb") as src, gzip.open(tmp, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    os.replace(tmp, path + ".gz")
    os.remove(path)
    return path + ".gz"


# ------------------------------------------------------------------------ reading


def strip_ext(path: str) -> str:
    """'x.csv.gz' / 'x.csv' -> 'x'."""
    for ext in (".csv.gz", ".csv"):
        if path.lower().endswith(ext):
            return path[: -len(ext)]
    return path


def companion(path: str, suffix: str) -> Optional[str]:
    """<stem><suffix>.csv or .csv.gz next to a sensor 1 file, if it exists."""
    stem = strip_ext(path)
    for ext in (".csv", ".csv.gz"):
        p = stem + suffix + ext
        if os.path.exists(p):
            return p
    return None


def read_record(path: str) -> dict[str, Any]:
    """One file written by Save CSV or the auto-save: header info, midnight (epoch s) and columns.

    Tolerates a truncated last line (a file that was being written during a crash). Older
    files without a time line count t from their start; "midnight" is then set so that the
    last sample falls on the save time, which gives the right clock times."""
    import pandas as pd

    info: dict[str, str] = {}
    from_boards: dict[str, str] = {}
    midnight: Optional[float] = None
    saved: Optional[_dt.datetime] = None
    opener = gzip.open if path.lower().endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        for line in f:
            if not line.startswith("#"):
                break
            body = line[1:].strip()
            if body.startswith("saved "):
                try:
                    saved = _dt.datetime.strptime(body.split()[1], "%Y-%m-%d_%H%M%S")
                except (IndexError, ValueError):
                    pass
            elif body.startswith("t_s = seconds since midnight UTC of "):
                day = _dt.datetime.strptime(body.split()[-1], "%Y-%m-%d").replace(tzinfo=_dt.timezone.utc)
                midnight = day.timestamp()
            elif body.startswith("t_s = seconds since local midnight of "):
                midnight = _dt.datetime.strptime(body.split()[-1], "%Y-%m-%d").timestamp()
            elif body.startswith("board_id="):
                b = boards.parse_line(body)
                if b:
                    from_boards[b[0]] = b[1]
            elif "sensor=" in body and not info and not body.startswith("sensor2:"):
                info = dict(kv.split("=", 1) for kv in body.split() if "=" in kv)
    d = pd.read_csv(path, comment="#", header=None, usecols=range(6), names=list(FILE_KEYS),
                    on_bad_lines="skip", dtype=np.float64, engine="c")
    if not path.lower().endswith(".gz") and len(d):  # compressed files are complete by construction
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                d = d.iloc[:-1]  # torn last line: the file was being written when the app stopped
    d = d.dropna(subset=["t", "p", "seq"])
    if midnight is None:  # old file: t counts from 0; its last sample was saved at "saved"
        stamp = saved.timestamp() if saved else time.time()
        midnight = stamp - (float(d["t"].iloc[-1]) if len(d) else 0.0)
    return {"path": path, "info": info, "boards": from_boards, "midnight": midnight,
            "cols": {k: d[k].to_numpy() for k in FILE_KEYS}}


def read_records(paths: list[str]) -> dict[str, Any]:
    """Several files of one record (e.g. hourly auto-save files) for both sensors, on the time
    axis of the earliest file; sensor 2 and events files next to them are found automatically."""
    s1, s2, ev = [], [], []
    for p in paths:
        stem = strip_ext(p)
        if stem.endswith("_events"):
            continue
        if stem.endswith("_sensor2"):
            if p not in s2:
                s2.append(p)
            continue
        s1.append(p)
        c2 = companion(p, "_sensor2")
        if c2 and c2 not in s2:
            s2.append(c2)
        e = companion(p, "_events")
        if e and e not in ev:
            ev.append(e)
    recs1 = [read_record(p) for p in s1]
    recs2 = [read_record(p) for p in s2]
    every = recs1 + recs2
    if not every:
        raise ValueError("no data files selected")
    midnight = min(r["midnight"] for r in every)

    def join(recs: list[dict]) -> Optional[dict[str, np.ndarray]]:
        recs = [r for r in recs if len(r["cols"]["t"])]
        if not recs:
            return None
        for r in recs:
            r["cols"]["t"] = r["cols"]["t"] + (r["midnight"] - midnight)
        recs.sort(key=lambda r: r["cols"]["t"][0])
        cols = {k: np.concatenate([r["cols"][k] for r in recs]) for k in FILE_KEYS}
        order = np.argsort(cols["t"], kind="stable")  # overlapping files (e.g. the same data twice)
        cols = {k: v[order] for k, v in cols.items()}
        keep = np.concatenate([[True], np.diff(cols["t"]) > 0])
        return {k: v[keep] for k, v in cols.items()}

    return {
        "midnight": midnight,
        "cols1": join(recs1),
        "cols2": join(recs2),
        "info1": recs1[-1]["info"] if recs1 else {},
        "info2": recs2[-1]["info"] if recs2 else {"sensor": "off"},
        "boards": {i: n for r in every for i, n in r["boards"].items()},
        "files": s1 + s2,
        "events": ev,
    }


class _Writer(threading.Thread):
    """Appends rows to files; opens, closes and compresses them. All file I/O happens here."""

    FSYNC_S = 10.0

    def __init__(self) -> None:
        super().__init__(daemon=True, name="autosave")
        self.jobs: "queue.Queue[tuple]" = queue.Queue()
        self.files: dict[str, Any] = {}
        self.error: Optional[str] = None
        self.bytes: dict[str, int] = {}
        self._last_sync = time.monotonic()

    def run(self) -> None:
        while True:
            job = self.jobs.get()
            if job[0] == "quit":
                for path in list(self.files):
                    self._close(path, job[1])
                self.jobs.task_done()
                return
            try:
                getattr(self, "_" + job[0])(*job[1:])
                self.error = None
            except Exception as exc:  # shown by the GUI; recording in memory goes on
                self.error = f"{type(exc).__name__}: {exc}"
            finally:
                self.jobs.task_done()
            if time.monotonic() - self._last_sync > self.FSYNC_S:
                self._last_sync = time.monotonic()
                for f in self.files.values():
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass

    def _open(self, path: str, header: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        f = open(path, "a", encoding="utf-8", newline="")
        f.write(header)
        f.flush()
        self.files[path] = f
        self.bytes[path] = f.tell()

    def _rows(self, path: str, data: np.ndarray) -> None:
        f = self.files[path]
        buf = io.StringIO()
        np.savetxt(buf, data, delimiter=",", fmt=FORMAT)
        f.write(buf.getvalue())
        f.flush()
        self.bytes[path] = f.tell()

    def _events(self, path: str, events: list, midnight: Optional[float]) -> None:
        from events import write_events

        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_events(path, events, midnight, append=True)

    def _close(self, path: str, compress: bool) -> None:
        f = self.files.pop(path, None)
        if f is None:
            return
        f.close()
        self.bytes.pop(path, None)
        if compress:
            compress_file(path)

    def _finish(self, path: str, compress: bool, max_size: float) -> None:
        """Close at exit: compress only files that are quick to compress."""
        self._close(path, compress and self.bytes.get(path, 0) <= max_size)


class AutoSaver(QtCore.QObject):
    """Writes the samples of both stores to rolling CSV files (see the module docstring).

    `written` holds how many samples of each store are on disk (or were loaded from disk
    and need no saving); the viewer shifts it when it drops old samples from memory.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.cfg: dict[str, Any] = dict(DEFAULT_RECORDING)
        self.written = {1: 0, 2: 0}
        self.paths: dict[int, Optional[str]] = {1: None, 2: None}
        self._stem: Optional[str] = None
        self._period: Optional[int] = None
        self._info_key: Optional[tuple] = None
        self._sensor = "BMP"
        self.board = ("", "")  # ID and name of the board the samples come from
        self._writer = _Writer()
        self._writer.start()

    # ---- configuration -------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self.cfg["enabled"])

    @property
    def folder(self) -> str:
        return self.cfg["folder"] or default_folder()

    def configure(self, cfg: dict[str, Any]) -> None:
        cfg = {**DEFAULT_RECORDING, **cfg}
        restart = any(cfg[k] != self.cfg[k] for k in ("enabled", "folder", "every_h"))
        self.cfg = cfg
        if restart:
            self.rotate()

    # ---- bookkeeping ---------------------------------------------------------

    def rotate(self) -> None:
        """Finish the current files; the next rows start new ones."""
        for ch in (1, 2):
            if self.paths[ch]:
                self._writer.jobs.put(("close", self.paths[ch], bool(self.cfg["compress"])))
            self.paths[ch] = None
        self._stem = None

    def reset(self, n1: int = 0, n2: int = 0) -> None:
        """New data in the stores (cleared or loaded): finish the files, nothing of it is to be saved."""
        self.rotate()
        self.written = {1: n1, 2: n2}

    def shift(self, k1: int, k2: int) -> None:
        """The stores dropped their first k1 / k2 samples."""
        self.written[1] = max(self.written[1] - k1, 0)
        self.written[2] = max(self.written[2] - k2, 0)

    # ---- writing -------------------------------------------------------------

    def _path(self, ch: int, sensor: str, reserve: bool = False) -> str:
        suffix = ".csv" if ch == 1 else "_sensor2.csv"
        if self._stem is None:
            stamp = _dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
            base = os.path.join(self.folder, f"{stamp}_{sensor}{boards.file_tag(self.board[1])}")
            self._stem = self._free_stem(base, suffix) if reserve else base
        return self._stem + suffix

    @staticmethod
    def _free_stem(base: str, suffix: str) -> str:
        """`base`, or base-2, base-3, ... if it is in use: two viewers that record one board each
        start their hourly files in the same second. Creating the file claims the name."""
        for i in range(1, 100):
            stem = base if i == 1 else f"{base}-{i}"
            try:
                os.makedirs(os.path.dirname(stem), exist_ok=True)
                os.close(os.open(stem + suffix, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            except FileExistsError:
                continue
            except OSError:  # the writer runs into it too and reports it
                return base
            if not os.path.exists(stem + suffix + ".gz"):
                return stem
            os.remove(stem + suffix)  # a finished, compressed file has this name
        return base

    def write(self, stores: dict[int, Any], infos: dict[int, dict[str, str]], midnight: Optional[float]) -> None:
        """Hand the rows recorded since the last call to the writer (call about once a second)."""
        if not self.enabled or midnight is None:
            return
        period = int(time.time() // (3600 * max(float(self.cfg["every_h"]), 0.01)))
        info_key = (self.board, *(tuple(sorted(infos[ch].items())) for ch in (1, 2)))
        if self._stem is not None and (period != self._period or info_key != self._info_key):
            self.rotate()
        self._period, self._info_key = period, info_key
        sensor = infos[1].get("sensor", "BMP") if infos[1].get("ok") == "1" else "BMP"
        self._sensor = sensor
        for ch in (1, 2):
            st, a = stores[ch], self.written[ch]
            if st.n <= a:
                continue
            path = self.paths[ch]
            if path is None:
                path = self.paths[ch] = self._path(ch, sensor, reserve=True)
                stamp = os.path.basename(self._stem)[:17]
                extra = ("sensor 2",) if ch == 2 else ()
                if self.board[0]:
                    extra += (boards.header_line(*self.board),)
                self._writer.jobs.put(("open", path, header_text(stamp, infos[ch], midnight, extra)))
            data = np.column_stack([st.get(k, a, st.n) for k in FILE_KEYS])  # a copy: safe to hand over
            self._writer.jobs.put(("rows", path, data))
            self.written[ch] = st.n

    def add_events(self, events: list, midnight: Optional[float]) -> None:
        """Append events (pulses, notes, alarms) to <current file>_events.csv."""
        if not self.enabled or not events:
            return
        self._path(1, self._sensor)  # makes sure there is a current file name
        self._writer.jobs.put(("events", self._stem + "_events.csv", list(events), midnight))

    # ---- state for the GUI ---------------------------------------------------

    def status(self) -> tuple[str, bool]:
        if not self.enabled:
            return "Off. Use “Save CSV” to keep the data.", True
        if self._writer.error:
            return f"Writing failed: {self._writer.error}", False
        path = self.paths[1] or self.paths[2]
        if path is None:
            return f"Waiting for data. Files go to {self.folder}", True
        size = sum(self._writer.bytes.get(p, 0) for p in self.paths.values() if p)
        return f"Writing {os.path.basename(path)} ({size / 1e6:.1f} MB) in {os.path.dirname(path)}", True

    def wait(self) -> None:
        """Until everything handed over is written."""
        self._writer.jobs.join()

    def close(self) -> None:
        """Flush and close the files (compressing the small ones); waits for the writer."""
        for ch in (1, 2):
            if self.paths[ch]:
                self._writer.jobs.put(("finish", self.paths[ch], bool(self.cfg["compress"]), COMPRESS_ON_EXIT_MAX))
            self.paths[ch] = None
        self._writer.jobs.put(("quit", False))
        self._writer.join(timeout=120)


class RecordingSettings(QtWidgets.QWidget):
    """Settings section: automatic saving and how much stays in memory."""

    changed = Signal(dict)

    KEEP = ((0, "Everything"), (1, "Last hour"), (6, "Last 6 hours"), (24, "Last 24 hours"))
    EVERY = ((1, "Every hour"), (6, "Every 6 hours"), (24, "Every day"))

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.chkEnabled = QtWidgets.QCheckBox("Save all samples automatically")
        self.chkEnabled.setToolTip(
            "Write every sample to disk while it is recorded (crash-safe: at most the last second is lost)."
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
        self.chkCompress = QtWidgets.QCheckBox("Compress finished files (.csv.gz)")
        self.chkCompress.setToolTip("About 4x smaller. The file being written stays plain CSV.")
        self.cbKeep = QtWidgets.QComboBox()
        for h, text in self.KEEP:
            self.cbKeep.addItem(text, h)
        self.cbKeep.setToolTip(
            "Older samples leave the memory and the plots, but stay in the files. "
            "Only while saving automatically, so nothing is lost. Lets the viewer run for weeks."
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
        f.addRow(self.chkCompress)
        f.addRow("In memory", self.cbKeep)
        f.addRow(self.lbStatus)

        self.set_config(DEFAULT_RECORDING)
        self.chkEnabled.toggled.connect(self._emit)
        self.chkCompress.toggled.connect(self._emit)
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
            "compress": self.chkCompress.isChecked(),
            "keep_h": self.cbKeep.currentData() or 0,
        }

    def set_config(self, cfg: dict[str, Any]) -> None:
        cfg = {**DEFAULT_RECORDING, **(cfg or {})}
        widgets = (self.chkEnabled, self.leFolder, self.cbEvery, self.chkCompress, self.cbKeep)
        for w in widgets:
            w.blockSignals(True)
        self.chkEnabled.setChecked(bool(cfg["enabled"]))
        self.leFolder.setText(str(cfg["folder"]))
        self.cbEvery.setCurrentIndex(max(self.cbEvery.findData(int(cfg["every_h"])), 0))
        self.chkCompress.setChecked(bool(cfg["compress"]))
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
        for w in (self.leFolder, self.pbFolder, self.cbEvery, self.chkCompress, self.cbKeep):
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
