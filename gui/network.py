"""
Boards on the network: addresses and the search for them (no Qt; the settings section is in wifi.py).

Once a board is on the network it answers there with the same protocol as on USB (firmware/src/net.h), on
TCP port 5810. It is found by a UDP broadcast ("ISOBAR?"), so its address may change. That only reaches
boards on the same local network as this computer.
"""

from __future__ import annotations

import ipaddress
import re
import select
import socket
import time

PORT = 5810


# ---------------------------------------------------------------------- addresses


def is_address(text: str) -> bool:
    """Whether the port box holds a network address (192.168.1.20, name.local, host:port)."""
    if re.fullmatch(r"COM\d+", text, re.I) or text.startswith("/"):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(:\d+)?|[A-Za-z0-9-]+:\d+|localhost", text))


def split_address(text: str) -> tuple[str, int]:
    host, _, port = text.partition(":")
    return host, int(port) if port else PORT


def parse_kv(line: str) -> dict[str, str]:
    return dict(kv.split("=", 1) for kv in line.split()[1:] if "=" in kv)


def to_hex(text: str) -> str:
    return text.encode("utf-8").hex().upper() or "-"


def from_hex(text: str) -> str:
    try:
        return "" if text == "-" else bytes.fromhex(text).decode("utf-8", errors="replace")
    except ValueError:
        return ""


# ------------------------------------------------------------------ finding boards


def _local_addresses() -> list[str]:
    """One address per network adapter: a broadcast only leaves through the adapter it is bound to."""
    try:
        found = {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        found = set()
    return sorted(a for a in found if not ipaddress.ip_address(a).is_loopback) or [""]


def discover(timeout: float = 0.8, targets: tuple[str, ...] = ("255.255.255.255",)) -> list[dict[str, str]]:
    """Boards that answer on the local network: dicts with ip, port, id, board."""
    socks = []
    for address in _local_addresses():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind((address, 0))
            socks.append(s)
        except OSError:
            s.close()
    boards: dict[str, dict[str, str]] = {}
    try:
        end = time.monotonic() + timeout
        again = 0.0
        while (now := time.monotonic()) < end:
            if now >= again:  # UDP may get lost: ask more than once
                again = now + timeout / 3
                for s in socks:
                    for t in targets:
                        try:
                            s.sendto(b"ISOBAR?\n", (t, PORT))
                        except OSError:
                            pass  # adapter without a connection
            for s in select.select(socks, [], [], min(end, again) - now if min(end, again) > now else 0)[0]:
                try:
                    data, (ip, _) = s.recvfrom(256)
                except OSError:
                    continue
                line = data.decode(errors="replace").strip()
                if line.startswith("#HELLO isobar"):
                    b = parse_kv(line)
                    if b.get("id"):
                        boards[b["id"]] = {"ip": ip, "port": b.get("port", str(PORT)), "id": b["id"],
                                           "board": b.get("board", "")}
    finally:
        for s in socks:
            s.close()
    return list(boards.values())


def address_text(board: dict[str, str]) -> str:
    return board["ip"] + ("" if board["port"] == str(PORT) else f":{board['port']}")
