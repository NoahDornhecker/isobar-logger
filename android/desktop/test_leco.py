"""Publishes from the app's engine through a real pyleco Coordinator and proxy server.

    python desktop/test_leco.py <jars, ':'-separated>
"""
import json, os, shutil, subprocess, sys, threading, time, urllib.parse, urllib.request
import numpy as np, zmq
from pyleco.coordinators.coordinator import Coordinator
from pyleco.coordinators.proxy_server import start_proxy
from pyleco.core.data_message import DataMessage
PORT, HOME = 8132, "/tmp/leco-home"
shutil.rmtree(HOME, ignore_errors=True)
def cmd(c, **a): return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/cmd?c={c}&q=" + urllib.parse.quote(json.dumps(a)), timeout=10).read())
def status():
    b = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/frame?q=" + urllib.parse.quote('{"plots":[]}')).read(); n = int.from_bytes(b[:4], "little"); f = json.loads(b[4:4 + n]); return f["leco"], f["lecoOk"]
bad = 0
def check(name, ok, more=""):
    global bad; bad += not ok; print(f"{'ok  ' if ok else 'FAIL'} {name} {more}")
jar = subprocess.Popen(["java", "-cp", sys.argv[1], "DesktopKt", f"port={PORT}", f"home={HOME}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    time.sleep(1.5)
    cmd("connect", port="SIMULATOR")
    cfg = {"enabled": True, "name": "IsobarPhone", "host": "127.0.0.1", "namespace": "", "rate": 50}
    cmd("leco", **cfg); time.sleep(0.5); check("no Coordinator yet: reported, retried", not status()[1], status()[0])
    context = start_proxy()  # XSUB 11100, XPUB 11099
    stop = threading.Event()
    def coordinate():
        with Coordinator(namespace="N1", host="127.0.0.1") as c: c.routing(stop_event=type("E", (), {"is_set": stop.is_set, "set": stop.set})()); 
    threading.Thread(target=coordinate, daemon=True).start()
    end = time.time() + 12
    while not status()[0].startswith("Publishing") and time.time() < end: time.sleep(0.1)
    check("namespace from the Coordinator", "N1.IsobarPhone" in status()[0], status()[0])
    sub = zmq.Context.instance().socket(zmq.SUB); sub.connect("tcp://127.0.0.1:11099"); sub.subscribe(b"N1.IsobarPhone")
    got = []; t0 = None
    while len(got) < 200 and sub.poll(3000):
        m = DataMessage.from_frames(*sub.recv_multipart()); t0 = t0 or time.time(); got.append(m)
    rate = (len(got) - 1) / (time.time() - t0) if got else 0
    check("messages arrive", len(got) == 200 and 45 < rate < 55, f"{len(got)} at {rate:.1f} Hz")
    d = [m.data for m in got]
    several = {k: v for x in d[50:60] for k, v in x.items()}  # one alone may fall between two batches of samples
    check("variables", {"p", "p_min", "p_max", "dp", "T", "p2", "T2", "dp12", "pavg", "alarm"} == set(several), str({k: round(v, 3) for k, v in several.items()}))
    check("values", all(x["p_min"] <= x["p"] <= x["p_max"] for x in d if "p" in x) and abs(np.mean([x["dp12"] for x in d if "dp12" in x]) + 4) < 1)
    sub.close(); time.sleep(0.3)
    cmd("leco", **{**cfg, "enabled": False}); check("off", status()[0] == "Off")
finally:
    jar.terminate()
print("ALL OK" if not bad else f"{bad} FAILED"); os._exit(bool(bad))
