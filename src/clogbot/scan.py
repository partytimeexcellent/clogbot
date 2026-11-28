"""Find printers on the local network.

Printers announce themselves over Bonjour (mDNS), but those messages don't reach a
container on its own network, which is how both the Docker setup and the Home Assistant
app run. So ClogBot looks instead: it tries the IPP port (631) on every address in a
subnet, then asks whatever answers what it is. That works the same in every setup; the
only thing a container can't always tell is which subnet is the home network, so the
person scanning confirms it.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from dataclasses import asdict, dataclass
from typing import Any, Iterable
from urllib.parse import urlsplit

import aiohttp

from . import ipp

log = logging.getLogger(__name__)

IPP_PORT = 631
MAX_HOSTS = 1024  # a /22; bigger networks are almost never home networks
CUPS_GET_PRINTERS = 0x4002
DRIVERLESS = ("image/pwg-raster", "image/urf", "application/pdf", "image/jpeg")
# Docker's default bridge networks and Home Assistant's internal one. An address in
# these is the container's own network, not the one the printers are on.
CONTAINER_NETS = (ipaddress.ip_network("172.16.0.0/12"),)
_ATTRS = ["printer-name", "printer-info", "printer-make-and-model", "document-format-supported", "printer-state"]


class ScanError(ValueError):
    pass


@dataclass
class Found:
    address: str
    mode: str  # "ipp" or "cups_remote", as in printers.yaml
    uri: str
    name: str
    model: str
    driverless: bool  # accepts a format ClogBot can send without a driver


def parse_network(text: str) -> ipaddress.IPv4Network:
    """Accept 192.168.1.0/24, 192.168.1.*, 192.168.1 or a single address (its /24)."""
    t = text.strip().rstrip(".")
    if not t:
        raise ScanError("enter a network, like 192.168.1.0/24")
    if t.endswith(".*"):
        t = t[:-2]
    if "/" not in t:
        parts = t.split(".")
        if len(parts) == 3:
            t += ".0"
        t += "/24"
    try:
        net = ipaddress.ip_network(t, strict=False)
    except ValueError:
        raise ScanError(f"not a network: {text.strip()!r}; use something like 192.168.1.0/24") from None
    if net.version != 4:
        raise ScanError("only IPv4 networks can be scanned")
    if not net.is_private:
        raise ScanError("only local (private) networks can be scanned, like 192.168.x.x or 10.x.x.x")
    if net.num_addresses > MAX_HOSTS:
        raise ScanError(f"{net} is too big to scan; use a /22 or smaller, like {net.network_address}/24")
    return net


def _host_net(address: str, prefix: int = 24) -> ipaddress.IPv4Network | None:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    if ip.version != 4 or not ip.is_private or ip.is_loopback or ip.is_link_local:
        return None
    return ipaddress.ip_network(f"{ip}/{min(max(prefix, 22), 30)}", strict=False)


def _own_address() -> str | None:
    """The address this machine uses to reach the outside (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed anywhere
            return s.getsockname()[0]
        except OSError:
            return None


async def supervisor_networks(token: str, url: str = "http://supervisor/network/info") -> list[str]:
    """The Home Assistant host's own IPv4 networks, from the Supervisor."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as resp:
                if resp.status != 200:
                    log.debug("Supervisor network info: HTTP %s", resp.status)
                    return []
                data = (await resp.json()).get("data") or {}
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        log.debug("couldn't ask Home Assistant for its network: %s", exc)
        return []
    found: list[str] = []
    interfaces = sorted(data.get("interfaces") or [], key=lambda i: not i.get("primary"))
    for iface in interfaces:
        if not isinstance(iface, dict) or not iface.get("connected", True):
            continue
        for addr in (iface.get("ipv4") or {}).get("address") or []:
            ip, _, prefix = str(addr).partition("/")
            net = _host_net(ip, int(prefix) if prefix.isdigit() else 24)
            if net and not any(net.subnet_of(c) for c in CONTAINER_NETS):
                found.append(str(net))
    return found


def guess_networks(printer_uris: Iterable[str], host_networks: Iterable[str] = (), own: str | None = None) -> list[str]:
    """Networks worth scanning, most likely first: the host's, then those of printers
    already added, then this machine's own (unless that is a container network)."""
    out: list[str] = []

    def add(net: ipaddress.IPv4Network | None) -> None:
        if net and str(net) not in out:
            out.append(str(net))

    for n in host_networks:
        add(ipaddress.ip_network(n, strict=False))  # type: ignore[arg-type]
    for uri in printer_uris:
        add(_host_net(urlsplit(uri).hostname or ""))
    net = _host_net(own or "") if own is not None else _host_net(_own_address() or "")
    if net and not any(net.subnet_of(c) for c in CONTAINER_NETS):
        add(net)
    return out


def _name(attrs: dict[str, Any]) -> str:
    return str(attrs.get("printer-info") or attrs.get("printer-make-and-model") or attrs.get("printer-name") or "")


def _driverless(attrs: dict[str, Any]) -> bool:
    formats = {str(f) for f in ipp.as_list(attrs.get("document-format-supported"))}
    return any(f in formats for f in DRIVERLESS)


async def _is_open(host: str, port: int, timeout: float) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return True


async def identify(host: str, port: int = IPP_PORT, timeout: float = 8) -> list[Found]:
    """What answers IPP at this address: a printer, or a CUPS server's shared queues."""
    netloc = host if port == IPP_PORT else f"{host}:{port}"
    uri = f"ipp://{netloc}/ipp/print"
    try:
        attrs = await ipp.IPPClient(uri, timeout=timeout).get_printer_attributes(_ATTRS)
        return [Found(host, "ipp", uri, _name(attrs), str(attrs.get("printer-make-and-model") or ""), _driverless(attrs))]
    except ipp.IPPError as exc:
        first = exc
    # Not a printer at /ipp/print: maybe a CUPS server sharing printers.
    try:
        client = ipp.IPPClient(f"ipp://{netloc}/", timeout=timeout)
        response = await client.request(
            CUPS_GET_PRINTERS, operation_attrs=[ipp.Attr("requested-attributes", ipp.TAG_KEYWORD, _ATTRS)]
        )
    except ipp.IPPError:
        log.debug("%s answers on port %d but isn't a printer: %s", host, port, first)
        return []
    found = []
    for tag, attrs in response.groups:
        queue = attrs.get("printer-name") if tag == ipp.TAG_PRINTER else None
        if queue:
            found.append(Found(
                host, "cups_remote", f"ipp://{host}:{port}/printers/{queue}",
                _name(attrs) or str(queue), str(attrs.get("printer-make-and-model") or ""), True,
            ))
    return found


async def scan(
    network: ipaddress.IPv4Network,
    *,
    port: int = IPP_PORT,
    connect_timeout: float = 1.5,
    concurrency: int = 128,
) -> dict[str, Any]:
    """Every printer that answers IPP in this network."""
    started = time.monotonic()
    hosts = [str(h) for h in network.hosts()] or [str(network.network_address)]
    gate = asyncio.Semaphore(concurrency)

    async def probe(host: str) -> list[Found]:
        async with gate:
            if not await _is_open(host, port, connect_timeout):
                return []
        return await identify(host, port)

    results = await asyncio.gather(*(probe(h) for h in hosts))
    found = sorted((f for group in results for f in group), key=lambda f: (ipaddress.ip_address(f.address), f.uri))
    seconds = round(time.monotonic() - started, 1)
    log.info("Scanned %s: %d printer(s) in %.1f s", network, len(found), seconds)
    return {"network": str(network), "scanned": len(hosts), "seconds": seconds, "printers": [asdict(f) for f in found]}
