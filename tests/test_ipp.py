import struct

import pytest

from clogbot import ipp


def _attr(tag, name, value: bytes) -> bytes:
    return struct.pack(">bH", tag, len(name)) + name.encode() + struct.pack(">H", len(value)) + value


def test_encode_request_header_and_attributes():
    data = ipp.encode_request(
        ipp.GET_PRINTER_ATTRIBUTES,
        "ipp://printer/ipp/print",
        operation_attrs=[ipp.Attr("requested-attributes", ipp.TAG_KEYWORD, ["printer-state", "media-ready"])],
        request_id=7,
    )
    version, op, rid = struct.unpack(">hhi", data[:8])
    assert (version, op, rid) == (0x0200, ipp.GET_PRINTER_ATTRIBUTES, 7)
    assert data[8] == ipp.TAG_OPERATION
    assert b"attributes-charset" in data and b"utf-8" in data
    assert b"ipp://printer/ipp/print" in data
    # second value of a 1setOf has an empty name
    assert struct.pack(">bH", ipp.TAG_KEYWORD, 0) + struct.pack(">H", len("media-ready")) + b"media-ready" in data
    assert data[-1] == ipp.TAG_END


def test_decode_response_with_sets_and_collections():
    body = bytearray(struct.pack(">hhi", 0x0200, 0x0000, 3))
    body += bytes([ipp.TAG_OPERATION])
    body += _attr(ipp.TAG_CHARSET, "attributes-charset", b"utf-8")
    body += bytes([ipp.TAG_PRINTER])
    body += _attr(ipp.TAG_ENUM, "printer-state", struct.pack(">i", 3))
    body += _attr(ipp.TAG_INTEGER, "marker-levels", struct.pack(">i", 30))
    body += _attr(ipp.TAG_INTEGER, "", struct.pack(">i", 72))
    body += _attr(ipp.TAG_BOOLEAN, "printer-is-accepting-jobs", b"\x01")
    body += _attr(ipp.TAG_BEGIN_COLLECTION, "media-col-ready", b"")
    body += _attr(ipp.TAG_MEMBER_NAME, "", b"media-size")
    body += _attr(ipp.TAG_BEGIN_COLLECTION, "", b"")
    body += _attr(ipp.TAG_MEMBER_NAME, "", b"x-dimension")
    body += _attr(ipp.TAG_INTEGER, "", struct.pack(">i", 21590))
    body += _attr(ipp.TAG_END_COLLECTION, "", b"")
    body += _attr(ipp.TAG_MEMBER_NAME, "", b"media-top-margin")
    body += _attr(ipp.TAG_INTEGER, "", struct.pack(">i", 300))
    body += _attr(ipp.TAG_END_COLLECTION, "", b"")
    body += _attr(ipp.TAG_RESOLUTION, "printer-resolution-default", struct.pack(">iib", 360, 360, 3))
    body += bytes([ipp.TAG_END])

    r = ipp.decode_response(bytes(body))
    assert r.ok and r.request_id == 3
    p = r.printer
    assert p["printer-state"] == 3
    assert p["marker-levels"] == [30, 72]
    assert p["printer-is-accepting-jobs"] is True
    assert p["media-col-ready"] == {"media-size": {"x-dimension": 21590}, "media-top-margin": 300}
    assert p["printer-resolution-default"] == (360, 360, 3)


def test_collection_round_trip():
    col = ipp.Collection({"media-size": (ipp.TAG_BEGIN_COLLECTION, ipp.Collection({"x-dimension": (ipp.TAG_INTEGER, 21000)}))})
    data = ipp.encode_request(ipp.PRINT_JOB, "ipp://x/", job_attrs=[ipp.Attr("media-col", ipp.TAG_BEGIN_COLLECTION, col)])
    # Turn the request into a "response" by keeping the same body; the group parser is shared.
    r = ipp.decode_response(data)
    assert r.job["media-col"] == {"media-size": {"x-dimension": 21000}}


def test_truncated_response_raises():
    with pytest.raises(ipp.IPPError):
        ipp.decode_response(struct.pack(">hhi", 0x0200, 0, 1) + bytes([ipp.TAG_PRINTER, ipp.TAG_INTEGER]))


@pytest.mark.parametrize(
    "uri,http,printer_uri,sock,tls",
    [
        ("ipp://10.0.0.2/ipp/print", "http://10.0.0.2:631/ipp/print", "ipp://10.0.0.2/ipp/print", None, False),
        ("ipps://printer.local:443/ipp/print", "https://printer.local:443/ipp/print", "ipps://printer.local:443/ipp/print", None, True),
        ("ipp://[fd00::5]/ipp/print", "http://[fd00::5]:631/ipp/print", "ipp://[fd00::5]/ipp/print", None, False),
        (
            "ipp+unix:///run/cups/cups.sock/printers/clogbot-eco",
            "http://localhost/printers/clogbot-eco",
            "ipp://localhost/printers/clogbot-eco",
            "/run/cups/cups.sock",
            False,
        ),
    ],
)
def test_endpoint_parse(uri, http, printer_uri, sock, tls):
    e = ipp.Endpoint.parse(uri)
    assert (e.http_url, e.printer_uri, e.unix_socket, e.tls) == (http, printer_uri, sock, tls)


@pytest.mark.simulator
async def test_simulator_attributes(simulator):
    attrs = await ipp.IPPClient(simulator).get_printer_attributes()
    assert ipp.PRINTER_STATES[attrs["printer-state"]] in ("idle", "processing")
    assert "application/pdf" in ipp.as_list(attrs["document-format-supported"])
