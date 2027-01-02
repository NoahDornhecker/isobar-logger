"""
Emulated board, to try the viewer and the recorder without hardware (no Qt).
"""

from __future__ import annotations

import time
from typing import Optional

import numpy as np

import clocksync
from clocksync import ClockReading
from links import DEFAULT_SETTINGS, Link, parse_kv
from sensor_specs import SPECS, snap_down


class _SimSensor:
    """One emulated sensor. Present on the simulated bus: BMP581 at 0x47 and 0x46,
    BMP280 at 0x76, BME280 at 0x77."""

    PRESENT = {"bmp581": ("0x47", "0x46"), "bmp280": ("0x76",), "bme280": ("0x77",)}

    def __init__(self, ch: int) -> None:
        self.ch = ch
        self.cfg = dict(DEFAULT_SETTINGS)
        if ch == 2:
            self.cfg["sensor"] = "off"
        self.on = False
        self.addr: Optional[str] = None
        self.seq = 0
        self.t_last: Optional[float] = None
        # sensor 2 stands a bit farther from the doors: weaker, slightly later, own clock
        self.gain, self.delay, self.clock = (1.0, 0.0, 1.0) if ch == 1 else (0.6, 0.012, 0.9995)

    def apply(self, other_addr: Optional[str]) -> str:
        c = self.cfg
        tag = "" if self.ch == 1 else "2"
        self.on = False
        self.addr = None
        off = f"#INFO{tag} sensor=%s chip_id=0x00 bus=none mode=- osr_p=1 osr_t=1 osr_h=0 iir=0 rate=0 " \
              f"conv_ms=0.00 p_lsb=1 T_lsb=1 H_lsb=0 ok=0 board=sim"
        if c["sensor"] == "off":
            return off % "off"
        sensor = "bmp581" if c["sensor"] == "auto" else c["sensor"]
        free = [a for a in self.PRESENT[sensor] if a != other_addr]
        addr = (free[0] if free else None) if c["addr"] == "auto" else c["addr"]
        if addr is None or addr not in free:
            return off % "none"
        sp = SPECS[sensor]
        c["osr_p"] = snap_down(int(c["osr_p"]), sp.osr)
        c["osr_t"] = snap_down(int(c["osr_t"]), sp.osr)
        c["iir"] = snap_down(int(c["iir"]), sp.iir)
        c["osr_h"] = snap_down(int(c["osr_h"]), sp.osr_h) if sp.osr_h else 0
        bmx = sensor in ("bmp280", "bme280")
        self.humidity = c["osr_h"] > 0
        conv = sp.conv_ms(c["osr_p"], c["osr_t"], c["osr_h"])
        if bmx:
            conv += 0.15  # I2C overhead between back-to-back forced conversions
        fmax = 1e3 / conv
        self.fs = (fmax if float(c["rate"]) <= 0 else min(float(c["rate"]), fmax * 0.93)) * self.clock
        self.sigma0 = sp.noise_pa(c["osr_p"], 0)
        k = int(c["iir"])
        self.a = 0.0 if k == 0 else ((k - 1) / k if bmx else k / (k + 1))
        self.p_lsb = 1 / 256 if bmx else 1 / 64
        self.T_lsb = 0.01 if bmx else 1 / 65536
        self.H_lsb = 1 / 1024 if sensor == "bme280" else 0.0
        self.y = None
        self.on = True
        self.addr = addr
        mode = "forced-timed" if float(c["rate"]) > 0 else ("forced-b2b" if bmx else "continuous")
        chip_id = {"bmp581": "0x50", "bmp280": "0x58", "bme280": "0x60"}[sensor]
        return (
            f"#INFO{tag} sensor={sp.name} chip_id={chip_id} "
            f"bus=sim addr={addr} mode={mode} osr_p={c['osr_p']} osr_t={c['osr_t']} osr_h={c['osr_h']} "
            f"iir={c['iir']} rate={float(c['rate']):g} "
            f"conv_ms={sp.conv_ms(c['osr_p'], c['osr_t'], c['osr_h']):.2f} "
            f"p_lsb={self.p_lsb:.10g} T_lsb={self.T_lsb:.10g} H_lsb={self.H_lsb:.10g} ok=1 board=sim"
        )

    def generate(self, t_now: float, doors: list[tuple[float, float]], rng) -> Optional[np.ndarray]:
        if self.t_last is None:
            self.t_last = t_now
        m = int((t_now - self.t_last) * self.fs) if self.on else 0
        if m <= 0:
            if not self.on:
                self.t_last = t_now
            return None
        t = self.t_last + np.arange(1, m + 1) / self.fs
        self.t_last = t[-1]
        x = 101325.0 + 0.3 * t / 60 + self.sigma0 * rng.standard_normal(m)
        if self.ch == 2:
            x += 4.0  # sensors differ by a few Pa
        for ts, amp in doors[-3:]:
            tau = t - ts - self.delay
            on = tau > 0
            x[on] += self.gain * amp * (1 - np.exp(-tau[on] / 0.05)) * np.exp(-tau[on] / 0.6)
        if self.a > 0:  # sensor IIR
            y = np.empty_like(x)
            prev = x[0] if self.y is None else self.y
            for i in range(m):
                prev = self.a * prev + (1 - self.a) * x[i]
                y[i] = prev
            self.y = prev
            x = y
        T = 22.5 + 0.01 * np.sin(t / 30) + 0.002 * rng.standard_normal(m)
        if self.humidity:
            RH = 45.0 + 0.5 * np.sin(t / 45) + 0.02 * rng.standard_normal(m)
            H = np.round(RH / self.H_lsb).astype(np.int64)
        else:
            H = np.full(m, -1, dtype=np.int64)
        rows = np.column_stack(
            [
                np.arange(self.seq, self.seq + m),
                (t * 1e6).astype(np.int64) & 0xFFFFFFFF,
                np.round(x / self.p_lsb).astype(np.int64),
                np.round(T / self.T_lsb).astype(np.int64),
                H,
            ]
        )
        self.seq += m
        return rows


class SimLink(Link):
    """Emulates the firmware with up to two sensors (see _SimSensor for what is on the bus).

    Honours sensor/osr/iir/rate: rate from the datasheet conversion times, white
    noise from the datasheet tables (IIR off), the sensor's first-order IIR
    applied on top, plus slow drift and door events every 4-8 s that both sensors see.
    """

    def __init__(self, init_commands: list[str]) -> None:
        super().__init__(init_commands)
        self.sensors = {1: _SimSensor(1), 2: _SimSensor(2)}
        self.streaming = False

    def _info(self, ch: int) -> None:
        other = self.sensors[3 - ch]
        self.on_message(self.sensors[ch].apply(other.addr if other.on else None))

    def _command(self, cmd: str) -> None:
        cmd = cmd.strip()
        if cmd == "s":
            self.streaming = True
            for ch in (1, 2):
                self.sensors[ch].seq = 0
                self._info(ch)
        elif cmd == "x":
            self.streaming = False
        elif cmd == "i":
            self._info(1)
            self._info(2)
        elif cmd == "scan":
            self.on_message("#FOUND sim bmp581@0x47 bmp581@0x46 bmp280@0x76 bme280@0x77")
        elif cmd.startswith("set"):
            ch = 2 if cmd.startswith("set2") else 1
            for k, v in parse_kv(cmd).items():
                self.sensors[ch].cfg[{"clk": "clk_khz"}.get(k, k)] = v
            self._info(ch)

    def run(self) -> None:
        rng = np.random.default_rng()
        self._info(1)
        self._info(2)
        t0 = time.perf_counter()
        next_door = 3.0
        doors: list[tuple[float, float]] = []
        asked = -clocksync.EVERY_S + clocksync.FIRST_S
        while not self._stop:
            while not self._cmds.empty():
                self._command(self._cmds.get())
            time.sleep(0.02)
            t_now = time.perf_counter() - t0
            if t_now - asked >= clocksync.EVERY_S and self.streaming:  # this board's crystal is 20 ppm slow
                asked = t_now
                self.on_clock(ClockReading(time.time() + 20e-6 * t_now, int(t_now * 1e6) & 0xFFFFFFFF, 2e-4))
            while t_now > next_door:
                doors.append((next_door, rng.choice([-1, 1]) * rng.uniform(2, 12)))
                next_door += rng.uniform(4, 8)
            for ch in (1, 2):
                rows = self.sensors[ch].generate(t_now, doors, rng)
                if rows is not None and self.streaming:
                    self.on_batch((ch, rows))
