"""The minimal SNMP client used for printers' page counters."""

import asyncio

import pytest

from clogbot import snmp


def test_get_request_bytes_match_net_snmp():
    # Captured from: snmpget -v2c -c public <host> 1.3.6.1.2.1.43.10.2.1.4.1.1
    captured = bytes.fromhex(
        "302d02010104067075626c6963a020020463b6fa5202010002010030123010060c2b060102012b0a02010401010500"
    )
    assert snmp.encode_get(snmp.PAGE_COUNT_OID, "public", 0x63B6FA52) == captured


def _response(request_id, tag, value, status=0):
    varbind = snmp._tlv(0x30, snmp._oid(snmp.PAGE_COUNT_OID) + snmp._tlv(tag, value))
    pdu = snmp._tlv(0xA2, snmp._int(request_id) + snmp._int(status) + snmp._int(0) + snmp._tlv(0x30, varbind))
    return snmp._tlv(0x30, snmp._int(1) + snmp._tlv(0x04, b"public") + pdu)


@pytest.mark.parametrize(
    "tag, value, expected",
    [(0x41, (242).to_bytes(2, "big"), 242), (0x41, (4_000_000_000).to_bytes(5, "big"), 4_000_000_000),
     (0x02, b"\x05", 5), (0x81, b"", None)],
)
def test_decode_response(tag, value, expected):
    assert snmp.decode_response(_response(7, tag, value), 7) == expected


def test_decode_refuses_errors_and_other_requests():
    with pytest.raises(snmp.SNMPError, match="another request"):
        snmp.decode_response(_response(8, 0x41, b"\x01"), 7)
    with pytest.raises(snmp.SNMPError, match="error status 2"):
        snmp.decode_response(_response(7, 0x05, b"", status=2), 7)
    with pytest.raises(snmp.SNMPError, match="truncated"):
        snmp.decode_response(_response(7, 0x41, b"\x01")[:-3], 7)


async def test_get_over_udp():
    loop = asyncio.get_running_loop()

    class Agent(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            # Echo the request id back with a page count.
            _, body, _ = snmp._read(data, 0)
            pdu = snmp._children(body)[2][1]
            rid = int.from_bytes(snmp._children(pdu)[0][1], "big")
            self.transport.sendto(_response(rid, 0x41, (1572).to_bytes(2, "big")), addr)

    transport, _ = await loop.create_datagram_endpoint(Agent, local_addr=("127.0.0.1", 0))
    port = transport.get_extra_info("sockname")[1]
    try:
        assert await snmp.page_count("127.0.0.1", port=port) == 1572
    finally:
        transport.close()


async def test_get_times_out_quietly():
    with pytest.raises(snmp.SNMPError, match="no SNMP answer|refused"):
        await snmp.get("127.0.0.1", snmp.PAGE_COUNT_OID, port=9, timeout=0.2)
