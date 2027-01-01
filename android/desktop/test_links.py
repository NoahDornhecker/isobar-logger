"""Records from an emulated board over WiFi and USB, with interruptions, and compares the files with what the board sampled.

    python desktop/test_links.py <gui folder of the desktop viewer> <jars, ':'-separated>
"""
import glob, json, os, shutil, struct, subprocess, sys, time, urllib.parse, urllib.request
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, sys.argv[1])
from fake_board import Board, ID
import numpy as np
from recording import read_records

HOME, PORT, USB = "/tmp/links-home", 8131, "/tmp/fake-usb"
shutil.rmtree(HOME, ignore_errors=True)
def get(path): return urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=10).read()
def cmd(c, **a): return json.loads(get(f"/api/cmd?c={c}&q=" + urllib.parse.quote(json.dumps(a))))
def frame():
    b = get("/api/frame?q=" + urllib.parse.quote(json.dumps({"toast": 0, "plots": []}))); n = struct.unpack("<i", b[:4])[0]
    return json.loads(b[4:4 + n])
def config(): return json.loads(get("/api/config"))
def wait(what, cond, s=15):
    end = time.time() + s
    while time.time() < end:
        if cond(): return
        time.sleep(0.05)
    raise SystemExit(f"FAIL waiting for: {what}\n{frame()}")
bad = 0
def check(name, ok, more=""):
    global bad
    bad += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name} {more}")
def files(): return sorted(f for f in glob.glob(HOME + "/Documents/Isobar logs/*.csv*") if "_sensor2" not in f and "_events" not in f)
def recorded(run_files):
    """(seq, p_raw) of the files, read with the desktop viewer's own reader."""
    r = read_records(run_files); c = r["cols1"]
    return r, np.round(c["seq"]).astype(int), np.round(c["p"] * 64).astype(int), c["t"]

jar = subprocess.Popen(["java", "-cp", sys.argv[2], "DesktopKt", f"port={PORT}", f"home={HOME}", f"usb={USB}", "finders=127.0.0.1:5910,127.0.0.1:5911"], stdout=open("/tmp/links.log", "w"), stderr=subprocess.STDOUT)
try:
    time.sleep(1.5)
    b = Board(port=5910)
    # ---- the search finds it, and it streams ----
    cmd("search"); wait("search", lambda: any(p["id"] == "127.0.0.1:5910" for p in config()["ports"]))
    check("found by UDP search", True)
    cmd("recording", **{**config()["recording"], "compress": False})
    cmd("connect", port="127.0.0.1:5910"); wait("samples", lambda: frame()["n"] > 500)
    c = config()
    check("board ID over WiFi", c["board"]["id"] == ID, c["board"]["id"])
    check("WiFi panel shows the signal", "-57 dBm (good)" in config()["wifi"]["text"])
    cmd("nameBoard", name="Fensterbank")
    time.sleep(1)
    # ---- radio link lost for 3 s, twice; and frozen (no RST) for 5 s ----
    for outage in (3.0, 1.0):
        b.radio = False; b.drop(); wait("link lost", lambda: "Trying again" in frame()["status"])
        check("alarm for the lost link", True if outage < 2 else (wait("alarm", lambda: "Connection to" in frame()["alarm"], 3) or True))
        time.sleep(outage); b.radio = True
        wait("link back", lambda: "Streaming" in frame()["status"]); time.sleep(1.5)
    b.radio = False; time.sleep(5.5); b.radio = True; wait("back after silence", lambda: "Streaming" in frame()["status"]); time.sleep(2)
    f = frame(); check("no line lost in the app's count", f["gaps"] == "No gaps", f["gaps"])
    # ---- another address ----
    b.drop(); b.server.close(); b.udp.close(); time.sleep(0.1); b.port = 5911; b.listen()
    wait("new address", lambda: config()["port"] == "127.0.0.1:5911" and "Streaming" in frame()["status"], 20); time.sleep(1.5)
    check("follows the board to a new address", frame()["gaps"] == "No gaps", frame()["gaps"])
    cmd("disconnect"); wait("disconnect", lambda: not frame()["connected"]); time.sleep(1.2)
    truth = [(s, p) for r, ch, s, us, p in b.truth if r == 1]
    fs = files(); r, seq, p, t = recorded(fs)
    n = seq[-1] + 1
    check("every sample of the board is in the files, once", list(zip(seq, p)) == truth[:n], f"{len(seq)} of {n} in {len(fs)} files, {len(truth) - n} after the last one")
    us = np.array([x[3] for x in b.truth if x[0] == 1][:n], dtype=np.int64); d = np.cumsum(np.diff(us) % 2**32) / 1e6
    check("times follow the board's clock over its wrap", np.allclose(t[1:] - t[0], d, atol=2e-6), f"wrap at sample {int(np.argmax(np.diff(us) < 0))}")
    check("clock time", abs(r["midnight"] + t[0] - (time.time() - (time.time() - r["midnight"] - t[0]))) < 1 and abs(time.time() - r["midnight"] - t[-1]) < 6)
    check("header names the board", r["boards"] == {ID: "Fensterbank"} and any("_Fensterbank" in f for f in fs), str(r["boards"]))
    check("it told the board to stop", b.commands[-1] == ("net", "x"), str(b.commands[-1]))
    # ---- switched off and on: a new run ----
    cmd("clear"); cmd("connect", port="127.0.0.1:5911"); wait("samples", lambda: frame()["n"] > 300)
    b.power_off(); time.sleep(1); b.run += 1; b.t_us = 1000; b.listen()
    wait("new run", lambda: "Streaming" in frame()["status"] and frame()["n"] > 900, 20)
    check("goes on after the board was switched off", sum(c == ("net", "s") for c in b.commands) >= 3, f"config sent again: {[c[1][:20] for c in b.commands[-6:]]}")
    cmd("disconnect"); wait("disconnect", lambda: not frame()["connected"])
    # ---- another viewer takes over ----
    cmd("clear"); cmd("connect", port="127.0.0.1:5911"); wait("samples", lambda: b.client and frame()["n"] > 300)
    with b.lock: b.client.send(b",,,,,\n#BYE another viewer has connected\n"); b.client.close(); b.client = None
    wait("bye", lambda: not frame()["connected"])
    check("goodbye from the board", frame()["status"] == "Disconnected: another viewer has connected", frame()["status"])
    b.alive = False
    # ---- USB, two sensors, WiFi settings ----
    u = Board(usb=USB, two=True); time.sleep(0.2)
    cmd("clear"); check("USB port listed", any(p["id"] == "usb:test" for p in config()["ports"]))
    cmd("connect", port="usb:test"); wait("samples", lambda: frame()["n"] > 1500)
    f = frame(); check("two sensors over USB", f["two"] and abs(f["live"]["d12"] + 4) < 1, f"p - p2 = {f['live']['d12']:.2f} Pa, {f['live']['rate']:.1f} Sa/s")
    cmd("zero", on=True); time.sleep(0.6); check("zeroed", abs(frame()["live"]["d12"]) < 0.5, f"{frame()['live']['d12']:.3f} Pa, offset {config()['offset']:.3f}")
    wait("wifi panel", lambda: config()["wifi"] and "is saved" in config()["wifi"]["text"])
    cmd("wifiFind"); wait("networks", lambda: len(config()["wifi"]["networks"]) == 3); check("networks with umlauts", config()["wifi"]["networks"][2]["ssid"] == "Gäste WLAN")
    cmd("wifiJoin", ssid="eduroam", password="12345678"); check("enterprise network refused", "user name" in config()["wifi"]["text"])
    cmd("wifiJoin", ssid="Labornetz", password="kurz"); check("short password refused", "8 to 63" in config()["wifi"]["text"])
    cmd("wifiJoin", ssid="Labornetz", password="falsch123"); wait("failed", lambda: "password is probably wrong" in config()["wifi"]["text"]); check("wrong password reported", not config()["wifi"]["ok"])
    cmd("wifiJoin", ssid="Labornetz", password="richtig123"); wait("joined", lambda: "Connected to Labornetz" in config()["wifi"]["text"]); check("network joined", config()["wifi"]["joined"] == 1, config()["wifi"]["text"])
    cmd("wifiSleep", on=True); wait("sleep", lambda: config()["wifi"]["sleep"]); check("radio sleep", True)
    s = open(HOME + "/settings.json").read(); check("no password in the app's settings", "richtig" not in s and "72696368" not in s)
    before = len(files())
    cmd("apply", settings={**config()["settings"], "osr_p": 4, "rate": 0}, clear=True); time.sleep(0.5)
    check("set command", ("usb", "set sensor=auto bus=i2c addr=auto cs=10 clk=0 osr_p=4 osr_t=1 osr_h=1 iir=0 rate=0") in u.commands, [c[1] for c in u.commands if c[1].startswith("set ")][-1])
    time.sleep(1); cmd("disconnect"); wait("disconnect", lambda: not frame()["connected"]); time.sleep(1.3)
    last = max(files(), key=os.path.getmtime); r = read_records([last]); c1, c2 = r["cols1"], r["cols2"]
    tr = {(ch, s): p for run, ch, s, us, p in u.truth if run == u.run}
    ok = all(tr[1, int(s)] == round(p * 64) for s, p in zip(c1["seq"], c1["p"])) and all(tr[2, int(s)] == round(p * 64) for s, p in zip(c2["seq"], c2["p"]))
    check("USB files match the board", ok and len(c1["t"]) > 500 and np.all(np.diff(c1["seq"]) == 1) and np.all(np.diff(c2["seq"]) == 1), f"{len(c1['t'])} + {len(c2['t'])} samples")
    # ---- cable pulled ----
    cmd("clear"); cmd("connect", port="usb:test"); wait("samples", lambda: frame()["n"] > 300); u.alive = False; time.sleep(0.4); os.close(u.master)
    wait("unplugged", lambda: not frame()["connected"]); f = frame()
    check("unplugging is noticed", "USB connection lost" in f["status"] and "Connection to USB lost" in f["alarm"], f["status"] + " | " + f["alarm"])
finally:
    jar.terminate()
print("ALL OK" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
