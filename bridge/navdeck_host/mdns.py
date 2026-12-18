"""Find Home Assistant on the local network with mDNS (``_home-assistant._tcp``, J6).

Stdlib only. One query for the PTR record, sent from an ephemeral port to 224.0.0.251:5353
with the "unicast response" bit set. RFC 6762 §6.7 makes responders answer such a "legacy"
query by unicast to the sender's port, so NavDeck never binds 5353 or listens on the LAN:
the answers come back to the socket that asked, which Windows Firewall lets through without a
prompt (J25). Home Assistant's zeroconf answers with its PTR, SRV, TXT and A records; the TXT
record carries ``location_name``, ``version``, ``base_url`` / ``internal_url``.

:func:`discover` returns ``[{name, url, version, host, port}]``. :func:`parse_message` and
:func:`build_query` are pure, for the tests.
"""
from __future__ import annotations

import socket
import struct
import time
from typing import Any, Callable

SERVICE = "_home-assistant._tcp.local"
MDNS_ADDR = ("224.0.0.251", 5353)
T_A, T_PTR, T_TXT, T_SRV = 1, 12, 16, 33
QU = 0x8000  # "unicast response wanted" in the question's class field


def _name(labels: str) -> bytes:
    out = b""
    for part in labels.rstrip(".").split("."):
        raw = part.encode("utf-8")
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def build_query(service: str = SERVICE, qid: int = 0) -> bytes:
    """One question: PTR ``service``, class IN with the QU bit."""
    header = struct.pack("!HHHHHH", qid, 0, 1, 0, 0, 0)
    return header + _name(service) + struct.pack("!HH", T_PTR, 1 | QU)


def _read_name(msg: bytes, off: int, depth: int = 0) -> tuple[str, int]:
    """A (possibly compressed) domain name at ``off``: (name, offset after it)."""
    if depth > 20:
        raise ValueError("name pointer loop")
    labels: list[str] = []
    while True:
        if off >= len(msg):
            raise ValueError("name past the end")
        n = msg[off]
        if n == 0:
            return ".".join(labels), off + 1
        if n & 0xC0 == 0xC0:
            if off + 1 >= len(msg):
                raise ValueError("bad pointer")
            ptr = ((n & 0x3F) << 8) | msg[off + 1]
            rest, _ = _read_name(msg, ptr, depth + 1)
            if rest:
                labels.append(rest)
            return ".".join(labels), off + 2
        off += 1
        labels.append(msg[off:off + n].decode("utf-8", "replace"))
        off += n


def _txt(rdata: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    i = 0
    while i < len(rdata):
        n = rdata[i]
        item = rdata[i + 1:i + 1 + n].decode("utf-8", "replace")
        i += 1 + n
        if "=" in item:
            k, v = item.split("=", 1)
            out[k.lower()] = v
    return out


def parse_message(msg: bytes) -> list[dict[str, Any]]:
    """Every resource record in a DNS message: ``{name, type, ...}`` with the decoded data
    (``target`` for PTR, ``host``/``port`` for SRV, ``txt`` for TXT, ``address`` for A)."""
    if len(msg) < 12:
        return []
    _, flags, qd, an, ns, ar = struct.unpack("!HHHHHH", msg[:12])
    off = 12
    for _ in range(qd):
        _, off = _read_name(msg, off)
        off += 4
    records = []
    for _ in range(an + ns + ar):
        name, off = _read_name(msg, off)
        if off + 10 > len(msg):
            break
        rtype, _cls, _ttl, rdlen = struct.unpack("!HHIH", msg[off:off + 10])
        off += 10
        rdata_off, rdata = off, msg[off:off + rdlen]
        off += rdlen
        rec: dict[str, Any] = {"name": name, "type": rtype}
        if rtype == T_PTR:
            rec["target"] = _read_name(msg, rdata_off)[0]
        elif rtype == T_SRV and rdlen >= 7:
            rec["port"] = struct.unpack("!H", rdata[4:6])[0]
            rec["host"] = _read_name(msg, rdata_off + 6)[0]
        elif rtype == T_TXT:
            rec["txt"] = _txt(rdata)
        elif rtype == T_A and rdlen == 4:
            rec["address"] = socket.inet_ntoa(rdata)
        records.append(rec)
    return records


def instances(records: list[dict[str, Any]], service: str = SERVICE) -> list[dict[str, Any]]:
    """Home Assistant instances from the records of one or more answers."""
    svc = service.lower()
    ptrs = [r["target"] for r in records if r["type"] == T_PTR and r["name"].lower() == svc]
    by_name: dict[str, dict[int, list[dict[str, Any]]]] = {}
    for r in records:
        by_name.setdefault(r["name"].lower(), {}).setdefault(r["type"], []).append(r)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for inst in dict.fromkeys(ptrs):
        recs = by_name.get(inst.lower(), {})
        txt: dict[str, str] = {}
        for r in recs.get(T_TXT, []):
            txt.update(r["txt"])
        srv = (recs.get(T_SRV) or [{}])[0]
        host, port = srv.get("host", ""), srv.get("port", 8123)
        addr = next((r["address"] for r in by_name.get(host.lower(), {}).get(T_A, [])), "")
        url = txt.get("internal_url") or txt.get("base_url") or ""
        if not url and (addr or host):
            url = f"http://{addr or host}:{port}"
        url = url.rstrip("/")
        if not url or url in seen:
            continue
        seen.add(url)
        label = txt.get("location_name") or inst.split("._home-assistant")[0]
        out.append({"name": label, "url": url, "version": txt.get("version") or None,
                    "host": host.rstrip(".") or None, "address": addr or None, "port": port})
    return out


def local_ipv4() -> list[str]:
    """This PC's IPv4 addresses to ask from: every LAN adapter, not loopback and not
    link-local (169.254.x: a USB network link such as the TomTom's, never a home network)."""
    try:
        found = {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None,
                                                       socket.AF_INET)}
    except OSError:
        found = set()
    return sorted(a for a in found if not a.startswith(("127.", "169.254.")))


def _open(addr: str | None) -> Any:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        if addr:  # leave through this adapter; Windows otherwise picks one (often a VPN)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(addr))
            sock.bind((addr, 0))
    except OSError:
        sock.close()
        raise
    return sock


def discover(timeout: float = 2.0, *, sock_factory: Callable[[str | None], Any] | None = None,
             addresses: list[str] | None = None,
             clock: Callable[[], float] = time.monotonic) -> list[dict[str, Any]]:
    """Ask on every adapter (and again after half the time, for a responder that missed
    it), collect answers for ``timeout`` seconds. Never raises on network trouble: ``[]``."""
    import select
    factory = sock_factory or _open
    addrs: list[str | None] = list(addresses if addresses is not None else local_ipv4()) \
        or [None]
    socks = []
    for a in addrs:
        try:
            socks.append(factory(a))
        except OSError:
            continue
    if not socks:
        return []
    records: list[dict[str, Any]] = []
    query = build_query()

    def ask() -> None:
        for s in list(socks):
            try:
                s.sendto(query, MDNS_ADDR)
            except OSError:
                pass  # an adapter without a route for multicast: the others still ask
    try:
        ask()
        end = clock() + timeout
        resent = False
        while True:
            left = end - clock()
            if left <= 0:
                break
            if not resent and left < timeout / 2:
                resent = True
                ask()
            try:
                ready, _, _ = select.select(socks, [], [], min(left, timeout / 4))
            except (OSError, ValueError):
                break
            for s in ready:
                try:
                    data, _ = s.recvfrom(9000)
                    records += parse_message(data)
                except (OSError, ValueError, struct.error, IndexError):
                    continue
    finally:
        for s in socks:
            s.close()
    return instances(records)
