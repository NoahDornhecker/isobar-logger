"""Regression tests of the desktop viewer. Run: python -m pytest tests"""
import glob, os, sys, time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gui"))

import numpy as np
import pytest
from qtpy import QtCore, QtWidgets

import isobar_logger as L
import recording as R
from events import read_events, write_events

INFO = L.parse_kv(
    "#INFO sensor=BMP581 chip_id=0x50 bus=i2c addr=0x47 osr_p=1 osr_t=1 osr_h=0 iir=0 rate=0 conv_ms=2.00 "
    "p_lsb=0.015625 T_lsb=1.52587890625e-05 H_lsb=0 ok=1 board=pico"
)
OFF = {"sensor": "off"}
FS = 493
DAY = 1797984000.0  # a midnight UTC


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    # never touch the settings or recordings of the real viewer
    folder = str(tmp_path_factory.mktemp("settings"))
    QtCore.QSettings.setDefaultFormat(QtCore.QSettings.Format.IniFormat)
    QtCore.QSettings.setPath(QtCore.QSettings.Format.IniFormat, QtCore.QSettings.Scope.UserScope, folder)
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    a.setOrganizationName("isobar-test")
    a.setApplicationName("isobar-test")
    yield a


@pytest.fixture
def saver(app, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "RETRY_S", 0.0, raising=False)
    s = R.AutoSaver()
    s.cfg.update(folder=str(tmp_path / "drive" / "logs"), compress=False, every_h=24)
    yield s
    s.close()


def block(tmp_path):
    (tmp_path / "drive").write_text("a file where the folder should be: nothing can be opened below it")


def unblock(tmp_path):
    (tmp_path / "drive").unlink()


def rows(t0, n, seq0=0):
    t = t0 + np.arange(n) / FS
    return {"t": t, "p": 101325 + np.sin(t), "T": np.full(n, 22.0), "RH": np.full(n, np.nan),
            "dt": np.full(n, 1e3 / FS), "seq": np.arange(seq0, seq0 + n, dtype=float)}


class Source:
    """One second of samples per step(), handed to the AutoSaver as the viewer does it."""

    def __init__(self, saver):
        self.saver, self.st, self.st2 = saver, L.DataStore(L.KEYS1), L.DataStore(L.STORE_KEYS)

    def step(self, new=FS):
        self.st.extend(rows(1000 + self.st.n / FS, new, self.st.n))
        self.save()

    def save(self):
        self.saver.write({1: self.st, 2: self.st2}, {1: INFO, 2: OFF}, DAY)
        self.saver.wait()


def saved(folder):
    files = [f for f in glob.glob(os.path.join(folder, "**", "*.csv"), recursive=True) if not f.endswith("_events.csv")]
    return R.read_records(files)["cols1"]["seq"] if files else np.array([])


def test_outage_when_a_file_starts(saver, tmp_path):
    block(tmp_path)
    src = Source(saver)
    for _ in range(3):
        src.step()
        assert saver.written[1] == 0, "samples that are not on disk count as written"
        assert not saver.status()[1]
    unblock(tmp_path)
    for _ in range(5):
        src.step()
    src.save()
    assert saver.status()[1] and saver.written[1] == src.st.n
    assert np.array_equal(saved(tmp_path), np.arange(src.st.n))


@pytest.mark.skipif(sys.platform == "win32", reason="needs RLIMIT_FSIZE")
def test_write_fails_in_the_middle_of_a_file(saver, tmp_path):
    """Like a full disk: a write is cut off in the middle of a line. Every sample must still be saved, once."""
    import resource

    src = Source(saver)
    old = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (70_001, old[1]))  # two to three seconds per file
    try:
        for _ in range(12):
            src.step()
            time.sleep(0.3)  # file names have a resolution of 1 s
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, old)
    for _ in range(3):
        src.step()
    src.save()
    files = glob.glob(str(tmp_path / "drive" / "logs" / "*.csv"))
    assert len(files) > 1
    for f in files:
        with open(f, "rb") as fh:
            lines = fh.read().split(b"\n")
        assert lines[-1] == b"" and all(x.startswith(b"#") or x.count(b",") == 5 for x in lines[:-1]), f"torn line in {f}"
    assert np.array_equal(saved(tmp_path), np.arange(src.st.n))


def test_note_during_an_outage_is_saved_later(saver, tmp_path):
    block(tmp_path)
    src = Source(saver)
    src.step()
    saver.add_events([{"kind": "note", "t": 1000.5, "text": "door"}], DAY)
    saver.wait()
    src.step()
    unblock(tmp_path)
    for _ in range(3):
        src.step()
    notes = [e for f in glob.glob(str(tmp_path / "drive" / "logs" / "*_events.csv")) for e in read_events(f)]
    assert [e["text"] for e in notes] == ["door"]


@pytest.fixture
def window(app, monkeypatch):
    monkeypatch.setattr(R, "RETRY_S", 0.0, raising=False)
    w = L.MainWindow()
    w._rec_timer.stop()
    yield w
    w.reader = None


def test_memory_limit_keeps_unsaved_samples(window, tmp_path):
    w = window
    block(tmp_path)
    w.recorder.cfg.update(enabled=True, folder=str(tmp_path / "drive" / "logs"), keep_h=1, compress=False)
    w.info, w.timebase.midnight, w.reader = INFO, DAY, object()
    n = FS * 7200
    w.store.extend({"t": 1000 + np.arange(n) / FS, "p": np.full(n, 101325.0), "T": np.full(n, 22.0),
                    "dt": np.full(n, 2.03), "seq": np.arange(n, dtype=float)})
    w._filt_done = {1: n, 2: 0}
    w._connected_at, w._link_lost, w._last_batch = 0, None, {1: time.monotonic()}
    for _ in range(3):
        w._record()
        w.recorder.wait()
    assert w.store.n == n, "the memory limit deleted samples that were never saved"
    assert any("save" in (text or "").lower() for text in w._alarm_conditions().values()), "no alarm"
    unblock(tmp_path)
    for _ in range(4):
        w._record()
        w.recorder.wait()
    assert np.array_equal(saved(tmp_path), np.arange(n))
    assert w.store.n < n, "after saving, the memory limit applies again"


def test_notes_of_two_days(window, tmp_path):
    paths = []
    for k in range(2):
        p = str(tmp_path / f"2026-12-2{3 + k}_100000_BMP581.csv")
        r, midnight = rows(36000.0, 5000), DAY + 86400 * k
        with open(p, "w", newline="") as f:
            f.write(R.header_text(os.path.basename(p)[:17], INFO, midnight))
            np.savetxt(f, np.column_stack([r[c] for c in R.FILE_KEYS]), delimiter=",", fmt=R.FORMAT)
        write_events(p[:-4] + "_events.csv", [{"kind": k2, "t": 36005.0, "text": f"{k2} {k}"} for k2 in ("note", "alarm")], midnight)
        paths.append(p)
    for order in (paths, paths[::-1]):
        window._show_loaded(R.read_records(order))
        got = sorted((e["text"], e["t"]) for e in window.eventLog.events if e["kind"] != "pulse")
        assert got == [("alarm 0", 36005.0), ("alarm 1", 122405.0), ("note 0", 36005.0), ("note 1", 122405.0)]


def test_compressed_copy_is_on_disk_before_the_original_goes(tmp_path, monkeypatch):
    p = tmp_path / "a.csv"
    p.write_text("# x\n" + "1,2,3,nan,4,5\n" * 1000)
    calls = []
    for name in ("fsync", "replace", "remove", "unlink"):
        def spy(*a, _f=getattr(os, name), _n=name, **k):
            calls.append(_n)
            return _f(*a, **k)
        monkeypatch.setattr(os, name, spy)
    R.compress_file(str(p))
    assert not p.exists() and (tmp_path / "a.csv.gz").exists()
    assert "fsync" in calls and calls.index("fsync") < calls.index("replace")
