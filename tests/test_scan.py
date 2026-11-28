"""Finding printers on the network."""

import ipaddress
import struct
from urllib.parse import urlsplit

import pytest
from aiohttp import web

from clogbot import ipp, scan

from .test_web import CSRF, client, setup  # noqa: F401  (fixtures)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("192.168.1.0/24", "192.168.1.0/24"),
        ("192.168.1.*", "192.168.1.0/24"),
        ("192.168.1", "192.168.1.0/24"),
        ("192.168.1.", "192.168.1.0/24"),
        ("192.168.1.77", "192.168.1.0/24"),
        (" 10.0.4.9/23 ", "10.0.4.0/23"),
        ("172.16.0.0/22", "172.16.0.0/22"),
    ],
)
def test_parse_network(text, expected):
    assert str(scan.parse_network(text)) == expected


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "enter a network"),
        ("printer.local", "not a network"),
        ("8.8.8.0/24", "only local"),
        ("10.0.0.0/16", "too big"),
        ("fd00::/120", "IPv4"),
    ],
)
def test_parse_network_refuses(text, message):
    with pytest.raises(scan.ScanError, match=message):
        scan.parse_network(text)


def test_guess_networks_order_and_container_networks():
    uris = ["ipp://192.168.1.50/ipp/print", "ipps://192.168.1.51/ipp/print", "ipp://cups-host:631/printers/Q",
            "ipp://8.8.8.8/ipp/print"]
    # The host's network first, then printers' networks, then this machine's own.
    assert scan.guess_networks(uris, ["192.168.5.0/24"], own="10.1.2.3") == ["192.168.5.0/24", "192.168.1.0/24", "10.1.2.0/24"]
    # A container's own address (Docker bridge, Home Assistant's internal network) is no guess.
    assert scan.guess_networks([], own="172.17.0.2") == []
    assert scan.guess_networks([], own="172.30.33.4") == []
    assert scan.guess_networks([], own="") == []


async def test_supervisor_networks(aiohttp_server):
    async def info(request):
        assert request.headers["Authorization"] == "Bearer tok"
        return web.json_response({"result": "ok", "data": {"interfaces": [
            {"interface": "hassio", "primary": False, "connected": True, "ipv4": {"address": ["172.30.32.1/23"]}},
            {"interface": "wlan0", "primary": False, "connected": False, "ipv4": {"address": ["192.168.9.4/24"]}},
            {"interface": "end0", "primary": True, "connected": True, "ipv4": {"address": ["192.168.1.10/24"]}},
            {"interface": "eth1", "primary": False, "connected": True, "ipv4": {"address": ["10.20.0.5/16"]}},
        ]}})

    app = web.Application()
    app.router.add_get("/network/info", info)
    async def forbidden(request):
        return web.json_response({"result": "error"}, status=403)

    app.router.add_get("/forbidden", forbidden)
    server = await aiohttp_server(app)
    # Primary first; a /16 is narrowed to the /22 around the host.
    assert await scan.supervisor_networks("tok", str(server.make_url("/network/info"))) == ["192.168.1.0/24", "10.20.0.0/22"]
    assert await scan.supervisor_networks("tok", str(server.make_url("/forbidden"))) == []


@pytest.mark.simulator
async def test_scan_finds_the_simulator(simulator):
    port = urlsplit(simulator).port
    result = await scan.scan(ipaddress.ip_network("127.0.0.1/32"), port=port)
    [found] = result["printers"]
    assert found["uri"] == simulator and found["mode"] == "ipp"
    assert found["driverless"] and found["name"]


async def test_scan_skips_closed_ports():
    result = await scan.scan(ipaddress.ip_network("127.0.0.1/32"), port=9, connect_timeout=0.5)
    assert result["printers"] == [] and result["scanned"] == 1


def _ipp_response(*printers):
    body = struct.pack(">HHi", 0x0200, 0, 1) + bytes([ipp.TAG_OPERATION])
    body += ipp._encode_attr("attributes-charset", ipp.TAG_CHARSET, "utf-8")
    body += ipp._encode_attr("attributes-natural-language", ipp.TAG_LANGUAGE, "en")
    for attrs in printers:
        body += bytes([ipp.TAG_PRINTER])
        for name, tag, value in attrs:
            body += ipp._encode_attr(name, tag, value)
    return body + bytes([ipp.TAG_END])


async def test_identify_lists_a_cups_servers_queues(aiohttp_server):
    async def root(request):
        return web.Response(body=_ipp_response(
            [("printer-name", ipp.TAG_NAME, "Office"), ("printer-info", ipp.TAG_TEXT, "Office Laser"),
             ("printer-make-and-model", ipp.TAG_TEXT, "HP LaserJet")],
            [("printer-name", ipp.TAG_NAME, "Photo")],
        ), content_type="application/ipp")

    app = web.Application()
    app.router.add_post("/", root)  # /ipp/print isn't there: not a printer itself
    server = await aiohttp_server(app)
    found = await scan.identify("127.0.0.1", server.port)
    assert [(f.mode, f.uri, f.name, f.model) for f in found] == [
        ("cups_remote", f"ipp://127.0.0.1:{server.port}/printers/Office", "Office Laser", "HP LaserJet"),
        ("cups_remote", f"ipp://127.0.0.1:{server.port}/printers/Photo", "Photo", ""),
    ]


async def test_identify_ignores_other_web_servers(aiohttp_server):
    server = await aiohttp_server(web.Application())
    assert await scan.identify("127.0.0.1", server.port) == []


async def test_scan_api(client, monkeypatch):
    r = await client.get("/api/scan")
    assert (await r.json())["networks"][0] == "10.0.0.0/24"  # from the printer already added

    r = await client.post("/api/scan", json={"network": "8.8.8.0/24"}, headers=CSRF)
    assert r.status == 400 and "local" in (await r.json())["error"]

    seen = []

    async def fake_scan(network):
        seen.append(str(network))
        return {"network": str(network), "scanned": 254, "seconds": 1.0, "printers": [
            {"address": "10.0.0.2", "mode": "ipp", "uri": "ipp://10.0.0.2/ipp/print", "name": "EcoTank",
             "model": "EPSON ET-2800 Series", "driverless": True},
            {"address": "10.0.0.7", "mode": "ipp", "uri": "ipp://10.0.0.7/ipp/print", "name": "Laser",
             "model": "", "driverless": False},
        ]}

    monkeypatch.setattr(scan, "scan", fake_scan)
    r = await client.post("/api/scan", json={"network": "10.0.0"}, headers=CSRF)
    body = await r.json()
    assert seen == ["10.0.0.0/24"]
    assert [p["added"] for p in body["printers"]] == ["eco", None]


async def test_scan_needs_sign_in_and_csrf(aiohttp_client, setup, client):  # noqa: F811
    r = await client.post("/api/scan", json={"network": "10.0.0.0/24"})
    assert r.status == 403
