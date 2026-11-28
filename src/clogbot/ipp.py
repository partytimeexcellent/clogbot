"""A small async IPP client (RFC 8010/8011): just the operations ClogBot needs.

It talks to printers directly (``ipp://`` / ``ipps://``) and to CUPS, including CUPS on a
unix socket (``ipp+unix:///run/cups/cups.sock/printers/<queue>``).
"""

from __future__ import annotations

import itertools
import socket
import ssl
import struct
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import quote, unquote, urlsplit

import aiohttp

# Operations
PRINT_JOB = 0x0002
VALIDATE_JOB = 0x0004
CANCEL_JOB = 0x0008
GET_JOB_ATTRIBUTES = 0x0009
GET_PRINTER_ATTRIBUTES = 0x000B
IDENTIFY_PRINTER = 0x003C

# Delimiter tags
TAG_OPERATION = 0x01
TAG_JOB = 0x02
TAG_END = 0x03
TAG_PRINTER = 0x04
TAG_UNSUPPORTED = 0x05

# Value tags
TAG_UNSUPPORTED_VALUE = 0x10
TAG_UNKNOWN = 0x12
TAG_NO_VALUE = 0x13
TAG_INTEGER = 0x21
TAG_BOOLEAN = 0x22
TAG_ENUM = 0x23
TAG_OCTET = 0x30
TAG_DATETIME = 0x31
TAG_RESOLUTION = 0x32
TAG_RANGE = 0x33
TAG_BEGIN_COLLECTION = 0x34
TAG_TEXT_LANG = 0x35
TAG_NAME_LANG = 0x36
TAG_END_COLLECTION = 0x37
TAG_TEXT = 0x41
TAG_NAME = 0x42
TAG_KEYWORD = 0x44
TAG_URI = 0x45
TAG_CHARSET = 0x47
TAG_LANGUAGE = 0x48
TAG_MIME = 0x49
TAG_MEMBER_NAME = 0x4A

JOB_STATES = {
    3: "pending",
    4: "pending-held",
    5: "processing",
    6: "processing-stopped",
    7: "canceled",
    8: "aborted",
    9: "completed",
}
JOB_FINAL_STATES = {"canceled", "aborted", "completed"}
PRINTER_STATES = {3: "idle", 4: "processing", 5: "stopped"}

_request_ids = itertools.count(1)


class IPPError(Exception):
    """The request failed: network, HTTP or IPP status."""

    def __init__(self, message: str, status: int | None = None, http_status: int | None = None):
        self.status = status
        self.http_status = http_status
        super().__init__(message)

    @property
    def not_found(self) -> bool:
        """Nothing at this path: the printer itself may be at another one."""
        return self.http_status in (400, 404) or self.status in (0x0400, 0x0406)


@dataclass
class Collection:
    """An IPP collection value (e.g. ``media-col``)."""

    members: dict[str, Any] = field(default_factory=dict)


@dataclass
class Attr:
    """An attribute to send. ``value`` may be a single value or a list (1setOf)."""

    name: str
    tag: int
    value: Any


@dataclass
class Response:
    status: int
    request_id: int
    operation: dict[str, Any]
    groups: list[tuple[int, dict[str, Any]]]

    @property
    def ok(self) -> bool:
        return self.status < 0x0100

    def group(self, tag: int) -> dict[str, Any]:
        """The first attribute group with this delimiter tag, or an empty dict."""
        for gtag, attrs in self.groups:
            if gtag == tag:
                return attrs
        return {}

    @property
    def printer(self) -> dict[str, Any]:
        return self.group(TAG_PRINTER)

    @property
    def job(self) -> dict[str, Any]:
        return self.group(TAG_JOB)


# ---------------------------------------------------------------- encoding


def _encode_value(tag: int, value: Any) -> bytes:
    if tag in (TAG_INTEGER, TAG_ENUM):
        return struct.pack(">i", int(value))
    if tag == TAG_BOOLEAN:
        return b"\x01" if value else b"\x00"
    if tag == TAG_RANGE:
        lo, hi = value
        return struct.pack(">ii", lo, hi)
    if tag == TAG_RESOLUTION:
        x, y, units = value
        return struct.pack(">iib", x, y, units)
    if tag in (TAG_NO_VALUE, TAG_UNKNOWN, TAG_UNSUPPORTED_VALUE):
        return b""
    if isinstance(value, bytes):
        return value
    return str(value).encode("utf-8")


def _encode_attr(name: str, tag: int, value: Any) -> bytes:
    values = value if isinstance(value, list) else [value]
    out = bytearray()
    for i, v in enumerate(values):
        attr_name = name.encode() if i == 0 else b""
        if tag == TAG_BEGIN_COLLECTION:
            out += struct.pack(">bH", TAG_BEGIN_COLLECTION, len(attr_name)) + attr_name + struct.pack(">H", 0)
            out += _encode_collection(v)
            out += struct.pack(">bHH", TAG_END_COLLECTION, 0, 0)
        else:
            data = _encode_value(tag, v)
            out += struct.pack(">bH", tag, len(attr_name)) + attr_name + struct.pack(">H", len(data)) + data
    return bytes(out)


def _encode_collection(col: Collection) -> bytes:
    out = bytearray()
    for member, (tag, value) in col.members.items():
        name = member.encode()
        out += struct.pack(">bHH", TAG_MEMBER_NAME, 0, len(name)) + name
        values = value if isinstance(value, list) else [value]
        for v in values:
            if tag == TAG_BEGIN_COLLECTION:
                out += struct.pack(">bHH", TAG_BEGIN_COLLECTION, 0, 0)
                out += _encode_collection(v)
                out += struct.pack(">bHH", TAG_END_COLLECTION, 0, 0)
            else:
                data = _encode_value(tag, v)
                out += struct.pack(">bHH", tag, 0, len(data)) + data
    return bytes(out)


def encode_request(
    operation: int,
    printer_uri: str,
    *,
    operation_attrs: Iterable[Attr] = (),
    job_attrs: Iterable[Attr] = (),
    request_id: int | None = None,
) -> bytes:
    rid = request_id if request_id is not None else next(_request_ids)
    out = bytearray(struct.pack(">bbhi", 2, 0, operation, rid))
    out += bytes([TAG_OPERATION])
    out += _encode_attr("attributes-charset", TAG_CHARSET, "utf-8")
    out += _encode_attr("attributes-natural-language", TAG_LANGUAGE, "en")
    out += _encode_attr("printer-uri", TAG_URI, printer_uri)
    for a in operation_attrs:
        out += _encode_attr(a.name, a.tag, a.value)
    job_attrs = list(job_attrs)
    if job_attrs:
        out += bytes([TAG_JOB])
        for a in job_attrs:
            out += _encode_attr(a.name, a.tag, a.value)
    out += bytes([TAG_END])
    return bytes(out)


# ---------------------------------------------------------------- decoding


def _decode_value(tag: int, data: bytes) -> Any:
    if tag in (TAG_INTEGER, TAG_ENUM):
        return struct.unpack(">i", data)[0]
    if tag == TAG_BOOLEAN:
        return data != b"\x00"
    if tag == TAG_RANGE:
        return struct.unpack(">ii", data)
    if tag == TAG_RESOLUTION:
        return struct.unpack(">iib", data)
    if tag in (TAG_NO_VALUE, TAG_UNKNOWN, TAG_UNSUPPORTED_VALUE):
        return None
    if tag in (TAG_TEXT_LANG, TAG_NAME_LANG):
        (lang_len,) = struct.unpack(">H", data[:2])
        (text_len,) = struct.unpack(">H", data[2 + lang_len : 4 + lang_len])
        return data[4 + lang_len : 4 + lang_len + text_len].decode("utf-8", "replace")
    if tag in (TAG_OCTET, TAG_DATETIME):
        return data
    return data.decode("utf-8", "replace")


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise IPPError("truncated IPP response")
        chunk = self.data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return struct.unpack(">H", self.take(2))[0]

    def peek(self) -> int:
        if self.pos >= len(self.data):
            raise IPPError("truncated IPP response")
        return self.data[self.pos]


def _add(attrs: dict[str, Any], name: str, value: Any, additional: bool) -> None:
    if additional and name in attrs:
        current = attrs[name]
        if isinstance(current, list):
            current.append(value)
        else:
            attrs[name] = [current, value]
    else:
        attrs[name] = value


def _read_collection(r: _Reader) -> dict[str, Any]:
    members: dict[str, Any] = {}
    member: str | None = None
    while True:
        tag = r.u8()
        name_len = r.u16()
        r.take(name_len)
        value_len = r.u16()
        value = r.take(value_len)
        if tag == TAG_END_COLLECTION:
            return members
        if tag == TAG_MEMBER_NAME:
            member = value.decode()
            continue
        if member is None:
            raise IPPError("collection value without member name")
        decoded = _read_collection(r) if tag == TAG_BEGIN_COLLECTION else _decode_value(tag, value)
        _add(members, member, decoded, additional=member in members)


def decode_response(data: bytes) -> Response:
    r = _Reader(data)
    r.take(2)  # version
    status = r.u16()
    request_id = struct.unpack(">i", r.take(4))[0]
    groups: list[tuple[int, dict[str, Any]]] = []
    current: dict[str, Any] | None = None
    last_name: str | None = None
    while True:
        tag = r.u8()
        if tag == TAG_END:
            break
        if tag < 0x10:
            current = {}
            groups.append((tag, current))
            last_name = None
            continue
        if current is None:
            raise IPPError("attribute outside a group")
        name_len = r.u16()
        name = r.take(name_len).decode()
        value_len = r.u16()
        value_bytes = r.take(value_len)
        additional = name_len == 0
        if additional:
            if last_name is None:
                raise IPPError("additional value without attribute")
            name = last_name
        last_name = name
        if tag == TAG_BEGIN_COLLECTION:
            value = _read_collection(r)
        else:
            value = _decode_value(tag, value_bytes)
        _add(current, name, value, additional)
    operation = next((g for t, g in groups if t == TAG_OPERATION), {})
    return Response(status=status, request_id=request_id, operation=operation, groups=groups)


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


# ---------------------------------------------------------------- transport


@dataclass(frozen=True)
class Endpoint:
    """Where to send the HTTP POST, and the ``printer-uri`` to put in the request."""

    http_url: str
    printer_uri: str
    unix_socket: str | None = None
    tls: bool = False

    @classmethod
    def parse(cls, uri: str) -> "Endpoint":
        parts = urlsplit(uri)
        if parts.scheme in ("ipp", "ipps"):
            tls = parts.scheme == "ipps"
            port = parts.port or 631
            host = parts.hostname or ""
            if ":" in host:  # IPv6 literal
                host = f"[{host}]"
            http = f"{'https' if tls else 'http'}://{host}:{port}{parts.path or '/'}"
            return cls(http_url=http, printer_uri=uri, tls=tls)
        if parts.scheme == "ipp+unix":
            # ipp+unix:///run/cups/cups.sock/printers/name  (socket path ends at ".sock")
            path = unquote(parts.path)
            sock, sep, rest = path.partition(".sock")
            if not sep:
                raise ValueError(f"ipp+unix URI must contain a .sock path: {uri!r}")
            resource = rest or "/"
            return cls(
                http_url=f"http://localhost{quote(resource)}",
                printer_uri=f"ipp://localhost{quote(resource)}",
                unix_socket=sock + sep,
            )
        raise ValueError(f"unsupported URI scheme: {uri!r}")


def _insecure_ssl() -> ssl.SSLContext:
    # Printers use self-signed certificates. ipps still gives encryption on the wire.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class IPPClient:
    def __init__(self, uri: str, *, timeout: float = 20, requesting_user: str = "clogbot"):
        self.endpoint = Endpoint.parse(uri)
        self.timeout = timeout
        self.user = requesting_user

    async def request(
        self,
        operation: int,
        *,
        operation_attrs: Iterable[Attr] = (),
        job_attrs: Iterable[Attr] = (),
        document: bytes | None = None,
    ) -> Response:
        op_attrs = [Attr("requesting-user-name", TAG_NAME, self.user), *operation_attrs]
        body = encode_request(
            operation, self.endpoint.printer_uri, operation_attrs=op_attrs, job_attrs=job_attrs
        )
        if document is not None:
            body += document
        try:
            status, data = await self._post(body)
            if status == 426 and not self.endpoint.tls and not self.endpoint.unix_socket:
                # "Upgrade Required": the printer only accepts encrypted connections
                # (the ET-2800 does this). Switch to TLS on the same port and remember it.
                self.endpoint = Endpoint(
                    http_url="https" + self.endpoint.http_url[len("http") :],
                    printer_uri=self.endpoint.printer_uri,
                    tls=True,
                )
                status, data = await self._post(body)
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise IPPError(f"cannot reach {self.endpoint.printer_uri}: {exc.__class__.__name__}: {exc}") from exc
        if status != 200:
            raise IPPError(f"HTTP {status} from {self.endpoint.http_url}", http_status=status)
        response = decode_response(data)
        if not response.ok:
            message = response.operation.get("status-message") or f"IPP status 0x{response.status:04x}"
            raise IPPError(str(message), status=response.status)
        return response

    async def _post(self, body: bytes) -> tuple[int, bytes]:
        connector: aiohttp.BaseConnector
        if self.endpoint.unix_socket:
            connector = aiohttp.UnixConnector(path=self.endpoint.unix_socket)
        else:
            host = urlsplit(self.endpoint.http_url).hostname or ""
            # Prefer IPv4 for host names: printers' link-local IPv6 addresses often fail
            # ("No route to host") when the OS picks the wrong interface.
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            connector = aiohttp.TCPConnector(
                ssl=_insecure_ssl() if self.endpoint.tls else False, family=family
            )
        async with aiohttp.ClientSession(
            connector=connector, timeout=aiohttp.ClientTimeout(total=self.timeout)
        ) as session:
            async with session.post(
                self.endpoint.http_url,
                data=body,
                headers={"Content-Type": "application/ipp"},
                allow_redirects=False,
            ) as resp:
                return resp.status, await resp.read()

    async def get_printer_attributes(self, requested: list[str] | None = None) -> dict[str, Any]:
        attrs = [Attr("requested-attributes", TAG_KEYWORD, requested or ["all", "media-col-database"])]
        response = await self.request(GET_PRINTER_ATTRIBUTES, operation_attrs=attrs)
        return response.printer

    async def identify(self) -> None:
        await self.request(IDENTIFY_PRINTER)

    async def validate_job(self, document_format: str, job_attrs: list[Attr]) -> None:
        await self.request(
            VALIDATE_JOB,
            operation_attrs=[Attr("document-format", TAG_MIME, document_format)],
            job_attrs=job_attrs,
        )

    async def print_job(
        self, document: bytes, document_format: str, job_name: str, job_attrs: list[Attr]
    ) -> tuple[int, str | None]:
        response = await self.request(
            PRINT_JOB,
            operation_attrs=[
                Attr("job-name", TAG_NAME, job_name),
                Attr("document-format", TAG_MIME, document_format),
            ],
            job_attrs=job_attrs,
            document=document,
        )
        job = response.job
        if "job-id" not in job:
            raise IPPError("printer accepted the job but returned no job-id")
        return int(job["job-id"]), job.get("job-uri")

    def _job_attrs(self, job_id: int) -> list[Attr]:
        return [Attr("job-id", TAG_INTEGER, job_id)]

    async def get_job(self, job_id: int) -> dict[str, Any]:
        response = await self.request(
            GET_JOB_ATTRIBUTES,
            operation_attrs=[
                *self._job_attrs(job_id),
                Attr(
                    "requested-attributes",
                    TAG_KEYWORD,
                    ["job-state", "job-state-reasons", "job-state-message", "job-printer-state-message"],
                ),
            ],
        )
        job = dict(response.job)
        if isinstance(job.get("job-state"), int):
            job["job-state"] = JOB_STATES.get(job["job-state"], str(job["job-state"]))
        return job

    async def cancel_job(self, job_id: int) -> None:
        await self.request(CANCEL_JOB, operation_attrs=self._job_attrs(job_id))


# Where printers answer IPP. Most use /ipp/print; Brother uses /ipp/port1.
PRINTER_PATHS = ("/ipp/print", "/ipp/port1", "/ipp", "/ipp/printer")


async def find_printer(
    uri: str, requested: list[str] | None = None, *, timeout: float = 15
) -> tuple[str, dict[str, Any]]:
    """Get-Printer-Attributes at ``uri``. If nothing is there and ``uri`` uses one of the
    usual printer paths, try the others. Returns the address that answered and its
    attributes, or raises the first error."""
    parts = urlsplit(uri)
    paths = [parts.path or "/"]
    if parts.scheme in ("ipp", "ipps") and paths[0].rstrip("/") in ("", *PRINTER_PATHS):
        paths += [p for p in PRINTER_PATHS if p != paths[0]]
    first: IPPError | None = None
    for path in paths:
        candidate = parts._replace(path=path).geturl()
        try:
            return candidate, await IPPClient(candidate, timeout=timeout).get_printer_attributes(requested)
        except IPPError as exc:
            first = first or exc
            if not exc.not_found:
                break  # unreachable or refused: other paths won't help
    assert first is not None
    raise first
