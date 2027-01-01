"""An emulated logger board that follows firmware/src/net.h and main.cpp closely enough to test the app's readers.

WiFi: TCP and UDP on `port`; keeps a backlog, understands "resume". USB: a pseudo terminal (`usb` = path of a link to it).
Every line it "sampled" is kept in .truth, to compare with what the app recorded.
"""
import collections, math, os, random, select, socket, threading, time, tty

ID = "58E6C5123456"

class Board:
    def __init__(self, port=0, usb=None, fs=493.0, host="127.0.0.1", board="xiao_c6", two=False):
        self.fs, self.board, self.two = fs, board, two
        self.streaming, self.owner = False, None
        self.seq = {1: 0, 2: 0}
        self.truth = []            # (run, sensor, seq, t_us, p_raw)
        self.run = 0
        self.t_us = 4294967296 - 20_000_000  # micros() wraps after 20 s
        self.backlog = collections.deque(); self.bytes = 0
        self.kept = collections.deque(maxlen=250)
        self.client = None; self.greeted = False
        self.radio = True          # False: nothing gets through, connections do not break by themselves
        self.commands = []
        self.lock = threading.RLock()
        self.alive = True
        self.wifi = {"state": "paused", "ssid": "Labornetz", "saved": 1, "sleep": 0}
        self.host, self.port = host, port
        if port:
            self.listen()
        self.master = None
        if usb:
            self.master, slave = os.openpty(); tty.setraw(slave)
            if os.path.lexists(usb): os.unlink(usb)
            os.symlink(os.ttyname(slave), usb)
            threading.Thread(target=self.usb_loop, daemon=True).start()
        threading.Thread(target=self.sample_loop, daemon=True).start()

    def listen(self):
        self.server = socket.socket(); self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((self.host, self.port)); self.server.listen(2)
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.udp.bind((self.host, self.port))
        threading.Thread(target=self.net_loop, args=(self.server, self.udp), daemon=True).start()

    def hello(self): return f"#HELLO isobar board={self.board} id={ID} port={self.port}\n".encode()

    def info(self, ch):
        if ch == 2 and not self.two:
            return f"#INFO2 sensor=off chip_id=0x00 bus=none mode=- osr_p=1 osr_t=1 osr_h=0 iir=0 rate=0 conv_ms=0.00 p_lsb=1 T_lsb=1 H_lsb=0 ok=0 board={self.board}\n#COLS2 seq,t_us,p_raw,T_raw\n"
        tag, addr = ("", "0x47") if ch == 1 else ("2", "0x46")
        return (f"#INFO{tag} sensor=BMP581 chip_id=0x50 bus=i2c clk=400000 addr={addr} mode=continuous osr_p=1 osr_t=1 osr_h=0 iir=0 rate=0 "
                f"conv_ms=2.00 p_lsb=0.015625 T_lsb=1.52587890625e-05 H_lsb=0 ok=1 board={self.board}\n#COLS{tag} seq,t_us,p_raw,T_raw\n")

    def handle(self, line, link):
        self.commands.append((link, line))
        out = lambda s: self.put(s.encode(), link)
        if line == "s":
            self.streaming, self.owner = True, link
            self.seq = {1: 0, 2: 0}; self.run += 1
            out(self.info(1) + self.info(2))
        elif line == "x":
            if self.owner == link: self.streaming = False
        elif line.startswith("set2"): out(self.info(2))
        elif line.startswith("set"): out(self.info(1))
        elif line == "scan": out("#FOUND i2c bmp581@0x47" + (" bmp581@0x46" if self.two else "") + "\n")
        elif line == "wifi": out(self.wifi_line())
        elif line.startswith("wifi sleep"): self.wifi["sleep"] = int(line.endswith("on")); out(self.wifi_line())
        elif line == "wifi scan":
            for name, rssi, sec in (("Labornetz", -48, "password"), ("eduroam", -55, "enterprise"), ("Gäste WLAN", -70, "open")):
                out(f"#NET rssi={rssi} sec={sec} ssid={name.encode().hex().upper()}\n")
            out("#NETS n=3 error=0\n")
        elif line.startswith("wifi join"):
            _, _, s, p = line.split()
            name, pw = bytes.fromhex(s).decode(), "" if p == "-" else bytes.fromhex(p).decode()
            self.wifi.update(state="joining", ssid=name); out(self.wifi_line())
            def later():
                time.sleep(0.7)
                ok = pw == "richtig123"
                self.wifi.update(state="connected" if ok else "failed", saved=int(ok)); self.put(self.wifi_line().encode(), link)
            threading.Thread(target=later, daemon=True).start()
        else: out(f"#ERR unknown command '{line}'\n")

    def wifi_line(self):
        w = self.wifi
        return (f"#WIFI state={w['state']} id={ID} port={self.port or 5810} saved={w['saved']} ssid={w['ssid'].encode().hex().upper()}"
                + (f" ip={self.host} rssi=-51" if w["state"] == "connected" else "") + (" reason=password code=15" if w["state"] == "failed" else "") + f" sleep={w['sleep']}\n")

    def put(self, data, link, reserve=0):
        with self.lock:
            if link == "usb":
                try: os.write(self.master, data)
                except OSError: pass
            elif self.bytes + len(data) + reserve + 8192 <= 131072:
                self.backlog.append(data); self.bytes += len(data)

    def sample_loop(self):
        t = time.monotonic(); p = 6484800
        while self.alive:
            time.sleep(0.01)
            with self.lock:
                while t < time.monotonic():
                    t += 1 / self.fs; self.t_us += int(1e6 / self.fs)
                    if not self.streaming: continue
                    for ch in (1, 2) if self.two else (1,):
                        raw = p + int(random.gauss(0, 50)) + 256 * (ch - 1); us = (self.t_us + 300 * (ch - 1)) & 0xFFFFFFFF
                        self.truth.append((self.run, ch, self.seq[ch], us, raw))
                        self.put(f"{'2:' if ch == 2 else ''}{self.seq[ch]},{us},{raw},1474560\n".encode(), self.owner, 2048); self.seq[ch] += 1

    def usb_loop(self):
        buf = b""
        while self.alive:
            r, _, _ = select.select([self.master], [], [], 0.2)
            if not r: continue
            try: buf += os.read(self.master, 4096)
            except OSError: time.sleep(0.05); continue
            *lines, buf = buf.split(b"\n")
            for l in lines: self.handle(l.decode(), "usb")

    def drop(self):
        """The connection breaks (as after a loss of the radio link)."""
        with self.lock:
            if self.client:
                self.client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0"); self.client.close(); self.client = None; self.greeted = False

    def power_off(self):
        self.drop(); self.server.close(); self.udp.close(); self.streaming = False
        self.backlog.clear(); self.bytes = 0; self.kept.clear()

    def net_loop(self, server, udp):
        cand = None; line = b""; link = 0; slow = 0
        server.setblocking(False); udp.setblocking(False)
        while self.alive and server.fileno() >= 0:
            time.sleep(0.004)
            if not self.radio: continue
            try:
                try:
                    d, a = udp.recvfrom(100)
                    if d.startswith(b"ISOBAR?"): udp.sendto(self.hello(), a)
                except BlockingIOError: pass
                try:
                    s, _ = server.accept(); s.setblocking(False); s.send(self.hello()); cand = s
                except BlockingIOError: pass
            except OSError: return
            if cand:
                try:
                    if cand.recv(1, socket.MSG_PEEK):
                        self.drop()
                        with self.lock: self.client, cand, self.greeted, line = cand, None, False, b""
                    else: cand.close(); cand = None
                except BlockingIOError: pass
                except OSError: cand = None
            with self.lock:
                c = self.client
                if not c: continue
                try:
                    try:
                        d = c.recv(300)
                        if not d: c.close(); self.client = None; continue
                        line += d
                    except BlockingIOError: pass
                    while b"\n" in line:
                        l, line = line.split(b"\n", 1); l = l.decode()
                        if not self.greeted:
                            self.greeted = True
                            if self.streaming and self.owner == "net" and l == "resume":
                                c.send(b"#RESUME 1\n")
                                for k in reversed(self.kept): self.backlog.appendleft(k); self.bytes += len(k)
                                self.kept.clear(); continue
                            self.streaming = False if self.owner == "net" else self.streaming
                            self.backlog.clear(); self.bytes = 0; self.kept.clear()
                            if l == "resume": c.send(b"#RESUME 0\n"); continue
                        self.handle(l, "net")
                    if self.greeted and time.monotonic() - link > 1:
                        link = time.monotonic(); self.put(b"#LINK rssi=-57 waiting=%d\n" % self.bytes, "net")
                    while self.greeted and self.backlog:
                        k = self.backlog[0]
                        n = c.send(k)
                        if n < len(k): self.backlog[0] = k[n:]; self.bytes -= n; break
                        self.backlog.popleft(); self.bytes -= len(k); self.kept.append(k)
                except (BlockingIOError, InterruptedError): pass
                except OSError: self.client = None
