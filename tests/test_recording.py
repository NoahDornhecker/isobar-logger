"""Auto-save on a disk that fails: full, unplugged, or back after a while. Run: python -m pytest tests"""
import errno, glob, os, random, re, sys, threading, time

import numpy as np
import pytest
from qtpy import QT5, QtGui, QtWidgets

from test_viewer import DAY, INFO, OFF, L, R, app, rows, window  # noqa: F401 (app and window are fixtures)
from events import read_events

real_open = open


class Disk:
    """Stands in for the disk below recording.py. When it is unplugged, what was not synced is lost, and the files
    that were open stay unusable when it is back."""

    def __init__(self, monkeypatch):
        self.space, self.gone, self.open, self.lock = 1 << 40, False, {}, threading.RLock()
        monkeypatch.setattr(R, "open", self._open, raising=False)
        monkeypatch.setattr(R, "_fsync", self._fsync)

    def _check(self, file=None):
        if self.gone or (file and file.dead):
            raise OSError(errno.EIO, "drive unplugged")

    def _open(self, path, mode="r", **kw):
        if mode != "xb":
            return real_open(path, mode, **kw)
        with self.lock:
            self._check()
            f = _Raw(self, path, real_open(path, mode, **kw))
            self.open[f.fileno()] = f
            return f

    def _fsync(self, fd):
        with self.lock:
            self._check(self.open[fd])
            self.open[fd].synced = self.open[fd].size

    def unplug(self):
        with self.lock:
            self.gone = True
            for f in self.open.values():
                f.f.truncate(f.synced)
                f.dead = True


class _Raw:
    def __init__(self, disk, path, f):
        self.disk, self.path, self.f, self.size, self.synced, self.dead = disk, path, f, 0, 0, False

    def fileno(self):
        return self.f.fileno()

    def write(self, data):
        with self.disk.lock:
            self.disk._check(self)
            k = min(len(data), self.disk.space)
            if k == 0:
                raise OSError(errno.ENOSPC, "No space left on device")
            self.disk.space -= k
            self.size += k
            return self.f.write(data[:k])

    def truncate(self, n):
        with self.disk.lock:
            self.disk._check(self)
            self.disk.space += self.size - n
            self.size = n
            return self.f.truncate(n)

    def close(self):
        with self.disk.lock:
            self.disk.open.pop(self.f.fileno(), None)
            self.f.close()


@pytest.fixture
def disk(monkeypatch):
    monkeypatch.setattr(R, "RETRY_S", 0.0)
    return Disk(monkeypatch)


@pytest.fixture
def saver(app, tmp_path):
    s = R.AutoSaver()
    s.cfg.update(folder=str(tmp_path), compress=False, every_h=24)
    yield s
    s.close()


class Board:
    """Both sensors' stores and what the viewer does with them."""

    def __init__(self, saver):
        self.saver, self.st = saver, {1: L.DataStore(L.KEYS1), 2: L.DataStore(L.STORE_KEYS)}
        self.made, self.info = {1: 0, 2: 0}, {1: INFO, 2: OFF}
        self.settings = {1: [], 2: []}  # per sample: conv_ms it was recorded with

    def record(self, n1, n2=0):
        for ch, n in ((1, n1), (2, n2)):
            if n:
                a = self.made[ch]
                self.st[ch].extend({**rows(1000 + a / 493, n, a)})
                self.made[ch] += n
                self.settings[ch] += [self.info[ch].get("conv_ms")] * n

    def save(self, wait=True):
        self.saver.write(self.st, self.info, DAY)
        if wait:
            self.saver.wait()

    def trim(self):
        k = self.saver.synced
        for ch in (1, 2):
            self.st[ch].drop_front(k[ch])
        self.saver.shift(k[1], k[2])


def data_files(folder, ch=1):
    files = glob.glob(os.path.join(folder, "*.csv"))
    return sorted(f for f in files if "_events" not in f and ("_sensor2" in f) == (ch == 2))


def check_files(folder, board, what=""):
    """Every sample once, in files without torn lines, under the settings it was recorded with."""
    for ch in (1, 2):
        seqs = []
        for f in data_files(folder, ch):
            text = real_open(f, encoding="utf-8").read()
            lines = text.split("\n")
            assert lines[-1] == "" and all(x.startswith("#") or x.count(",") == 5 for x in lines[:-1]), f"torn line {what}"
            s = np.array([int(x.rsplit(",", 1)[1]) for x in lines[:-1] if not x.startswith("#")])
            assert len(s) and np.all(np.diff(s) > 0), f"empty or unordered file {what}"
            conv = re.search(r"conv_ms=(\S+)", text).group(1)
            assert {board.settings[ch][i] for i in s} == {conv}, f"samples under the wrong header {what}"
            seqs.append(s)
        got = np.sort(np.concatenate(seqs)) if seqs else np.array([])
        assert np.array_equal(got, np.arange(board.made[ch])), f"sensor {ch}: samples missing or twice {what}"


def test_full_disk(saver, disk, tmp_path):
    b = Board(saver)
    b.record(493)
    b.save()
    disk.space = 10_001  # ends in the middle of a line
    for _ in range(3):
        b.record(493)
        b.save()
        assert saver.written[1] == 493
        assert "No space left" in saver.status()[0] and "No space left" in saver.error
    assert len(data_files(tmp_path)) == 1, "attempts left empty files behind"
    disk.space = 1 << 40
    b.record(493)
    b.save()
    assert saver.status()[1] and saver.written[1] == b.made[1]
    check_files(tmp_path, b)


def test_unplugged_drive_loses_what_was_not_synced(saver, disk, tmp_path, monkeypatch):
    """Rows that were written but still in the system's cache are written again."""
    monkeypatch.setattr(R._Writer, "FSYNC_S", 60.0)
    b = Board(saver)
    b.info[2] = INFO
    for _ in range(3):
        b.record(493, 400)
        b.save()
    disk.unplug()
    b.record(493, 400)
    b.save()
    assert saver.written == {1: 0, 2: 0}
    disk.gone = False
    b.save()
    assert saver.written == b.made
    check_files(tmp_path, b)


def test_settings_changed_during_an_outage(saver, disk, tmp_path):
    b = Board(saver)
    b.record(100)
    disk.gone = True
    for conv in ("2.00", "3.10", "5.20"):
        b.info[1] = {**INFO, "conv_ms": conv}
        b.record(200)
        b.save()
    b.settings[1][:100] = ["2.00"] * 100
    disk.gone = False
    b.save()
    b.save()
    check_files(tmp_path, b)
    assert len(data_files(tmp_path)) == 3


def test_switched_off_and_on_during_an_outage(saver, disk, tmp_path):
    """The samples from before are still saved; those recorded while saving was off are not."""
    b = Board(saver)
    disk.gone = True
    b.record(300)
    b.save()
    saver.configure({**saver.cfg, "enabled": False})
    b.record(50)
    b.save()
    assert saver.missing() == (0, 0) and saver.status()[1]
    saver.skip(b.made[1], 0)
    saver.configure({**saver.cfg, "enabled": True})
    disk.gone = False
    b.record(200)
    b.save()
    b.save()
    got = np.concatenate([R.read_record(f)["cols"]["seq"] for f in data_files(tmp_path)])
    assert sorted(got) == [*range(300), *range(350, 550)]
    assert saver.written[1] == 550


def test_events_are_saved_once(saver, disk, tmp_path, monkeypatch):
    monkeypatch.setattr(R._Writer, "FSYNC_S", 60.0)
    b = Board(saver)
    b.record(10)
    b.save()
    for k in range(6):
        disk.gone = k in (1, 2, 4)
        saver.add_events([{"kind": "note", "t": 1000.0 + k, "text": f"Tür {k}, \"auf\""}], DAY)
        b.record(10)
        b.save()
    b.save()
    notes = [e["text"] for f in glob.glob(str(tmp_path / "*_events.csv")) for e in read_events(f)]
    assert sorted(notes) == [f"Tür {k}, \"auf\"" for k in range(6)] and saver.missing() == (0, 0)


@pytest.mark.parametrize("seed", range(int(os.environ.get("SEED", 0)), int(os.environ.get("SEED", 0)) + int(os.environ.get("SEEDS", 15))))
def test_random_faults(saver, disk, tmp_path, monkeypatch, seed):
    rnd = random.Random(seed)
    monkeypatch.setattr(R, "PIECE", rnd.choice((37, 500, 250_000)))
    monkeypatch.setattr(R, "IN_FLIGHT", rnd.choice((400, 2_000_000)))
    monkeypatch.setattr(R._Writer, "FSYNC_S", rnd.choice((0.0, 0.01, 10.0)))
    b, notes = Board(saver), 0
    b.info[2] = INFO
    for _ in range(60):
        x = rnd.random()
        if x < 0.12:
            disk.space = rnd.randrange(30_000)
        elif x < 0.2:
            disk.unplug()
        elif x < 0.4:
            disk.gone, disk.space = False, 1 << 40
        elif x < 0.47:
            b.save()  # as the viewer does before new settings
            b.info[rnd.choice((1, 2))] = {**INFO, "conv_ms": f"{rnd.randrange(9)}.00"}
        elif x < 0.55:
            saver.rotate()
        elif x < 0.65:
            b.trim()
        elif x < 0.75:
            saver.add_events([{"kind": "note", "t": 1000.0, "text": str(notes)}], DAY)
            notes += 1
        b.record(rnd.randrange(300), rnd.randrange(300))
        b.save(wait=rnd.random() < 0.5)
    disk.gone, disk.space = False, 1 << 40
    for _ in range(400):
        b.save()
        if saver.missing() == (0, 0) and not saver.error:
            break
    assert saver.status()[1] and saver.written == {ch: b.st[ch].n for ch in (1, 2)}
    check_files(tmp_path, b, f"(seed {seed})")
    got = sorted(int(e["text"]) for f in glob.glob(str(tmp_path / "*_events.csv")) for e in read_events(f))
    assert got == list(range(notes))


def test_two_viewers_never_share_a_file(app, tmp_path):
    savers = [R.AutoSaver() for _ in range(3)]
    boards_ = []
    for s in savers:
        s.cfg.update(folder=str(tmp_path), compress=False)
        boards_.append(Board(s))
        boards_[-1].record(10)
    for b in boards_:
        b.save(wait=False)
    for s in savers:
        s.close()
    assert len(data_files(tmp_path)) == 3 and all(len(R.read_record(f)["cols"]["t"]) == 10 for f in data_files(tmp_path))


# ---- the window ----


@pytest.fixture
def failing(window, disk, tmp_path):
    """The viewer with samples in memory that cannot be saved."""
    w = window
    w.recorder.cfg.update(enabled=True, folder=str(tmp_path), compress=False)
    w.info, w.timebase.midnight, w.reader = INFO, DAY, object()
    w._link_lost, w._connected_at, w._last_batch = None, time.monotonic(), {}
    w.store.extend(rows(1000, 500))
    w._filt_done = {1: 500, 2: 0}
    disk.gone = True
    w._record()
    w.recorder.wait()
    w._record()
    yield w
    w.recorder.close()


def test_alarm_while_saving_fails(failing, disk, tmp_path):
    w = failing
    w._check_alarms()
    assert w.lbAlarm.text().startswith("ALARM: Auto-save failed: OSError") and "unplugged" in w.lbAlarm.text()
    assert w._alarms_enabled()
    disk.gone = False
    for _ in range(2):
        w._record()
        w.recorder.wait()
    w._check_alarms()
    w._record()
    w.recorder.wait()
    assert not w.alarm_monitor.on
    texts = [e["text"] for f in glob.glob(str(tmp_path / "*_events.csv")) for e in read_events(f)]
    assert len(texts) == 2 and "cleared after" in texts[1]


@pytest.mark.parametrize("answer", ("Yes", "No"))
def test_clear_asks_first(failing, monkeypatch, answer):
    asked = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a: asked.append(a[2]) or getattr(QtWidgets.QMessageBox.StandardButton, answer))
    failing.clear_data()
    assert "500 samples are not on disk" in asked[0] and failing.store.n == (0 if answer == "Yes" else 500)


def test_new_settings_do_not_clear_unsaved_samples(failing, disk):
    w = failing
    w._clear_on_next_info, w._changed_since_apply = True, True
    w._info_received(True)
    assert w.store.n == 500
    disk.gone = False
    w._clear_on_next_info = True
    w._info_received(True)
    assert w.store.n == 0


@pytest.mark.parametrize("answer", ("stay", "close", "save"))
def test_close_asks_first(failing, monkeypatch, tmp_path, answer):
    w = failing
    w.reader = None
    asked, target = [], str(tmp_path / "by hand.csv")
    monkeypatch.setattr(w, "_ask_unsaved", lambda: asked.append(w._unsaved_text()) or answer)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (target, ""))
    event = QtGui.QCloseEvent()
    w.closeEvent(event)
    assert len(asked) == 1 and event.isAccepted() == (answer != "stay") and w.recorder._writer.is_alive() == (answer == "stay")
    if answer == "save":
        assert len(R.read_record(target)["cols"]["t"]) == 500


def test_close_asks_nothing_when_all_is_saved(failing, disk, monkeypatch, tmp_path):
    w = failing
    w.reader = None
    disk.gone = False
    monkeypatch.setattr(w, "_ask_unsaved", lambda: pytest.fail("asked"))
    w.closeEvent(QtGui.QCloseEvent())
    assert len(R.read_record(data_files(tmp_path)[0])["cols"]["t"]) == 500


@pytest.mark.skipif(QT5 and sys.platform == "win32" and QtGui.QGuiApplication.platformName() in ("", "offscreen"),
                    reason="Qt 5 on Windows crashes with every message box when it has no display")
def test_the_question_when_closing(failing):
    from qtpy import QtCore
    for text, want in (("Save CSV…", "save"), ("Close anyway", "close"), ("Cancel", "stay")):
        def press():
            box = QtWidgets.QApplication.activeModalWidget()
            next(b for b in box.buttons() if b.text().replace("&", "") == text).click()
        QtCore.QTimer.singleShot(50, press)
        assert failing._ask_unsaved() == want


def test_versions(window, tmp_path, monkeypatch, capsys):
    """Firmware and viewer are named in the window and in both kinds of files; older firmware still works."""
    w, line = window, "#INFO " + " ".join(f"{k}={v}" for k, v in INFO.items())
    assert w.windowTitle() == f"Isobar Logger {L.APP_VERSION}"
    with pytest.raises(SystemExit):
        L.main(["--version"])
    assert L.APP_VERSION in capsys.readouterr().out
    for line, shown in ((line, "1.0.0 or older"), (line + " fw=1.1.0", "1.1.0")):
        w._on_message(line)
        assert w.settings.lbFirmware.text() == shown
    w.recorder.cfg.update(enabled=True, folder=str(tmp_path / "auto"), compress=False)
    w.timebase.midnight = DAY
    w.store.extend(rows(1000, 50))
    w._record()
    w.recorder.wait()
    target = str(tmp_path / "by hand.csv")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (target, ""))
    w.save_data()
    w._saver.join()
    for path in (target, *glob.glob(str(tmp_path / "auto" / "*.csv"))):
        text = real_open(path, encoding="utf-8").read()
        rec = R.read_record(path)
        assert f"# viewer={L.APP_VERSION}\n" in text and rec["info"]["fw"] == "1.1.0" and rec["midnight"] == DAY and len(rec["cols"]["t"]) == 50


def test_search_for_boards(window, monkeypatch):
    found = [{"ip": "192.0.2.7", "port": "7425", "id": "0123456789AB", "board": "xiao_c6"}]
    end = time.monotonic() + 10
    while window._searches and time.monotonic() < end:  # the one of the start
        QtWidgets.QApplication.processEvents()
        time.sleep(0.01)
    monkeypatch.setattr(L.wifi, "discover", lambda: found)
    window._refresh_ports()
    while window._searches and time.monotonic() < end:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.01)
    assert window.cbPort.findText(L.wifi.address_text(found[0])) >= 0 and not window._search_timer.isActive()
