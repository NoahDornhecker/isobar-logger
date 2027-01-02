"""
Crash-safe recording: every sample goes to disk while it is recorded.

The viewer hands the new rows to an AutoSaver about once a second; a worker thread
appends them to CSV files and syncs them every second, so a crash or a full memory loses at
most about a second, a power cut about two. The files have the same format as "Save CSV"
(one file per sensor, '#' header lines, then t_s,p_Pa,T_degC,RH_pct,dt_ms,seq), so
the viewer's "Open" reads them directly. p - p2 is not written: it
follows from the two files (the viewer recomputes it when opening them).

A new file starts
  - every hour, 6 hours or day (aligned to UTC, like the time axis),
  - when the sensor settings or the board change (the header describes them),
  - when the data is cleared,
  - after a write error (drive unplugged, network folder offline, disk full). The samples stay in
    memory until they are on disk, so the new file starts with everything that is missing.
Finished files can be compressed to .csv.gz (about 4x smaller; pandas reads them as they
are) or converted to Parquet (about 6x smaller, and read much faster; needs pyarrow, see
parquet.py). The file being written is always plain CSV, so it is readable after a crash.

Disk use: about 55 bytes per sample, i.e. 2.4 GB per day at 500 Sa/s (0.6 GB compressed,
0.4 GB as Parquet).

No Qt in here: the recorder without a window uses it as well. The settings section is in
recording_settings.py.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import errno
import gzip
import io
import logging
import math
import os
import queue
import shutil
import sys
import threading
import time
from typing import Any, Callable, Optional

import numpy as np

import boards
import clocksync
import correction
import parquet
from pulses import events_text, read_events
from version import APP_VERSION

log = logging.getLogger(__name__)

COLUMNS = "t_s,p_Pa,T_degC,RH_pct,dt_ms,seq"
FORMAT = ["%.6f", "%.6f", "%.6f", "%.4f", "%.3f", "%d"]
FILE_KEYS = ("t", "p", "T", "RH", "dt", "seq")
COMPRESS_ON_EXIT_MAX = 300e6  # bytes; larger files are left plain when the app closes (compressing would take long)
RETRY_S = 5.0  # after a failed write: try again this often, with new files
PIECE = 250_000  # samples per job for the writer
IN_FLIGHT = 2_000_000  # samples per sensor that wait for the writer at most (48 bytes each)
EVENTS = 0  # the events file, next to sensors 1 and 2


def documents() -> str:
    """The user's documents folder."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        import ctypes  # it may have been moved, e.g. to OneDrive
        import uuid

        path = ctypes.c_wchar_p()
        known = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7").bytes_le)
        try:
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(known), 0, None, ctypes.byref(path)) == 0:
                return str(path.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(path)
    elif sys.platform != "darwin":
        config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
        with contextlib.suppress(OSError), open(os.path.join(config, "user-dirs.dirs"), encoding="utf-8") as f:
            for line in f:
                name, _, value = line.strip().partition("=")
                if name == "XDG_DOCUMENTS_DIR":
                    return value.strip('"').replace("$HOME", home)
    return os.path.join(home, "Documents")


def default_folder() -> str:
    return os.path.join(documents(), "Isobar logs")


DEFAULT_RECORDING: dict[str, Any] = {
    "enabled": True,
    "folder": "",  # empty: default_folder()
    "every_h": 1,  # new file every 1, 6 or 24 h
    "compress": True,  # finished files to .csv.gz ...
    "parquet": False,  # ... or to .parquet instead
    "keep_h": 0,  # samples kept in memory: 0 = all, else the last keep_h hours
    "pc_clock": False,  # opened recordings: move the times to the computer's clock (clocksync.py)
}


def time_line(midnight: float) -> str:
    day = _dt.datetime.fromtimestamp(midnight, _dt.timezone.utc).strftime("%Y-%m-%d")
    return f"t_s = seconds since midnight UTC of {day}"


def header_text(stamp: str, info: dict[str, str], midnight: float, extra: tuple[str, ...] = ()) -> str:
    lines = [f"saved {stamp}", " ".join(f"{k}={v}" for k, v in info.items()), *extra,
             f"viewer={APP_VERSION}", time_line(midnight), COLUMNS]
    return "".join(f"# {line}\n" for line in lines)


def compress_file(path: str) -> str:
    """path -> path.gz (the plain file is removed once the copy is complete and on the disk)."""
    tmp = path + ".gz.part"
    try:
        with open(path, "rb") as src, open(tmp, "wb") as out:
            with gzip.GzipFile(os.path.basename(path), "wb", compresslevel=6, fileobj=out) as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            out.flush()
            _fsync(out.fileno())  # else a power cut could take both: the copy may be in the system's cache only
    except BaseException:  # disk full: the part would take the space that the next rows need
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    os.replace(tmp, path + ".gz")
    os.remove(path)
    return path + ".gz"


# ------------------------------------------------------------------------ reading

FILE_TYPES = (".csv.gz", ".csv", ".parquet")


def strip_ext(path: str) -> str:
    """'x.csv.gz' / 'x.csv' / 'x.parquet' -> 'x'."""
    for ext in FILE_TYPES:
        if path.lower().endswith(ext):
            return path[: -len(ext)]
    return path


def companion(path: str, suffix: str) -> Optional[str]:
    """<stem><suffix>.csv, .csv.gz or .parquet next to a sensor 1 file, if it exists."""
    stem = strip_ext(path)
    for ext in (".csv", ".csv.gz", ".parquet"):
        p = stem + suffix + ext
        if os.path.exists(p):
            return p
    return None


def read_record(path: str) -> dict[str, Any]:
    """One file written by Save CSV or the auto-save: header info, midnight (epoch s) and columns.

    Tolerates a truncated last line (a file that was being written during a crash). Older
    files without a time line count t from their start; "midnight" is then set so that the
    last sample falls on the save time, which gives the right clock times."""
    if path.lower().endswith(".parquet"):
        header, cols = parquet.read(path)
        rec = _parse_header(header)
        return _with_midnight({**rec, "path": path, "cols": dict(zip(FILE_KEYS, cols))})
    import pandas as pd

    opener = gzip.open if path.lower().endswith(".gz") else open
    header = []
    with opener(path, "rt", encoding="utf-8") as f:
        for line in f:
            if not line.startswith("#"):
                break
            header.append(line[1:].strip())
    d = pd.read_csv(path, comment="#", header=None, usecols=range(6), names=list(FILE_KEYS),
                    on_bad_lines="skip", dtype=np.float64, engine="c")
    if not path.lower().endswith(".gz") and len(d):  # compressed files are complete by construction
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                d = d.iloc[:-1]  # torn last line: the file was being written when the app stopped
    d = d.dropna(subset=["t", "p", "seq"])
    return _with_midnight({**_parse_header(header), "path": path, "cols": {k: d[k].to_numpy() for k in FILE_KEYS}})


def _parse_header(lines: list[str]) -> dict[str, Any]:
    """What the '#' lines say (without the '#')."""
    rec: dict[str, Any] = {"info": {}, "boards": {}, "midnight": None, "saved": None, "correction": None}
    for body in lines:
        if body.startswith("saved "):
            with contextlib.suppress(IndexError, ValueError):
                rec["saved"] = _dt.datetime.strptime(body.split()[1], "%Y-%m-%d_%H%M%S")
        elif body.startswith("t_s = seconds since midnight UTC of "):
            day = _dt.datetime.strptime(body.split()[-1], "%Y-%m-%d").replace(tzinfo=_dt.timezone.utc)
            rec["midnight"] = day.timestamp()
        elif body.startswith("t_s = seconds since local midnight of "):
            rec["midnight"] = _dt.datetime.strptime(body.split()[-1], "%Y-%m-%d").timestamp()
        elif body.startswith("board_id="):
            b = boards.parse_line(body)
            if b:
                rec["boards"][b[0]] = b[1]
        elif body.startswith("correction "):
            rec["correction"] = correction.parse_line(body)
        elif "sensor=" in body and not rec["info"] and not body.startswith("sensor2:"):
            rec["info"] = dict(kv.split("=", 1) for kv in body.split() if "=" in kv)
    return rec


def _with_midnight(rec: dict[str, Any]) -> dict[str, Any]:
    saved = rec.pop("saved")
    if rec["midnight"] is None:  # old file: t counts from 0; its last sample was saved at "saved"
        t = rec["cols"]["t"]
        rec["midnight"] = (saved.timestamp() if saved else time.time()) - (float(t[-1]) if len(t) else 0.0)
    return rec


def read_records(paths: list[str]) -> dict[str, Any]:
    """Several files of one record (e.g. hourly auto-save files) for both sensors, on the time
    axis of the earliest file; sensor 2 and events files next to them are found automatically.
    "events": events files as (path, seconds to add to their times): like the samples, they count from
    the midnight of their own recording. "clock": comparisons of the clocks found in them (clocksync.py)."""
    s1, s2 = [], []
    ev: dict[str, str] = {}  # events file -> sensor 1 file it belongs to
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
        if e:
            ev[e] = p
    recs1 = [read_record(p) for p in s1]
    recs2 = [read_record(p) for p in s2]
    every = recs1 + recs2
    if not every:
        raise ValueError("no data files selected")
    midnight = min(r["midnight"] for r in every)
    shift = {r["path"]: r["midnight"] - midnight for r in recs1}
    clock = []
    for e, p in ev.items():
        try:
            found = (clocksync.parse_event(x) for x in read_events(e))
            clock += [(t + shift[p], offset, error) for t, offset, error in filter(None, found)]
        except (OSError, ValueError, KeyError) as exc:
            log.warning("Events file %s: %s", e, exc)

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
        "events": [(e, shift[p]) for e, p in ev.items()],
        "clock": sorted(clock),
        "corrections": {ch: recs[-1]["correction"] if recs else None for ch, recs in ((1, recs1), (2, recs2))},
    }


class _Run:
    """An unbroken sequence of writes. After an error everything behind it in the queue is skipped, so that
    no hole can appear, and the AutoSaver starts a new run at the last confirmed position.

    Positions count the samples since the last reset(), not store indices: the stores are renumbered
    (memory limit) while jobs are in the queue. Channel 0 (EVENTS) counts the entries of the events file."""

    def __init__(self, done: dict[int, int], error: Optional[str] = None) -> None:
        self.done = done  # channel -> written up to here
        self.synced = dict(done)  # certainly on the disk, no matter what happens: may be forgotten
        self.error = error  # stays until rows are written again
        self.failed = False
        self.failed_at = 0.0


class _File:
    """A file being written, without a buffer: what write() took is out of this process."""

    def __init__(self, path: str, raw: io.FileIO, pos: int) -> None:
        self.path, self.raw = path, raw
        self.good = self.synced = 0  # length in bytes: written completely, certainly on the disk
        self.start = self.pos = self.synced_pos = pos  # the same as positions

    def append(self, data: bytes, pos: int) -> None:
        rest = memoryview(data)
        while rest:  # a nearly full disk takes a part first and fails then
            rest = rest[self.raw.write(rest):]
        self.good += len(data)
        self.pos = pos

    def sync(self) -> None:
        if self.synced < self.good:
            _fsync(self.raw.fileno())
            self.synced, self.synced_pos = self.good, self.pos


class _FileSet:
    """The files of one stretch and period: sensor 1, sensor 2 and the events, with a common name.
    The writer thread claims the name (`stem`) and opens the files when there is something to write."""

    def __init__(self, run: _Run, stretch: "_Stretch", period: int, folder: str) -> None:
        stamp = _dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        self.run, self.stretch, self.period = run, stretch, period
        self.base = os.path.join(folder, f"{stamp}_{stretch.sensor}{boards.file_tag(stretch.board[1])}")
        board = (boards.header_line(*stretch.board),) if stretch.board[0] else ()
        self.headers = {
            1: header_text(stamp, stretch.infos[1], stretch.midnight, (*board, *stretch.notes[1])),
            2: header_text(stamp, stretch.infos[2], stretch.midnight, ("sensor 2", *board, *stretch.notes[2])),
        }
        self.stem: Optional[str] = None
        self.files: dict[int, _File] = {}


class _Stretch:
    """Samples recorded with the same board and settings: one file header describes them all."""

    def __init__(self, key: tuple, infos: dict[int, dict[str, str]], midnight: float, board: tuple[str, str],
                 notes: dict[int, tuple[str, ...]], start: dict[int, int]) -> None:
        self.key, self.midnight, self.board, self.start = key, midnight, board, start
        self.infos = {ch: dict(infos[ch]) for ch in (1, 2)}
        self.notes = dict(notes)
        self.sensor = infos[1].get("sensor", "BMP") if infos[1].get("ok") == "1" else "BMP"
        self.end: Optional[dict[int, int]] = None  # None: still going on


def _fsync(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP, errno.ENOSYS):  # not every network folder can do it
            raise


class _Writer(threading.Thread):
    """Appends rows to files; opens, closes and compresses them. All file I/O happens here."""

    FSYNC_S = 1.0  # what a power cut or an unplugged drive can cost, on top of the second between two calls
    ENDINGS = {EVENTS: "_events.csv", 1: ".csv", 2: "_sensor2.csv"}

    def __init__(self) -> None:
        super().__init__(daemon=True, name="autosave")
        self.jobs: "queue.Queue[tuple]" = queue.Queue()
        self.compressing = False
        self.not_compressed: Optional[str] = None  # the last finished file that had to stay plain, and why
        self._set: Optional[_FileSet] = None  # the files open now
        self._sync_at: Optional[float] = None  # None: everything is on the disk

    def run(self) -> None:
        while True:
            try:
                wait = None if self._sync_at is None else max(self._sync_at - time.monotonic(), 0)
                job = self.jobs.get(timeout=wait)
            except queue.Empty:
                self._sync()
                continue
            name, run, *args = job
            try:
                if name == "quit":
                    return
                if name == "mark":
                    args[0].set()
                elif not run.failed:
                    getattr(self, "_" + name)(run, *args)
            except Exception as exc:  # shown by the GUI; recording in memory goes on
                self._fail(run, exc)
            finally:
                self.jobs.task_done()
            if self._sync_at is not None and time.monotonic() >= self._sync_at:
                self._sync()

    def _sync(self) -> None:
        self._sync_at = None
        files = self._set
        if files is None:
            return
        try:
            self._sync_files(files)
        except Exception as exc:
            self._fail(files.run, exc)

    @staticmethod
    def _sync_files(files: _FileSet) -> None:
        for ch, f in files.files.items():
            f.sync()
            files.run.synced[ch] = f.synced_pos

    def _fail(self, run: _Run, exc: Exception) -> None:
        """Gives up the open files, at their last complete line, and ends the run."""
        log.warning("Auto-save failed: %s: %s", type(exc).__name__, exc, exc_info=None if isinstance(exc, OSError) else exc)
        files, self._set, self._sync_at = self._set, None, None
        for ch, f in (files.files.items() if files else ()):
            try:
                f.raw.truncate(f.good)
                f.sync()
                run.synced[ch] = f.synced_pos
            except Exception:  # what was not synced may be lost (drive unplugged, connection broken): write it again
                run.done[ch] = min(run.done[ch], f.synced_pos)
                with contextlib.suppress(OSError):
                    f.raw.truncate(f.synced)
            with contextlib.suppress(OSError):
                f.raw.close()
            if run.done[ch] == f.start:  # nothing in it counts: such files would pile up with every attempt
                with contextlib.suppress(OSError):
                    os.remove(f.path)
        run.error = f"{type(exc).__name__}: {exc}"
        run.failed_at = time.monotonic()
        run.failed = True  # last: now the AutoSaver looks at the rest

    def _claim(self, files: _FileSet, ending: str) -> io.FileIO:
        """Creates a file of the set. The first one claims the name: base, or base-2, base-3, ... if it is in
        use: two viewers that record one board each start their hourly files in the same second."""
        if files.stem is not None:
            return open(files.stem + ending, "xb", buffering=0)
        os.makedirs(os.path.dirname(files.base), exist_ok=True)
        for i in range(1, 100):
            stem = files.base if i == 1 else f"{files.base}-{i}"
            if any(os.path.exists(stem + e + gz) for e in self.ENDINGS.values() for gz in ("", ".gz"))\
                    or any(os.path.exists(stem + e) for e in (".parquet", "_sensor2.parquet")):
                continue
            try:
                raw = open(stem + ending, "xb", buffering=0)
            except FileExistsError:
                continue
            files.stem = stem
            return raw
        raise FileExistsError(f"no free file name like {files.base}")

    def _append(self, run: _Run, files: _FileSet, ch: int, data: bytes, header: str, pos: int) -> None:
        f = files.files.get(ch)
        if f is None:
            raw = self._claim(files, self.ENDINGS[ch])
            self._set = files
            f = files.files[ch] = _File(files.stem + self.ENDINGS[ch], raw, run.done[ch])
            f.append(header.encode("utf-8"), f.start)
        f.append(data, pos)
        run.done[ch] = pos
        if self._sync_at is None:
            self._sync_at = time.monotonic() + self.FSYNC_S

    # ---- jobs (the methods' names are the jobs' names) -----------------------

    def _rows(self, run: _Run, files: _FileSet, ch: int, data: np.ndarray, pos: int) -> None:
        buf = io.StringIO()
        np.savetxt(buf, data, delimiter=",", fmt=FORMAT)
        self._append(run, files, ch, buf.getvalue().encode("ascii"), files.headers[ch], pos)
        run.error = None

    def _events(self, run: _Run, files: _FileSet, events: list, pos: int) -> None:
        data = events_text(events, files.stretch.midnight).encode("utf-8")
        self._append(run, files, EVENTS, data, events_text([], None, header=True), pos)

    def _close(self, run: _Run, files: _FileSet, finish: Optional[Callable[[str], str]], max_size: float) -> None:
        self._sync_files(files)
        done, files.files, self._set, self._sync_at = files.files, {}, None, None
        for f in done.values():
            f.raw.close()
        for ch, f in done.items():
            if finish and ch != EVENTS and f.good <= max_size:
                self.compressing = True
                try:
                    finish(f.path)
                    self.not_compressed = None
                except Exception as exc:  # nothing is lost: the plain file stays
                    log.warning("Compressing %s failed: %s: %s", f.path, type(exc).__name__, exc)
                    self.not_compressed = f"{os.path.basename(f.path)} ({type(exc).__name__}: {exc})"
                finally:
                    self.compressing = False


class AutoSaver:
    """Writes the samples of both stores to rolling CSV files (see the module docstring).

    A sample counts as written when the writer thread has confirmed it, not when it was handed over. After
    an error the files are given up and everything that is not confirmed goes to new ones, from the stores:
    the viewer must not drop samples from memory beyond `synced`.
    """

    def __init__(self) -> None:
        self.cfg: dict[str, Any] = dict(DEFAULT_RECORDING)
        self.board = ("", "")  # ID and name of the board the samples come from
        self.notes: dict[int, tuple[str, ...]] = {1: (), 2: ()}  # more header lines per sensor
        self._run = _Run({EVENTS: 0, 1: 0, 2: 0})
        self._handed = dict(self._run.done)  # positions handed to the writer
        self._dropped = {1: 0, 2: 0}  # samples the stores have dropped since reset(): position - store index
        self._seen = {1: 0, 2: 0}  # positions of the stores' ends at the last write()
        self._stretches: list[_Stretch] = []  # with unconfirmed samples, and the one going on
        self._files: Optional[_FileSet] = None
        self._events: list[tuple[int, dict, float]] = []  # not confirmed: number, event, midnight of its time
        self._event_no = 0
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
        if self.enabled and not cfg["enabled"] and self._stretches and self._stretches[-1].end is None:
            self._stretches[-1].end = dict(self._seen)
        self.cfg = cfg
        if restart:
            self.rotate()
            self._run.failed_at = -math.inf  # another folder: try it now

    @property
    def _finish(self) -> Optional[Callable[[str], str]]:
        """What to do with a finished file."""
        return parquet.convert if self.cfg["parquet"] else compress_file if self.cfg["compress"] else None

    # ---- bookkeeping ---------------------------------------------------------

    def rotate(self) -> None:
        """Finish the current files; the next rows start new ones."""
        if self._files is not None:
            self._writer.jobs.put(("close", self._run, self._files, self._finish, math.inf))
        self._files = None

    def reset(self, n1: int = 0, n2: int = 0) -> None:
        """New data in the stores (cleared or loaded): finish the files, nothing of it is to be saved."""
        self.rotate()
        self._run = _Run({EVENTS: self._event_no, 1: n1, 2: n2}, self._run.error)
        self._handed = dict(self._run.done)
        self._dropped = {1: 0, 2: 0}
        self._seen = {1: n1, 2: n2}
        self._stretches = []
        self._events = []

    def skip(self, n1: int, n2: int) -> None:
        """Leave out what came while saving was off. Samples of an earlier outage are still to be saved."""
        self._seen = {1: n1 + self._dropped[1], 2: n2 + self._dropped[2]}

    def shift(self, k1: int, k2: int) -> None:
        """The stores dropped their first k1 / k2 samples."""
        self._dropped[1] += k1
        self._dropped[2] += k2

    @property
    def written(self) -> dict[int, int]:
        """How many samples of each store are on disk (or need no saving). Counted from the front: the
        first one that is missing ends it."""
        return self._confirmed(self._run.done)

    @property
    def synced(self) -> dict[int, int]:
        """The same, but certainly on the disk: up to here samples can be dropped from memory. What was only
        written may have to be written again after an error."""
        return self._confirmed(self._run.synced)

    def _confirmed(self, done: dict[int, int]) -> dict[int, int]:
        return {ch: max(self._first_missing(ch, done[ch]) - self._dropped[ch], 0) for ch in (1, 2)}

    def _first_missing(self, ch: int, done: int) -> int:
        for s in self._stretches:
            a = max(done, s.start[ch])
            if s.end is None or a < s.end[ch]:
                return a
        return max(done, self._seen[ch])

    def missing(self) -> tuple[int, int]:
        """Samples (as of the last write()) and events that are not on disk yet."""
        if not self.enabled:
            return 0, 0
        samples = 0
        for s in self._stretches:
            for ch in (1, 2):
                a = max(self._run.done[ch], s.start[ch], self._dropped[ch])
                samples += max((self._seen if s.end is None else s.end)[ch] - a, 0)
        return samples, sum(no > self._run.done[EVENTS] for no, _e, _m in self._events)

    # ---- writing -------------------------------------------------------------

    def write(self, stores: dict[int, Any], infos: dict[int, dict[str, str]], midnight: Optional[float],
              now: bool = False) -> None:
        """Hand the rows recorded since the last call to the writer (call about once a second).
        `now`: after an error, try again at once."""
        if not self.enabled or midnight is None:
            return
        end = {ch: stores[ch].n + self._dropped[ch] for ch in (1, 2)}
        self._describe(infos, midnight)
        self._seen = end
        run, room = self._run, IN_FLIGHT
        if run.failed:
            if not now and time.monotonic() - run.failed_at < RETRY_S:
                return
            run = self._run = _Run(dict(run.done), run.error)  # all of it is synced, see _Writer._fail()
            self._handed = dict(run.done)
            self._files = None
            room = PIECE  # see first whether it works again
        while self._stretches and self._stretches[0].end is not None and all(
                run.synced[ch] >= self._stretches[0].end[ch] for ch in (1, 2)):
            del self._stretches[0]
        period = int(time.time() // (3600 * max(float(self.cfg["every_h"]), 0.01)))
        if self._files is not None and self._files.period != period:
            self.rotate()
        self._hand_rows(stores, period, room)
        self._hand_events(period)
        if run.error and not run.failed and not any(self.missing()):
            run.error = None

    def _describe(self, infos: dict[int, dict[str, str]], midnight: float) -> None:
        """Starts a new stretch when the board or the settings have changed since the last call."""
        key = (self.board, midnight, self.notes[1], self.notes[2], *(tuple(sorted(infos[ch].items())) for ch in (1, 2)))
        last = self._stretches[-1] if self._stretches else None
        if last is not None and last.end is None:
            if last.key == key:
                return
            last.end = dict(self._seen)
        self._stretches.append(_Stretch(key, infos, midnight, self.board, self.notes, dict(self._seen)))

    def _start_files(self, stretch: _Stretch, period: int) -> _FileSet:
        if self._files is None or self._files.stretch is not stretch:
            self.rotate()
            self._files = _FileSet(self._run, stretch, period, self.folder)
        return self._files

    def _hand_rows(self, stores: dict[int, Any], period: int, room: int) -> None:
        run = self._run
        for s in self._stretches:
            for ch in (1, 2):
                end = (self._seen if s.end is None else s.end)[ch]
                a = max(self._handed[ch], s.start[ch], self._dropped[ch])
                limit = min(end, max(run.done[ch], s.start[ch], self._dropped[ch]) + room)
                while a < limit:
                    b = min(a + PIECE, limit)
                    i, j = a - self._dropped[ch], b - self._dropped[ch]
                    data = np.column_stack([stores[ch].get(k, i, j) for k in FILE_KEYS])  # a copy: safe to hand over
                    self._writer.jobs.put(("rows", run, self._start_files(s, period), ch, data, b))
                    a = self._handed[ch] = b
                if a < end:
                    return  # the writer is busy with a lot already; the rest comes with the next calls

    def add_events(self, events: list, midnight: Optional[float]) -> None:
        """Append events (pulses, notes, alarms) to <current file>_events.csv."""
        if not self.enabled or not events or midnight is None:
            return
        for e in events:
            self._event_no += 1
            self._events.append((self._event_no, dict(e), midnight))
        if self._files is not None:  # else with the next write(), which starts the files
            self._hand_events(self._files.period)

    def _hand_events(self, period: int) -> None:
        run = self._run
        self._events = [x for x in self._events if x[0] > run.synced[EVENTS]]
        new = [x for x in self._events if x[0] > self._handed[EVENTS]]
        if not new or run.failed or not self._stretches:
            return
        files = self._files or self._start_files(self._stretches[-1], period)
        # the times in a file count from the midnight of that file
        rows = [{**e, "t": e["t"] + (midnight - files.stretch.midnight)} for _no, e, midnight in new]
        self._handed[EVENTS] = new[-1][0]
        self._writer.jobs.put(("events", run, files, rows, new[-1][0]))

    # ---- state for the GUI ---------------------------------------------------

    @property
    def error(self) -> Optional[str]:
        """Why writing fails (None: it works), until rows are written again."""
        return self._run.error if self.enabled else None

    @property
    def stuck(self) -> bool:
        """The last attempt has failed, and the next one has not begun."""
        return self._run.failed

    @property
    def compressing(self) -> bool:
        return self._writer.compressing

    @property
    def paths(self) -> dict[int, Optional[str]]:
        """The files being written now, per sensor."""
        files = self._files
        return {ch: files.files[ch].path if files is not None and ch in files.files else None for ch in (1, 2)}

    def status(self) -> tuple[str, bool]:
        if not self.enabled:
            return "Off. Use “Save CSV” to keep the data.", True
        if self.error:
            return f"Writing failed: {self.error}", False
        plain = f"\nNot compressed: {self._writer.not_compressed}" if self._writer.not_compressed else ""
        files = self._files
        path = self.paths[1] or self.paths[2]
        if files is None or path is None:
            return f"Waiting for data. Files go to {self.folder}{plain}", True
        size = sum(f.good for ch, f in list(files.files.items()) if ch != EVENTS)
        return f"Writing {os.path.basename(path)} ({size / 1e6:.1f} MB) in {os.path.dirname(path)}{plain}", True

    def wait(self) -> None:
        """Until everything handed over has been processed."""
        self._writer.jobs.join()

    def flush(self, seconds: float) -> bool:
        """wait(), but not longer than this. False: the writer is still busy."""
        done = threading.Event()
        self._writer.jobs.put(("mark", self._run, done))
        return done.wait(seconds)

    def close(self) -> None:
        """Flush and close the files (compressing the small ones); waits for the writer."""
        if self._files is not None:
            self._writer.jobs.put(
                ("close", self._run, self._files, self._finish, COMPRESS_ON_EXIT_MAX))
            self._files = None
        self._writer.jobs.put(("quit", self._run))
        self._writer.join(timeout=120)
