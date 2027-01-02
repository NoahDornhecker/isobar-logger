"""Saves, opens and trims, and reads the results with the desktop viewer's own code. (Takes about 4 minutes.)

    python desktop/test_files.py <gui folder of the desktop viewer> <jars, ':'-separated>
"""
import glob, json, os, shutil, struct, subprocess, sys, time, urllib.parse, urllib.request
os.environ["QT_QPA_PLATFORM"] = "offscreen"; sys.path.insert(0, sys.argv[1])
import numpy as np
from recording import read_record, read_records, header_text, FORMAT
from events import read_events
HOME, PORT = "/tmp/files-home", 8133
shutil.rmtree(HOME, ignore_errors=True); D = HOME + "/Documents/Isobar logs/"
def get(path): return urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=60).read()
def cmd(c, **a): return json.loads(get(f"/api/cmd?c={c}&q=" + urllib.parse.quote(json.dumps(a))))
def frame(plots=(), toast=0):
    b = get("/api/frame?q=" + urllib.parse.quote(json.dumps({"toast": toast, "plots": list(plots)}))); n = struct.unpack("<i", b[:4])[0]
    f = json.loads(b[4:4 + n]); f["data"] = np.frombuffer(b[(4 + n + 7) // 8 * 8:], dtype="<f8"); return f
def config(): return json.loads(get("/api/config"))
def wait(what, cond, s=20):
    end = time.time() + s
    while time.time() < end:
        if cond(): return
        time.sleep(0.05)
    raise SystemExit(f"FAIL waiting for: {what}\n{frame()}")
bad = 0
def check(name, ok, more=""):
    global bad; bad += not ok; print(f"{'ok  ' if ok else 'FAIL'} {name} {more}", flush=True)
jar = subprocess.Popen(["java", "-Xmx512m", "-cp", sys.argv[2], "DesktopKt", f"port={PORT}", f"home={HOME}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    time.sleep(1.5)
    # ---- Save CSV with a BME280 (humidity) and a second sensor ----
    cmd("apply", settings={**config()["settings"], "sensor": "bme280", "s2_mode": "bmp581"}, clear=True)
    cmd("connect", port="SIMULATOR"); wait("data", lambda: frame()["n"] > 1200, 30)
    cmd("zero", on=True); cmd("addNote", t=cmd("noteTime")["t"], text='Tür "auf", dann zu'); time.sleep(1); cmd("disconnect"); wait("off", lambda: not frame()["connected"])
    cmd("save", name="mein test"); wait("saved", lambda: os.path.exists(D + "mein test_events.csv") and not frame()["busy"])
    r = read_records([D + "mein test.csv"]); f = frame()
    check("Save CSV opens in the desktop viewer", len(r["cols1"]["t"]) == f["n"] and r["cols2"] is not None, f"{f['n']} + {len(r['cols2']['t'])} samples, {r['info1']['sensor']}, {r['info2']['sensor']}")
    check("humidity", abs(np.nanmean(r["cols1"]["RH"]) - 45) < 1)
    head = open(D + "mein test.csv").read(1500); off = config()["offset"]; check("offset in the header", f"dp12 = p - p2 - {off:.4f} Pa" in head and ",dp12_Pa" in head and abs(off + 4) < 1, f"{off:.4f} Pa")
    row = np.genfromtxt(D + "mein test.csv", delimiter=",", comments="#")[600]
    c2 = r["cols2"]; ref = row[1] - np.interp(row[0], c2["t"], c2["p"]) - config()["offset"]
    check("p - p2 in the file", abs(row[6] - ref) < 2e-3, f"{row[6]:.4f} / {ref:.4f}")
    ev = [e for e in read_events(D + "mein test_events.csv") if e["kind"] == "note"]; check("note", len(ev) == 1 and ev[0]["text"] == 'Tür "auf", dann zu', str(ev))
    auto = [p for p in glob.glob(D + "*_BME280*.csv*") if "_events" not in p and "_sensor2" not in p]; a = read_records(auto)
    k = np.isin(np.round(a["cols1"]["t"], 6), np.round(r["cols1"]["t"], 6)); check("auto-save holds the same samples", k.sum() == f["n"], f"{len(auto)} file(s)")
    get("/test/idle"); time.sleep(1); check("finished files are compressed", all(os.path.exists(p + ".gz") or p.endswith(".gz") for p in auto))
    # ---- opening it here again ----
    cmd("open", files=["mein test.csv"], force=True); wait("opened", lambda: "Showing" in frame()["status"]); g = frame()
    check("opened again", g["n"] == f["n"] and g["two"] and json.loads(get("/api/events"))["all"] >= 1, g["status"])
    # ---- every kind of plot request ----
    q = lambda **k: {"id": 1, "x": "t", "y": k["ys"][0], "cut": 0, "range": None, "width": 500, **k}
    h = frame([q(ys=["p"], ev=True, mm=True), q(ys=["p2", "T"], x="index"), q(ys=["p"], x="T"), q(ys=["p2"], x="p"), q(ys=["p_hp", "p_lp2"], cut=3), q(ys=["dp12"], range=[g["midnight"] * 0 + 0, 1e9])])
    p0 = h["plots"][0]["curves"][0]; x, y = h["data"][p0["at"]:p0["at"] + p0["n"]], h["data"][p0["at"] + p0["n"]:p0["at"] + 2 * p0["n"]]
    check("plots", len(h["plots"]) == 6 and all(c["n"] > 100 for p in h["plots"] for c in p["curves"]) and np.allclose(x, r["cols1"]["t"], atol=1e-6) and np.allclose(y, r["cols1"]["p"], atol=1e-6), h["plots"][0]["ev"] + f"; n = {[c['n'] for p in h['plots'] for c in p['curves']]}")
    # ---- 10 million lines ----
    n = 10_000_000; path = HOME + "/big.csv"; t = 40000 + np.arange(n) * 0.00203
    p = 101325 + 5 * np.sin(t / 500) + np.random.normal(0, 0.8, n); p[7_654_321] += 60
    with open(path, "w", newline="") as fh:
        fh.write(header_text("2026-12-28_120000", r["info2"], 1798329600.0))
        for i in range(0, n, 500_000):
            s = slice(i, i + 500_000); np.savetxt(fh, np.column_stack([t[s], p[s], np.full(len(t[s]), 22.5), np.full(len(t[s]), np.nan), np.full(len(t[s]), 2.03), np.arange(n)[s]]), delimiter=",", fmt=FORMAT)
    t0 = time.time(); get("/test/open?files=" + urllib.parse.quote(path)); wait("big file", lambda: "Showing 10" in frame()["status"], 120); dt = time.time() - t0
    a = q(ys=["p"], mm=True); frame([a]); t0 = time.time(); h = frame([a]); ms = (time.time() - t0) * 1e3; c = h["plots"][0]["curves"][0]
    check("10 M samples with 512 MB heap", h["n"] == n and c["mm"][1] == round(p.max(), 6), f"opened in {dt:.0f} s ({os.path.getsize(path) / 1e6:.0f} MB), frame {ms:.0f} ms, spike kept: {h['data'][c['at'] + c['n']:c['at'] + 2 * c['n']].max():.2f}")
    t0 = time.time(); id0 = h["aid"]; cmd("analyse", key="p", range=0); wait("analysis", lambda: frame()["aid"] > id0, 90); check("analysis of all of it", True, f"{time.time() - t0:.0f} s"); print("     ", end=""); b = get("/api/analysis"); print(json.loads(b[4:4 + struct.unpack('<i', b[:4])[0]])["text"][:330])
    os.remove(path); shutil.rmtree(D)
    # ---- the folder cannot be written for a while ----
    def seq(): return read_records([p for p in glob.glob(D + "*.csv*") if "_events" not in p and "_sensor2" not in p])["cols1"]["seq"]
    open(D[:-1], "w").close()  # a file in the place of the folder
    cmd("apply", settings={**config()["settings"], "sensor": "bmp581", "s2_mode": "off"}, clear=True)
    cmd("recording", **{**config()["recording"], "compress": False}); cmd("clear", force=True); cmd("connect", port="SIMULATOR")
    wait("alarm", lambda: "Auto-save failed" in frame()["alarm"]); check("alarm when saving fails", "cannot be created" in frame()["alarm"], frame()["alarm"])
    cmd("addNote", t=cmd("noteTime")["t"], text="during the outage"); time.sleep(7)
    a = cmd("clear"); n = frame()["n"]; check("clearing asks first", "not in a file yet" in a.get("ask", "") and n > 3000, str(a))
    os.remove(D[:-1]); wait("saving again", lambda: not frame()["alarm"]); time.sleep(1.5); cmd("disconnect"); wait("off", lambda: not frame()["connected"]); time.sleep(1.5)
    s = seq(); check("nothing is missing after the outage", len(s) == frame()["n"] > n and np.array_equal(s, s[0] + np.arange(len(s))), f"{len(s)} samples")
    ev = [e.get("text", "") for p in glob.glob(D + "*_events.csv") for e in read_events(p)]; check("note and alarm are saved once", ev.count("during the outage") == 1 and sum("Auto-save failed" in e for e in ev) == 2, str(ev))
    check("clearing does not ask now", "ask" not in cmd("clear") and frame()["n"] == 0); get("/test/idle"); time.sleep(0.5); shutil.rmtree(D)
    # ---- memory limit ----
    cmd("apply", settings={**config()["settings"], "sensor": "bmp581"}, clear=True)
    cmd("recording", **{**config()["recording"], "keep_h": 0.01, "compress": False}); cmd("clear"); cmd("connect", port="SIMULATOR"); most, dropped = 0, 0
    end = time.time() + 150; last = 0
    while time.time() < end:
        k = frame()["n"]; dropped += k < last; most = max(most, k); last = k; time.sleep(0.5)
    f = frame(); check("memory limit", dropped >= 1 and most < 36 * 500 + 32768 + 3000 and f["gaps"] == "No gaps", f"dropped {dropped} times, at most {most} samples in memory")
    cmd("disconnect"); wait("off", lambda: not frame()["connected"]); time.sleep(1.5)
    fs = [p for p in glob.glob(D + "*.csv") if "_events" not in p and "_sensor2" not in p]; c = read_records(fs)["cols1"]
    check("all samples in the files", np.all(np.diff(c["seq"]) == 1) and len(c["t"]) > 70000, f"{len(c['t'])} samples, dt {np.ptp(np.diff(c['t'])) * 1e6:.1f} us spread")
finally:
    jar.terminate()
print("ALL OK" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
