"""
Publishes the recorder's values over MQTT, by default in a way that Home Assistant finds by itself (no Qt).
Needs the package paho-mqtt.

    <topic>/<board>/state      every few seconds, JSON: {"pressure": 1013.251, "temperature": 22.41, ...}
    <topic>/<board>/status     online | offline (also when the recorder or its computer dies)
    homeassistant/...          description of the values for Home Assistant (retained)
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

from version import APP_VERSION

log = logging.getLogger("isobar_recorder")

DEFAULT_MQTT: dict[str, Any] = {
    "host": "",  # empty: off
    "port": 0,  # 0: 1883, with TLS 8883
    "user": "",
    "password_file": "",  # or the environment variable ISOBAR_MQTT_PASSWORD
    "tls": False,
    "topic": "isobar",
    "every_s": 10.0,
    "discovery": True,  # for Home Assistant
}

# key -> name, unit, device class, decimals
VALUES = {
    "pressure": ("Pressure", "hPa", "atmospheric_pressure", 3),
    "pressure_min": ("Pressure, lowest", "hPa", "atmospheric_pressure", 3),
    "pressure_max": ("Pressure, highest", "hPa", "atmospheric_pressure", 3),
    "temperature": ("Temperature", "°C", "temperature", 2),
    "humidity": ("Humidity", "%", "humidity", 1),
    "pressure2": ("Pressure, sensor 2", "hPa", "atmospheric_pressure", 3),
    "temperature2": ("Temperature, sensor 2", "°C", "temperature", 2),
    "humidity2": ("Humidity, sensor 2", "%", "humidity", 1),
    "rate": ("Sample rate", "Hz", "frequency", 1),
    "missed": ("Missed samples", None, None, 0),
}


def password(cfg: dict[str, Any]) -> Optional[str]:
    if cfg["password_file"]:
        with open(os.path.expanduser(cfg["password_file"]), encoding="utf-8") as f:
            return f.read().strip()
    return os.environ.get("ISOBAR_MQTT_PASSWORD")


class Publisher:
    """Connects in the background, again and again; what cannot be sent is dropped. The recording never waits for it."""

    def __init__(self, cfg: dict[str, Any], board_id: str, name: str, model: str) -> None:
        import paho.mqtt.client as paho

        self.cfg = {**DEFAULT_MQTT, **cfg}
        self.id = "".join(c for c in (board_id or name or "board").lower() if c.isalnum() or c in "-_")
        self.base = f"{self.cfg['topic']}/{self.id}"
        self.device = {"identifiers": [f"isobar_{self.id}"], "name": name or f"Isobar Logger {self.id[-4:]}",
                       "model": model, "manufacturer": "Isobar Logger", "sw_version": APP_VERSION}
        self._described: tuple[str, ...] = ()
        self._keys: tuple[str, ...] = ()
        self._up = False
        self._paho = paho
        self.client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=f"isobar-{self.id}")
        if self.cfg["user"]:
            self.client.username_pw_set(self.cfg["user"], password(self.cfg))
        if self.cfg["tls"]:
            self.client.tls_set()
        self.client.will_set(f"{self.base}/status", "offline", qos=1, retain=True)
        self.client.on_connect = self._connected
        self.client.on_disconnect = self._disconnected
        self.client.on_connect_fail = lambda *_: self._note("does not answer")
        self.client.reconnect_delay_set(1, 60)
        self._last_note = ""
        self.client.connect_async(self.cfg["host"], int(self.cfg["port"]) or (8883 if self.cfg["tls"] else 1883), keepalive=30)
        self.client.loop_start()

    def _note(self, text: str) -> None:
        if text != self._last_note:  # not with every attempt
            self._last_note = text
            log.info("MQTT server %s: %s", self.cfg["host"], text)

    def _connected(self, client: Any, _data: Any, _flags: Any, reason: Any, _props: Any) -> None:
        if reason.is_failure:
            self._note(f"refused the connection ({reason})")
            return
        self._note(f"connected, publishing {self.base}/state")
        self._up = True
        self._described = ()
        client.publish(f"{self.base}/status", "online", qos=1, retain=True)

    def _disconnected(self, _client: Any, _data: Any, _flags: Any, reason: Any, _props: Any) -> None:
        if self._up:
            self._note(f"connection lost ({reason})")
        self._up = False

    def publish(self, values: dict[str, float], saving: bool) -> None:
        if not self._up:
            return
        if self.cfg["discovery"] and self._described != tuple(values):
            self._describe(values)
        state: dict[str, Any] = {k: round(v, VALUES[k][3]) if VALUES[k][3] else int(v) for k, v in values.items()}
        state["saving"] = "ok" if saving else "failed"
        self.client.publish(f"{self.base}/state", json.dumps(state))

    def _describe(self, values: dict[str, float]) -> None:
        self._described = tuple(values)
        common = {"state_topic": f"{self.base}/state", "availability_topic": f"{self.base}/status", "device": self.device,
                  "expire_after": int(max(3 * float(self.cfg["every_s"]), 30))}
        for key in values:
            name, unit, kind, decimals = VALUES[key]
            d = {**common, "name": name, "unique_id": f"isobar_{self.id}_{key}", "value_template": f"{{{{ value_json.{key} }}}}",
                 "state_class": "measurement"}
            if unit:
                d.update(unit_of_measurement=unit, suggested_display_precision=min(decimals, 2))
            if kind:
                d["device_class"] = kind
            if key in ("rate", "missed"):
                d["entity_category"] = "diagnostic"
            self.client.publish(f"homeassistant/sensor/isobar_{self.id}/{key}/config", json.dumps(d), qos=1, retain=True)
        d = {**common, "name": "Recording", "unique_id": f"isobar_{self.id}_saving", "device_class": "problem",
             "value_template": "{{ value_json.saving }}", "payload_on": "failed", "payload_off": "ok", "entity_category": "diagnostic"}
        self.client.publish(f"homeassistant/binary_sensor/isobar_{self.id}/saving/config", json.dumps(d), qos=1, retain=True)

    def close(self) -> None:
        if self._up:
            self.client.publish(f"{self.base}/status", "offline", qos=1, retain=True).wait_for_publish(2)
        self.client.disconnect()
        self.client.loop_stop()
