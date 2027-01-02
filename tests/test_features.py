"""Clock comparison, temperature correction, Parquet and the recorder without a window. Run: python -m pytest tests"""
import glob, json, os, subprocess, sys, threading, time

import numpy as np
import pytest
from qtpy import QtCore, QtWidgets

from test_viewer import DAY, INFO, OFF, L, R, app, rows, window  # noqa: F401 (app and window are fixtures)
import clocksync
import correction
import links
import parquet
import recorder
from pulses import read_events, write_events
from store import RAW_KEYS, DataStore, TimeBase

GUI = os.path.dirname(os.path.abspath(R.__file__))


def record(path, r, midnight=DAY, extra=(), events=()):
    with open(path, "w", newline="") as f:
        f.write(R.header_text("2026-12-23_100000", INFO, midnight, extra))
        np.savetxt(f, np.column_stack([r[c] for c in R.FILE_KEYS]), delimiter=",", fmt=R.FORMAT)
    if events:
        write_events(str(path)[:-4] + "_events.csv", list(events), midnight)
    return str(path)


# ---- a board on a serial port ----


class Port:
    """Stands in for serial.Serial: a BMP581 at 500 Sa/s whose crystal is off by `ppm`, `delay` s away."""

    ppm, delay, plugged, old = 50.0, 0.002, True, False
    opened = 0

    def __init__(self, timeout=None):
        self.port, self.rts, self.timeout, self.out, self.streaming, self.seq = None, True, timeout, [], False, 0
        self.pending = []  # (when it arrives, bytes)

    def us(self, at=None):
        return int(((at or time.perf_counter()) - Port.zero) * 1e6 * (1 + self.ppm * 1e-6)) + 4_294_000_000  # wraps soon

    def open(self):
        if not Port.plugged:
            raise OSError("no such port")
        Port.opened += 1
        self.next = time.perf_counter()

    def write(self, data):
        for cmd in data.decode().splitlines():
            now = time.perf_counter()
            if cmd in ("s", "x"):
                self.streaming, self.seq, self.next = cmd == "s", 0, now
                fw = "" if Port.old else " fw=1.1.0"
                self.pending.append((now, b"#INFO " + " ".join(f"{k}={v}" for k, v in INFO.items()).encode() + fw.encode() + b"\n"))
            elif cmd.startswith("sync"):
                assert not Port.old, "older firmware was asked for its clock"
                self.pending.append((now + 2 * self.delay, f"#SYNC {cmd[5:]} {self.us(now + self.delay) % (1 << 32)}\n".encode()))

    @property
    def in_waiting(self):
        return 1000

    def read(self, n):
        if not Port.plugged:
            raise OSError("unplugged")
        time.sleep(0.001)
        now, data = time.perf_counter(), b""
        while self.streaming and self.next <= now:
            data += f"{self.seq},{self.us(self.next) % (1 << 32)},6484800,1474560\n".encode()
            self.seq += 1
            self.next += 0.002
        ready = [x for x in self.pending if x[0] <= now]
        self.pending = [x for x in self.pending if x[0] > now]
        return data + b"".join(x[1] for x in ready)

    def reset_input_buffer(self):
        self.pending = []

    def close(self):
        pass


@pytest.fixture
def port(monkeypatch):
    Port.plugged, Port.old, Port.opened, Port.zero = True, False, 0, time.perf_counter()
    monkeypatch.setattr(links.serial, "Serial", Port)
    monkeypatch.setattr(clocksync, "FIRST_S", 0.1)
    monkeypatch.setattr(clocksync, "LATE_S", 0.2)
    monkeypatch.setattr(clocksync, "EVERY_S", 0.8)
    return Port


# ---- clock ----


def test_clock_is_compared(port):
    link, tb, got = links.SerialLink("X", ["s"]), TimeBase(), []
    link.on_batch = lambda b: tb.unwrap(b[0], b[1][:, 1])
    link.on_clock = lambda r: got.append((r, tb.time_of(r.raw)))
    th = threading.Thread(target=link.run)
    th.start()
    time.sleep(2.5)
    link.stop()
    th.join()
    assert len(got) >= 2
    for r, t in got:
        # what the board's clock really said at r.pc
        true = Port.us(Port(), time.perf_counter() - (time.time() - r.pc))
        assert r.error < 0.02 and abs((r.raw - true + (1 << 31)) % (1 << 32) - (1 << 31)) * 1e-6 <= r.error + 0.002
        assert abs(r.pc - tb.midnight - t) < 0.1


def test_old_firmware_is_not_asked(port):
    Port.old = True
    link, got = links.SerialLink("X", ["s"]), []
    link.on_clock = got.append
    th = threading.Thread(target=link.run)
    th.start()
    time.sleep(0.6)
    link.stop()
    th.join()
    assert not got and link._clock._number == 0


def points(t0, hours, ppm, noise=2e-4, start=0.01):
    rng = np.random.default_rng(1)
    t = t0 + np.arange(0, hours * 3600, 60.0)
    return [(float(x), float(start + (x - t0) * ppm * 1e-6 + noise * rng.normal()), noise) for x in t]


def test_drift():
    p = points(36000, 3, 35)
    ppm, err = clocksync.drift(p)
    assert abs(ppm - 35) < 4 * err and err < 0.1
    assert clocksync.drift(p[:3]) is None
    assert "+35.0 ppm" in clocksync.summary(p)


def test_times_moved_to_the_pc_clock():
    t = np.concatenate([36000 + np.arange(0, 7200, 0.5), 43300 + np.arange(0, 3600, 0.5)])  # two runs
    clock = points(36010, 1.9, 35) + points(43310, 0.9, 35, start=-0.3)
    out = clocksync.corrected(t, np.array([14400]), clock)
    true = np.concatenate([t[:14400] + 0.01 + (t[:14400] - 36010) * 35e-6, t[14400:] - 0.3 + (t[14400:] - 43310) * 35e-6])
    assert np.abs(out - true).max() < 1.5e-3 and (np.diff(out) >= 0).all()
    assert np.array_equal(clocksync.corrected(t, np.array([0]), []), t)


@pytest.mark.parametrize("moved", (False, True))
def test_opening_with_clock(window, tmp_path, moved):
    """Notes and samples move together; entries of the kind "clock" are not shown as events."""
    r = rows(36000.0, 50000)
    r["dt"][0] = np.nan
    clock = [(36000.0, 0.5, 1e-4), (36050.0, 0.5, 1e-4)]
    p = record(tmp_path / "a.csv", r, events=[clocksync.event(*c) for c in clock] + [{"kind": "note", "t": 36010.0, "text": "door"}])
    window.recorder.cfg["pc_clock"] = moved
    window._show_loaded(R.read_records([p]))
    d = 0.5 if moved else 0.0
    assert window.store.get("t")[0] == pytest.approx(36000 + d) and window.store.get("t")[-1] == pytest.approx(r["t"][-1] + d)
    assert [(e["kind"], round(e["t"], 3)) for e in window.eventLog.events if e["kind"] != "pulse"] == [("note", 36010 + d)]
    assert window.clock == ([] if moved else clock)


def test_clock_of_several_days(tmp_path):
    ps = [record(tmp_path / f"{k}.csv", rows(100.0, 100), DAY + 86400 * k, events=[clocksync.event(100.0, k + 0.25, 1e-3)]) for k in (0, 1)]
    assert R.read_records(ps)["clock"] == [(100.0, 0.25, 1e-3), (86500.0, 1.25, 1e-3)]


# ---- temperature correction ----


def pair(hours=6, coef=-0.4, offset=3.0, span=4.0):
    """Two sensors side by side: same weather, but the first one depends on the temperature."""
    rng, t = np.random.default_rng(2), 36000 + np.arange(0, hours * 3600, 0.2)
    weather = 101000 + 50 * np.sin(t / 5000) + np.cumsum(rng.normal(0, 0.002, len(t)))
    T = 24 + span / 2 * np.sin(t / 7000)
    p = weather + offset + coef * (T - 24) + rng.normal(0, 0.8, len(t))
    p[5000:5050] += 300  # somebody touched one of them
    return t, p, T, weather + rng.normal(0, 0.8, len(t))


def test_fit():
    t, p, T, ref = pair()
    f = correction.fit(t, p, T, t[3:], ref[3:])
    assert abs(f.correction.coef + 0.4) < max(4 * f.error, 0.01) and f.error < 0.02
    assert np.abs(np.median(f.correction.apply(p, T) - ref)) < 0.05
    with pytest.raises(ValueError, match="temperature only changed"):
        correction.fit(*pair(span=0.2)[:3], t, ref)
    with pytest.raises(ValueError, match="in common"):
        correction.fit(t, p, T, t + 1e6, ref)


def test_correction_in_the_viewer(window, tmp_path):
    w = window
    w.recorder.cfg.update(enabled=True, folder=str(tmp_path), compress=False)
    w.info, w.timebase.midnight, w.board, w.recorder.board = INFO, DAY, ("AB12", ""), ("AB12", "")
    r = rows(1000.0, 2000)
    w.store.extend({k: v[:1000] for k, v in r.items()})
    w._update_filters(1)
    assert np.array_equal(w.store.get("p_tc"), w.store.get("p"))
    c = correction.Correction(5.0, -0.5, 20.0)
    w._correction_changed(1, c)
    w.store.extend({k: v[1000:] for k, v in r.items()})
    w._update_filters(1)
    assert np.allclose(w.store.get("p_tc"), r["p"] - 5 + 0.5 * 2) and np.array_equal(w.store.get("p"), r["p"])
    w._record()
    w.recorder.close()
    files = sorted(glob.glob(str(tmp_path / "*.csv")), key=os.path.getmtime)
    recs = sorted((R.read_record(f) for f in files), key=lambda x: x["cols"]["t"][0])
    assert [x["correction"] for x in recs] == [None, c]  # a new file, because the header is different
    assert np.allclose(np.concatenate([x["cols"]["p"] for x in recs]), r["p"], atol=1e-6)
    assert L.correction_settings.load("AB12")[1] == c and not L.correction_settings.load("CD34")[1].active
    L.correction_settings.save("AB12", 1, correction.NONE)


def test_fit_in_the_viewer(window, tmp_path, monkeypatch):
    t, p, T, ref = pair()
    nan = np.full(len(t), np.nan)
    other = record(tmp_path / "other.csv", {"t": t, "p": ref, "T": T, "RH": nan, "dt": np.full(len(t), 200.0), "seq": np.arange(len(t))})
    window.store.extend({"t": t, "p": p, "T": T, "dt": np.full(len(t), 200.0), "seq": np.arange(len(t), dtype=float)})
    window.timebase.midnight = DAY
    window._update_filters(1)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileNames", lambda *a, **k: ([other], ""))
    asked = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "question",
                        lambda _w, _t, text: asked.append(text) or QtWidgets.QMessageBox.StandardButton.Yes)
    window._fit_correction(1, "recording")
    end = time.monotonic() + 20
    while not asked and time.monotonic() < end:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.01)
    assert asked and abs(window.corrections[1].coef + 0.4) < 0.02
    assert abs(np.median(window.store.get("p_tc") - ref)) < 0.05


# ---- Parquet ----

needs_pyarrow = pytest.mark.skipif(not parquet.available(), reason="needs pyarrow")


@needs_pyarrow
def test_parquet_keeps_everything(tmp_path):
    r = rows(36000.0, 30000)
    r["dt"][0] = np.nan
    r["RH"][10:20] = 45.5
    p = record(tmp_path / "a.csv", r, extra=("board_id=AB12 board_name=Window sill",))
    before, text = R.read_record(p), open(p, "rb").read()
    q = parquet.convert(p)
    assert not os.path.exists(p) and not glob.glob(str(tmp_path / "*.part")) and os.path.getsize(q) < len(text) / 4
    after = R.read_record(q)
    assert {k: v for k, v in before.items() if k not in ("path", "cols")} == {k: v for k, v in after.items() if k not in ("path", "cols")}
    for k in R.FILE_KEYS:
        assert np.array_equal(before["cols"][k], after["cols"][k], equal_nan=True), k
    assert open(parquet.to_csv(q), "rb").read() == text  # to the last digit
    import pyarrow.parquet as pq

    assert pq.read_table(q).column_names == list(parquet.COLUMNS)


@needs_pyarrow
def test_recording_to_parquet(app, tmp_path):
    s = R.AutoSaver()
    s.cfg.update(folder=str(tmp_path), compress=False, parquet=True)
    st = {1: DataStore(RAW_KEYS), 2: DataStore(RAW_KEYS)}
    st[1].extend(rows(1000.0, 700))
    st[2].extend(rows(1000.0, 500))
    s.write(st, {1: INFO, 2: INFO}, DAY)
    s.add_events([{"kind": "note", "t": 1000.5, "text": "door"}], DAY)
    s.close()
    (one,) = [f for f in glob.glob(str(tmp_path / "*.parquet")) if "_sensor2" not in f]
    assert not [f for f in glob.glob(str(tmp_path / "*.csv")) if not f.endswith("_events.csv")]
    rec = R.read_records([one])
    assert len(rec["cols1"]["t"]) == 700 and len(rec["cols2"]["t"]) == 500 and len(rec["events"]) == 1


@needs_pyarrow
def test_csv_stays_when_converting_fails(tmp_path, monkeypatch):
    p = record(tmp_path / "a.csv", rows(0.0, 100))
    with open(p, "a") as f:
        f.write("1,2,3")  # torn
    with pytest.raises(Exception):
        parquet.convert(p)
    assert os.listdir(tmp_path) == ["a.csv"]


# ---- recorder without a window ----


def test_no_qt_needed():
    code = """
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("qtpy", "PyQt5", "PyQt6", "PySide6", "pyqtgraph", "pandas", "scipy", "paho", "pyarrow"):
            raise ImportError(name)
sys.meta_path.insert(0, Block())
sys.path.insert(0, sys.argv[1])
import recorder
"""
    subprocess.run([sys.executable, "-c", code, GUI], check=True)


def test_same_documents_folder_as_qt(app):
    docs = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.StandardLocation.DocumentsLocation)
    assert os.path.normcase(os.path.normpath(R.documents())) == os.path.normcase(os.path.normpath(docs))


@pytest.fixture
def running(port, tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "RETRY_S", 0.2)
    monkeypatch.setattr(R, "RETRY_S", 0.2)
    started = []

    def start(**cfg):
        r = recorder.Recorder({"port": "COM99", "folder": str(tmp_path / "logs"), "finished": "csv", "name": "Attic", **cfg})
        result = []
        th = threading.Thread(target=lambda: result.append(r.run()))
        th.start()
        started.append((r, th))

        def end():
            r.stop()
            th.join(20)
            return result[0]
        return r, end
    yield start
    for r, th in started:
        r.stop()
        th.join(20)


def all_rows(folder):
    return R.read_records([f for f in glob.glob(str(folder / "*.csv")) if not f.endswith("_events.csv")])


def test_recorder_survives_unplugging(running, port, tmp_path):
    _, end = running()
    time.sleep(1.5)
    Port.plugged = False
    time.sleep(0.7)
    Port.plugged = True
    time.sleep(1.5)
    assert end() == 0
    rec = all_rows(tmp_path / "logs")
    t, seq = rec["cols1"]["t"], rec["cols1"]["seq"]
    (restart,) = np.flatnonzero(np.diff(seq) < 0)
    assert Port.opened == 2 and restart > 400 and len(seq) - restart > 400
    assert (np.diff(seq[:restart + 1]) == 1).all() and (np.diff(seq[restart + 1:]) == 1).all() and (np.diff(t) > 0).all()
    assert 0.5 < t[restart + 1] - t[restart] < 2
    assert len(rec["clock"]) >= 2 and "Attic" in rec["files"][0]


def test_recorder_keeps_samples_of_an_outage(running, port, tmp_path):
    (tmp_path / "logs").write_text("no folder can be opened here")
    _, end = running()
    time.sleep(1.5)
    (tmp_path / "logs").unlink()
    time.sleep(1.5)
    assert end() == 0
    seq = all_rows(tmp_path / "logs")["cols1"]["seq"]
    assert len(seq) > 1000 and np.array_equal(seq, np.arange(len(seq)))


def test_recorder_says_when_something_is_lost(running, port, tmp_path):
    (tmp_path / "logs").write_text("no folder can be opened here")
    _, end = running()
    time.sleep(0.5)
    assert end() == 1


def test_recorder_forgets_old_samples(running, port, tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "KEEP_S", 0.0)
    r, end = running()
    trimmed = []
    real = DataStore.drop_front
    monkeypatch.setattr(DataStore, "drop_front", lambda s, k: trimmed.append(k) or real(s, k))
    Port.ppm, before = 0.0, Port.ppm
    try:
        time.sleep(0.5)
        r.inbox.put(("batch", r.link, ((1, np.column_stack([np.arange(k := r.last_seq[1] + 1, k + 40000),
                                                               (Port.us(Port()) + np.arange(40000) * 2000) % (1 << 32),
                                                               *[np.zeros(40000)] * 3]).astype(np.int64)),)))
        end_at = time.monotonic() + 15  # they must be synced first, and that is done once a second at most
        while sum(trimmed) < 30000 and time.monotonic() < end_at:
            time.sleep(0.05)
    finally:
        Port.ppm = before
    assert sum(trimmed) > 30000 and r.stores[1].n < 30000
    end()


def test_config(tmp_path, capsys):
    example = os.path.join(GUI, "recorder.example.toml")
    cfg = recorder.read_config(example)
    assert cfg["every_h"] == 1 and cfg["sensor"]["sensor"] == "auto"
    full = open(example, encoding="utf-8").read().replace("\n#", "\n")
    (tmp_path / "full.toml").write_text(full, encoding="utf-8")
    assert recorder.read_config(str(tmp_path / "full.toml"))["mqtt"]["user"] == "isobar"
    (tmp_path / "bad.toml").write_text("[mqtt]\nhots = 'x'\n")
    assert recorder.main(["--config", str(tmp_path / "bad.toml")]) == 2 and "mqtt.hots" in capsys.readouterr().err


def test_mqtt(running, port):
    pytest.importorskip("paho.mqtt.client")
    broker_module = pytest.importorskip("amqtt.broker")
    import asyncio
    import socket

    import paho.mqtt.client as paho

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        number = s.getsockname()[1]
    loop = asyncio.new_event_loop()
    cfg = {"listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{number}"}},
           "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}}}

    async def begin():
        b = broker_module.Broker(cfg)
        await b.start()
        return b
    broker = loop.run_until_complete(begin())
    th = threading.Thread(target=loop.run_forever, daemon=True)
    th.start()
    got = {}
    try:
        c = paho.Client(paho.CallbackAPIVersion.VERSION2)
        c.on_message = lambda _c, _d, m: got.setdefault(m.topic, []).append(m.payload.decode())
        c.connect("127.0.0.1", number)
        c.subscribe("#")
        c.loop_start()
        _, end = running(mqtt={"host": "127.0.0.1", "port": number, "every_s": 0.3}, correction={"offset": 25.0})
        time.sleep(2.5)
        assert end() == 0
        time.sleep(0.3)
        c.disconnect()
        c.loop_stop()
    finally:
        asyncio.run_coroutine_threadsafe(broker.shutdown(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)
        th.join(5)
    (state,) = [t for t in got if t.endswith("/state")]
    values = json.loads(got[state][-1])
    p = 6484800 * float(INFO["p_lsb"])
    assert values["pressure"] == pytest.approx((p - 25) / 100, abs=1e-3) and values["saving"] == "ok" and 450 < values["rate"] < 550
    assert got[state.replace("/state", "/status")] == ["online", "offline"]
    described = {t.split("/")[-2]: json.loads(v[-1]) for t, v in got.items() if t.startswith("homeassistant/sensor/")}
    assert described["pressure"]["state_topic"] == state and set(described) == set(values) - {"saving"}
