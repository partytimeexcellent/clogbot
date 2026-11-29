"""Read one value from a printer over SNMP (v2c GET), for its total page count.

IPP has no page counter on most inkjets (the ET-2800 has none), but the standard
Printer MIB's ``prtMarkerLifeCount`` is widely supported. This is a minimal SNMP client:
one GET request over UDP, no MIB files and no dependency.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import socket
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

PAGE_COUNT_OID = "1.3.6.1.2.1.43.10.2.1.4.1.1"  # prtMarkerLifeCount.1.1: pages printed, ever
SNMP_PORT = 161

_INTEGER, _OCTETS, _NULL, _OID, _SEQUENCE = 0x02, 0x04, 0x05, 0x06, 0x30
_GET, _RESPONSE = 0xA0, 0xA2
_COUNTER32, _GAUGE32, _COUNTER64 = 0x41, 0x42, 0x46
_NO_SUCH = (0x80, 0x81, 0x82)  # noSuchObject, noSuchInstance, endOfMibView
_request_ids = itertools.count(1)


class SNMPError(Exception):
    pass


# ---------------------------------------------------------------- BER encoding


def _length(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _length(len(value)) + value


def _int(n: int) -> bytes:
    return _tlv(_INTEGER, n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=True))


def _oid(dotted: str) -> bytes:
    parts = [int(p) for p in dotted.split(".")]
    body = bytes([parts[0] * 40 + parts[1]])
    for p in parts[2:]:
        chunk = [p & 0x7F]
        p >>= 7
        while p:
            chunk.append(0x80 | (p & 0x7F))
            p >>= 7
        body += bytes(reversed(chunk))
    return _tlv(_OID, body)


def encode_get(oid: str, community: str, request_id: int) -> bytes:
    varbind = _tlv(_SEQUENCE, _oid(oid) + _tlv(_NULL, b""))
    pdu = _tlv(_GET, _int(request_id) + _int(0) + _int(0) + _tlv(_SEQUENCE, varbind))
    return _tlv(_SEQUENCE, _int(1) + _tlv(_OCTETS, community.encode()) + pdu)  # version 1 = v2c


# ---------------------------------------------------------------- BER decoding


def _read(data: bytes, pos: int) -> tuple[int, bytes, int]:
    """One TLV at ``pos``: (tag, value, position after it)."""
    try:
        tag = data[pos]
        n = data[pos + 1]
        pos += 2
        if n & 0x80:
            size = n & 0x7F
            n = int.from_bytes(data[pos : pos + size], "big")
            pos += size
    except IndexError:
        raise SNMPError("truncated SNMP response") from None
    if pos + n > len(data):
        raise SNMPError("truncated SNMP response")
    return tag, data[pos : pos + n], pos + n


def _children(data: bytes) -> list[tuple[int, bytes]]:
    out, pos = [], 0
    while pos < len(data):
        tag, value, pos = _read(data, pos)
        out.append((tag, value))
    return out


def decode_response(data: bytes, request_id: int) -> Any:
    """The value in a GetResponse: an int for numbers, bytes for strings, None if missing."""
    tag, body, _ = _read(data, 0)
    if tag != _SEQUENCE:
        raise SNMPError("not an SNMP message")
    parts = _children(body)
    if len(parts) != 3 or parts[2][0] != _RESPONSE:
        raise SNMPError("not an SNMP response")
    rid, status, _index, varbinds = _children(parts[2][1])
    if int.from_bytes(rid[1], "big", signed=True) != request_id:
        raise SNMPError("response to another request")
    if int.from_bytes(status[1], "big"):
        raise SNMPError(f"SNMP error status {int.from_bytes(status[1], 'big')}")
    [(_, varbind)] = _children(varbinds[1])
    _oid_tlv, (vtag, value) = _children(varbind)
    if vtag in _NO_SUCH or vtag == _NULL:
        return None
    if vtag == _INTEGER:
        return int.from_bytes(value, "big", signed=True)
    if vtag in (_COUNTER32, _GAUGE32, _COUNTER64, 0x43):  # 0x43: TimeTicks
        return int.from_bytes(value, "big")
    return value


# ---------------------------------------------------------------- transport


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.replies: asyncio.Queue[bytes] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.replies.put_nowait(data)

    def error_received(self, exc: Exception) -> None:
        self.replies.put_nowait(b"")  # e.g. ICMP port unreachable


async def get(host: str, oid: str, *, community: str = "public", port: int = SNMP_PORT,
              timeout: float = 2.0, tries: int = 2) -> Any:
    loop = asyncio.get_running_loop()
    try:
        transport, protocol = await loop.create_datagram_endpoint(
            _Protocol, remote_addr=(host, port), family=socket.AF_INET
        )
    except OSError as exc:
        raise SNMPError(f"cannot reach {host}: {exc}") from exc
    try:
        for _ in range(tries):
            request_id = next(_request_ids) & 0x7FFFFFFF
            transport.sendto(encode_get(oid, community, request_id))
            try:
                while True:
                    reply = await asyncio.wait_for(protocol.replies.get(), timeout)
                    if not reply:
                        raise SNMPError(f"{host} refused SNMP (is it turned off on the printer?)")
                    try:
                        return decode_response(reply, request_id)
                    except SNMPError as exc:
                        if "another request" not in str(exc):
                            raise
            except TimeoutError:
                continue
        raise SNMPError(f"no SNMP answer from {host} (it may be turned off on the printer)")
    finally:
        transport.close()


async def printer_page_count(printer: Any) -> int | None:
    """The page count of a configured printer (its address's host)."""
    host = urlsplit(printer.uri).hostname
    return await page_count(host) if host else None


async def page_count(host: str, **kw: Any) -> int | None:
    """Total pages the printer has printed, or None if it doesn't say."""
    value = await get(host, PAGE_COUNT_OID, **kw)
    return value if isinstance(value, int) and value >= 0 else None
