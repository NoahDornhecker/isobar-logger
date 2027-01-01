"""Compares the Kotlin core with the desktop viewer's own modules on the same recording.

    python desktop/test_parity.py <gui folder of the desktop viewer> <jars, ':'-separated>
"""
import json, math, os, subprocess, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
gui, jars = sys.argv[1], sys.argv[2]
sys.path.insert(0, gui)
import numpy as np
from qtpy import QtWidgets
app = QtWidgets.QApplication([])
import isobar_logger as L
from recording import read_records, header_text, FORMAT, compress_file
from dropouts import Dropouts
from events import EventDetector, write_events, mean_spacing, sample_rate
from analysis import analyze

tmp = tempfile.mkdtemp()
rng = np.random.default_rng(3)
MID = 1797984000.0  # 2026-12-23 00:00 UTC
INFO1 = L.parse_kv("#INFO sensor=BMP581 chip_id=0x50 bus=i2c addr=0x47 mode=continuous osr_p=1 osr_t=1 osr_h=0 iir=0 rate=0 conv_ms=2.00 p_lsb=0.015625 T_lsb=1.52587890625e-05 H_lsb=0 ok=1 board=pico")
INFO2 = {**INFO1, "addr": "0x46"}

def make(ch, secs, t0):
    """A recording with door pulses, drift, gaps, late reads and lost lines."""
    fs = 493.0 if ch == 1 else 492.6
    n = int(secs * fs)
    dt = np.where(np.arange(n) % 2 == 0, 1e6 / fs - 25, 1e6 / fs + 25) + rng.normal(0, 3, n)
    for i in rng.integers(100, n - 100, 25):  # missed samples
        dt[i] += rng.integers(1, 40) * 1e6 / fs
    for i in rng.integers(100, n - 100, 40):  # late reads, caught up afterwards
        d = rng.uniform(1100, 1700); dt[i] += d; dt[i + 1] -= d
    t = t0 + np.cumsum(np.round(dt)) / 1e6
    x = 101325 + 8 * np.sin(t / 900) + rng.normal(0, 0.78, n) + (4 if ch == 2 else 0)
    for k in range(int(secs / 11)):
        ts, amp = t0 + 7 + 11 * k, (-1) ** k * (3 + 2.7 * (k % 20))
        tau = t - ts - (0.012 if ch == 2 else 0); on = (tau > 0) & (tau < 9)
        x[on] += (0.6 if ch == 2 else 1) * amp * (1 - np.exp(-tau[on] / 0.05)) * np.exp(-tau[on] / 0.6)
    seq = np.arange(n) + (np.arange(n) > n // 2) * 5 + (np.arange(n) > n // 3)
    dt_ms = np.diff(t, prepend=np.nan) * 1e3
    T = 22.5 + 0.01 * np.sin(t / 30) + rng.normal(0, 0.002, n)
    return np.column_stack([t, np.round(x * 64) / 64, T, np.full(n, np.nan), dt_ms, seq])

def save(name, rows, info, extra=()):
    p = os.path.join(tmp, name)
    with open(p, "w", newline="") as f:
        f.write(header_text(name[:17], info, MID, extra))
        np.savetxt(f, rows, delimiter=",", fmt=FORMAT)
    return p

secs = 1500
board = ("board_id=E6614C311B7A2F2C board_name=Window sill",)
a, b = make(1, secs, 82000.0), make(2, secs, 82000.01)
h = len(a) // 2; h2 = int(np.searchsorted(b[:, 0], a[h, 0]))
p1 = save("2026-12-23_234640_BMP581.csv", a[:h + 500], INFO1, board)  # the two files overlap
p2 = save("2026-12-23_235910_BMP581.csv", a[h:], INFO1, board)
s1 = save("2026-12-23_234640_BMP581_sensor2.csv", b[:h2], INFO2, ("sensor 2",) + board)
save("2026-12-23_235910_BMP581_sensor2.csv", b[h2:], INFO2, ("sensor 2",) + board)
with open(p2, "a") as f:
    f.write("83500.1,101")  # torn last line
compress_file(p1)
p1 += ".gz"
write_events(p2.replace(".csv", "_events.csv"), [{"kind": "note", "t": 83000.25, "text": 'laser "relocked", ok'}, {"kind": "pulse", "t": 83001.0, "peak": 5.0}], MID)

k = json.loads(subprocess.run(["java", "-cp", jars, "ParityKt", tmp, p1, p2], capture_output=True, text=True, check=True).stdout.splitlines()[-1])
rec = read_records([p1, p2])
st, st2 = L.DataStore(L.KEYS1 + ("p_cs",)), L.DataStore(L.STORE_KEYS + ("p_cs",))
st.extend(rec["cols1"]); st2.extend(rec["cols2"])
bad = 0
def check(name, mine, ref, tol=0.0, rel=0.0):
    global bad
    m, r = np.asarray(mine, dtype=float), np.asarray(ref, dtype=float)
    err = 0.0
    ok = m.shape == r.shape
    if ok and m.size:
        nan = np.isnan(m) & np.isnan(r)
        d = np.where(nan, 0, np.abs(m - r)); err = float(np.max(d))
        ok = bool(np.all(d <= tol + rel * np.abs(np.where(nan, 0, r))))
    bad += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name:34s} {m.size:6d} values, largest difference {err:.2g}" + ("" if m.shape == r.shape else f"  shapes {m.shape} {r.shape}"))

check("samples, both sensors", [k["n"], k["n2"]], [st.n, st2.n])
check("midnight", k["midnight"], rec["midnight"])
idx = [0, 1, st.n // 3, st.n // 2, st.n - 1]
check("values read from the files", [[np.nan if v is None else v for v in r] for r in k["samples"]],
      [[float(rec["cols1"][c][i]) for c in ("t", "p", "T", "RH", "dt", "seq")] for i in idx])
assert k["info1"] == rec["info1"] and k["boards"] == rec["boards"], (k["info1"], k["boards"])
assert k["notes"] == [["note", 83000.25, 'laser "relocked", ok']], k["notes"]
t, p = st.get("t"), st.get("p")
pick = np.arange(0, st.n, 997)
check("low-pass p_lp", k["lp"], L.moving_mean(t, p, 0.1)[pick], 1e-7)
check("high-pass p_hp", k["hp"], (p - L.moving_mean(t, p, 10.0))[pick], 1e-7)
lp = L.moving_mean(t, p, 0.1)
for e, (col, x, y) in zip(k["env"], ((p, 0, st.n), (p, 12345, st.n - 777), (st.get("dt"), 100, st.n), (lp, 5000, st.n - 1))):
    check("envelope keeps the extrema", e[3:], [np.nanmin(col[x:y]), np.nanmax(col[x:y])], 1e-5)
    assert 800 <= e[0] <= 3400 and e[1] == x and e[2] < y, e
check("limits", k["limits"], st.limits("p"))
for name, s in (("drop1", st), ("drop2", st2)):
    d = Dropouts(); d.update(s)
    check(f"lost, missed, gaps ({name})", k[name], [d.lost, d.missed, d.gaps, d.longest, d.last[0], d.last[1]], 1e-4)
det, ev = EventDetector(5.0), []
idle = 0
while idle < 20:
    f = det.update(st, st2); ev += f; idle = 0 if f else idle + 1
check("pulses: time, peak, FWHM, rise, ...", [e[:7] for e in k["events"]],
      [[e["t"], e["peak"], e["fwhm_ms"], e["rise_ms"], e["dur_s"], e["peak2"], e["delay_ms"]] for e in ev], 2e-3)
assert [e[7] for e in k["events"]] == [e["class"] for e in ev]
check("sample rate", k["rate"], sample_rate(st), 0, 1e-7)
r = analyze(t[-200000:], p[-200000:])
check("analysis rate", k["fs"], r["fs"], 0, 1e-6)
check("noise density (Welch)", k["asd"], r["asd"][::37], 0, 1e-6)
check("frequencies", k["f"], r["f"][::37], 0, 1e-6)
check("Allan deviation", k["adev"], r["adev"], 0, 1e-6)
check("averaging times", k["tau"], r["tau"], 0, 1e-6)
check("floor, minimum, sigma", k["summary"], [r["floor"], r["adev_min"], r["tau_min"], r["sigma"]], 0, 1e-6)
tt, pp = t[-900:], p[-900:]
c = np.polyfit(tt - tt[0], pp, 1)
check("noise over 2 s", k["sigma2s"], np.std(pp - np.polyval(c, tt - tt[0]), ddof=2), 1e-9)
print(len(ev), "pulses;", "ALL OK" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
