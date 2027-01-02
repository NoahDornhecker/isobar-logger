"""
Isobar Logger without a window: records one board for weeks, e.g. on a Raspberry Pi, and optionally publishes its
values over MQTT (Home Assistant).

    python recorder.py                                  # the first board on USB
    python recorder.py --port /dev/ttyACM0 --name Attic --folder /data/isobar
    python recorder.py --port 192.168.1.20 --finished parquet --mqtt homeassistant.local
    python recorder.py --config recorder.toml           # everything else, see recorder.example.toml

The files are the same as the viewer's auto-save, with the same care (recording.py), and open there. It needs only
numpy and pyserial (requirements-recorder.txt), no Qt. A board that is unplugged or switched off is looked for
until it is back. Ctrl+C or SIGTERM ends it and closes the files.

Exit code: 0 ended on request and everything is saved, 1 samples could not be saved, 2 wrong options.
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import queue
import signal
import sys
import threading
import time
from typing import Any, Optional

import numpy as np
import serial.tools.list_ports

import boards
import clocksync
import network
from correction import Correction
from dropouts import Dropouts
from links import DEFAULT_SETTINGS, ESPRESSIF_VID, Link, SerialLink, WifiLink, parse_kv, settings_to_command, settings_to_command2
from mqtt import DEFAULT_MQTT, Publisher
from pulses import sample_rate
from recording import AutoSaver, default_folder
from store import RAW_KEYS, DataStore, TimeBase, to_columns
from version import APP_VERSION

log = logging.getLogger("isobar_recorder")

USB_VIDS = (0x16C0, 0x2E8A, ESPRESSIF_VID)  # Teensy, Pico, XIAO
RETRY_S = 5.0  # between attempts to connect
SILENT_S = 30.0  # no samples for this long although a sensor answers: connect anew
KEEP_S = 120.0  # samples stay in memory this long (and until they are on the disk)

DEFAULTS: dict[str, Any] = {
    "port": "auto",  # serial port, network address, "auto" (first board on USB) or "simulator"
    "name": "",  # of the board: part of the file names and the header
    "folder": "",  # empty: "Isobar logs" in the documents folder
    "every_h": 1,  # new file every ... hours
    "finished": "gz",  # finished files: csv | gz | parquet
}


def find_port() -> Optional[str]:
    return next((p.device for p in sorted(serial.tools.list_ports.comports(), key=lambda p: p.device) if p.vid in USB_VIDS), None)


class Recorder:
    """All work is done in run(), in one thread; the link and the file writer have threads of their own."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = {**DEFAULTS, **cfg}
        self.sensor = {**DEFAULT_SETTINGS, **cfg.get("sensor", {})}
        self.mqtt_cfg = {**DEFAULT_MQTT, **cfg.get("mqtt", {})}
        self.corrections = {ch: Correction(**cfg.get(key, {})) for ch, key in ((1, "correction"), (2, "correction2"))}
        self.saver = AutoSaver()
        folder = self.cfg["folder"] and os.path.normpath(os.path.expanduser(self.cfg["folder"]))
        self.saver.configure({"folder": folder, "every_h": self.cfg["every_h"],
                              "compress": self.cfg["finished"] == "gz", "parquet": self.cfg["finished"] == "parquet"})
        self.saver.notes = {ch: c.header_lines() for ch, c in self.corrections.items()}
        self.stores = {1: DataStore(RAW_KEYS), 2: DataStore(RAW_KEYS)}
        self.dropouts = {1: Dropouts(), 2: Dropouts()}
        self.infos: dict[int, dict[str, str]] = {1: {}, 2: {"sensor": "off"}}
        self.timebase = TimeBase()
        self.last_seq: dict[int, int] = {}
        self.inbox: "queue.Queue[tuple[str, Any]]" = queue.Queue()
        self.link: Optional[Link] = None
        self.thread: Optional[threading.Thread] = None
        self.publisher: Optional[Publisher] = None
        self._stop = threading.Event()
        self._heard = 0.0  # monotonic time of the last samples
        self._told: dict[str, str] = {}
        self._published: dict[int, float] = {1: -math.inf, 2: -math.inf}  # record time up to which values went out

    def stop(self, *_args: Any) -> None:
        self._stop.set()

    def _tell(self, about: str, text: str, level: int = logging.INFO) -> None:
        """Log, but not the same thing again and again."""
        if self._told.get(about) != text:
            self._told[about] = text
            if text:
                log.log(level, text)

    # ---- connection ----------------------------------------------------------

    def _connect(self) -> None:
        port = self.cfg["port"]
        config = [settings_to_command(self.sensor), settings_to_command2(self.sensor)]
        init = [*config, "s"]
        board_id = ""
        if port == "simulator":
            from simulator import SimLink

            link: Link = SimLink(init)
        elif network.is_address(port):
            link = WifiLink(port, config, init, self.saver.board[0])
        else:
            if port == "auto":
                port = find_port()
                if port is None:
                    self._tell("link", "No board on USB. Waiting for one …", logging.WARNING)
                    return
            board_id = boards.read_id(port)
            link = SerialLink(port, init)
        self._set_board(board_id)
        if self.stores[1].n or self.stores[2].n:  # go on behind the samples so far
            ends = [float(s.get("t", -1)[0]) for s in self.stores.values() if s.n]
            self.timebase = TimeBase(max(ends), self.timebase.midnight)
        self.last_seq.clear()
        for name in ("batch", "message", "failed", "linked", "clock"):
            setattr(link, "on_" + name, lambda *a, _name=name, _link=link: self.inbox.put((_name, _link, a)))
        self._heard = time.monotonic()
        self.link = link
        self.thread = threading.Thread(target=link.run, daemon=True, name="link")
        self.thread.start()
        self._tell("link", f"Connecting to {port}")

    def _disconnect(self) -> None:
        if self.link is not None and self.thread is not None:
            self.link.stop()
            self.thread.join(4)
            self._work_off()
        self.link = self.thread = None

    def _set_board(self, board_id: str) -> None:
        if board_id or not self.saver.board[0]:
            self.saver.board = (board_id, boards.clean(self.cfg["name"]))

    # ---- what the link reports -----------------------------------------------

    def _work_off(self) -> None:
        while True:
            try:
                name, link, args = self.inbox.get_nowait()
            except queue.Empty:
                return
            if link is self.link:
                getattr(self, "_on_" + name)(*args)

    def _on_batch(self, batch: tuple[int, np.ndarray]) -> None:
        ch, rows = batch
        self._heard = time.monotonic()
        if ch in self.last_seq and rows[0, 0] < self.last_seq[ch]:  # streaming was started again
            self.timebase.new_run()
            self.last_seq.clear()
        self.last_seq[ch] = int(rows[-1, 0])
        self.stores[ch].extend(to_columns(rows, self.infos[ch], *self.timebase.unwrap(ch, rows[:, 1])))

    def _on_message(self, line: str) -> None:
        log.debug(line)
        if line.startswith("#INFO"):
            self._save()  # the rows so far belong to the description so far
            ch, info = (2 if line.startswith("#INFO2") else 1), parse_kv(line)
            self.infos[ch] = info
            if info.get("ok") == "1":
                self._tell(f"sensor{ch}", f"Sensor {ch}: {info.get('sensor')} on {info.get('board')}, "
                                          f"{info.get('conv_ms')} ms per conversion, firmware {info.get('fw', '1.0.0 or older')}")
            elif ch == 1:
                self._tell("sensor1", "No sensor answers. The board keeps looking for one.", logging.WARNING)
            if ch == 1:
                self._start_mqtt(info.get("board", ""))
        elif line.startswith("#HELLO"):
            self._save()
            self._set_board(parse_kv(line).get("id", ""))
        elif line.startswith("#RESTART"):
            self._save()
            self.timebase.new_run()
            self.last_seq.clear()
        elif line.startswith("#ERR"):
            log.warning("Board: %s", line[4:].strip())

    def _on_failed(self, why: str) -> None:
        self._tell("link", f"{why}. Trying again …", logging.WARNING)

    def _on_linked(self, up: bool, address: str) -> None:
        self._heard = time.monotonic()
        self._tell("link", f"Connected to {address} again" if up else f"Connection to {address} lost. Trying again …",
                   logging.INFO if up else logging.WARNING)

    def _on_clock(self, reading: clocksync.ClockReading) -> None:
        t, midnight = self.timebase.time_of(reading.raw), self.timebase.midnight
        if t is not None and midnight is not None:
            self.saver.add_events([clocksync.event(t, reading.pc - midnight - t, reading.error)], midnight)

    # ---- files ---------------------------------------------------------------

    def _save(self, now: bool = False) -> None:
        self.saver.write(self.stores, self.infos, self.timebase.midnight, now)
        text, ok = self.saver.status()
        if not ok:
            self._tell("files", f"{text}. The samples stay in memory until it works again.", logging.ERROR)
        elif self.saver.paths[1]:
            self._tell("files", f"Writing {self.saver.paths[1]}")

    def _trim(self) -> None:
        """Forget old samples that are certainly on the disk."""
        for ch, s in self.stores.items():
            self.dropouts[ch].update(s)
        cut = {1: 0, 2: 0}
        for ch, s in self.stores.items():
            if s.n:
                cut[ch] = min(s.index_at(float(s.get("t", -1)[0]) - KEEP_S), self.saver.synced[ch])
        if max(cut.values()) < 30_000:
            return
        for ch, s in self.stores.items():
            s.drop_front(cut[ch])
            self.dropouts[ch].shift(cut[ch])
        self.saver.shift(cut[1], cut[2])

    # ---- MQTT ----------------------------------------------------------------

    def _start_mqtt(self, model: str) -> None:
        if self.publisher is None and self.mqtt_cfg["host"]:
            try:
                self.publisher = Publisher(self.mqtt_cfg, *self.saver.board, model)
            except (ImportError, OSError, ValueError) as exc:  # no reason not to record
                why = "pip install paho-mqtt" if isinstance(exc, ImportError) else exc
                log.error("No MQTT: %s", why)
                self.mqtt_cfg["host"] = ""

    def values(self) -> dict[str, float]:
        """Of the samples since the last call."""
        out: dict[str, float] = {}
        for ch, s in self.stores.items():
            if not s.n:
                continue
            i = s.index_at(np.nextafter(self._published[ch], math.inf))
            if i >= s.n:
                continue
            self._published[ch] = float(s.get("t", -1)[0])
            p = self.corrections[ch].apply(s.get("p", i), s.get("T", i)) / 100
            tag = "" if ch == 1 else "2"
            out["pressure" + tag] = float(np.mean(p))
            if ch == 1:
                out["pressure_min"], out["pressure_max"] = float(np.min(p)), float(np.max(p))
            out["temperature" + tag] = float(np.mean(s.get("T", i)))
            rh = s.get("RH", i)
            if np.isfinite(rh).any():
                out["humidity" + tag] = float(np.nanmean(rh))
        if "pressure" in out:
            rate = sample_rate(self.stores[1])
            if math.isfinite(rate):
                out["rate"] = rate
            out["missed"] = sum(d.missed + d.lost for d in self.dropouts.values())
        return out

    # ---- main loop -----------------------------------------------------------

    def run(self) -> int:
        log.info("Isobar Logger recorder %s. Files go to %s", APP_VERSION, self.saver.folder)
        next_try = next_save = 0.0
        next_values = time.monotonic() + float(self.mqtt_cfg["every_s"])
        while not self._stop.is_set():
            now = time.monotonic()
            if self.link is None and now >= next_try:
                next_try = now + RETRY_S
                self._connect()
            self._work_off()
            if self.thread is not None and not self.thread.is_alive():
                self._work_off()
                self.link = self.thread = None
                next_try = now + RETRY_S
            elif self.link is not None and isinstance(self.link, SerialLink) and now - self._heard > SILENT_S \
                    and self.infos[1].get("ok") != "0":
                self._tell("link", "The board has stopped sending. Connecting anew …", logging.WARNING)
                self._disconnect()
            if now >= next_save:
                next_save = now + 1.0
                self._save()
                self._trim()
            if now >= next_values:
                next_values = now + float(self.mqtt_cfg["every_s"])
                values = self.values() if self.publisher is not None else {}
                if values and self.publisher is not None:
                    self.publisher.publish(values, self.saver.error is None)
            self._stop.wait(0.05)
        return self._end()

    def _end(self) -> int:
        log.info("Closing the files …")
        self._disconnect()
        self._save(now=True)
        end = time.monotonic() + 10  # once more, in case the drive has just come back
        while any(self.saver.missing()) and not self.saver.stuck and time.monotonic() < end:
            self.saver.flush(0.5)
            self._save()
        self.saver.flush(10)
        samples, events = self.saver.missing()
        self.saver.close()
        if self.publisher is not None:
            self.publisher.close()
        if samples:
            log.error("%d samples could not be saved: %s", samples, self.saver.error)
            return 1
        log.info("Everything is saved.")
        return 0


def read_config(path: str) -> dict[str, Any]:
    import tomllib  # Python 3.11

    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    known = {"": {**DEFAULTS, "sensor": {}, "mqtt": {}, "correction": {}, "correction2": {}}, "sensor": DEFAULT_SETTINGS,
             "mqtt": DEFAULT_MQTT, "correction": Correction._fields, "correction2": Correction._fields}
    for section, allowed in known.items():
        for key in cfg.get(section, {}) if section else cfg:
            if key not in allowed:
                raise ValueError(f"unknown entry “{section + '.' if section else ''}{key}”")
    return cfg


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="settings file (TOML); the options below go before it")
    parser.add_argument("--port", help="serial port, network address, auto or simulator")
    parser.add_argument("--name", help="name of the board, for the files")
    parser.add_argument("--folder", help=f"where the files go (default: {default_folder()})")
    parser.add_argument("--every-h", type=float, choices=(1, 6, 24), help="a new file every 1, 6 or 24 hours")
    parser.add_argument("--finished", choices=("csv", "gz", "parquet"), help="what becomes of finished files (default: gz)")
    parser.add_argument("--mqtt", metavar="HOST", help="publish to this MQTT server")
    parser.add_argument("--verbose", action="store_true", help="log everything the board says")
    parser.add_argument("--version", action="version", version=f"Isobar Logger recorder {APP_VERSION}")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = read_config(args.config) if args.config else {}
        for key in ("port", "name", "folder", "every_h", "finished"):
            if getattr(args, key) is not None:
                cfg[key] = getattr(args, key)
        if args.mqtt:
            cfg["mqtt"] = {**cfg.get("mqtt", {}), "host": args.mqtt}
        if cfg.get("finished", "gz") not in ("csv", "gz", "parquet"):
            raise ValueError("finished must be csv, gz or parquet")
        if cfg.get("finished") == "parquet":
            import parquet

            if not parquet.available():
                raise ValueError("Parquet needs the package pyarrow: pip install pyarrow")
        recorder = Recorder(cfg)
    except (OSError, ValueError, TypeError) as exc:
        print(f"recorder.py: {exc}", file=sys.stderr)
        return 2
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), recorder.stop)
    return recorder.run()


if __name__ == "__main__":
    sys.exit(main())
