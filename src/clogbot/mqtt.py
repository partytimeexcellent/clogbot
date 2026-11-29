"""Home Assistant entities over MQTT: one device per printer, created by MQTT discovery.

Each printer gets a status, last print, next due, last result, printer state, an overdue
problem sensor, one sensor per ink, and a "Print test page" button. Everything shares
one JSON state topic per printer, published (retained) whenever it changes.

Inside Home Assistant the broker comes from the Supervisor (the Mosquitto broker app);
elsewhere it comes from the mqtt_* settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import socket
import ssl
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import aiohttp
import aiomqtt

from . import __version__
from .config import PrinterConfig, Settings
from .runner import FAILED
from .scheduler import Busy, Scheduler, due_at, is_due, is_overdue, low_inks
from .state import PrinterState

log = logging.getLogger(__name__)

STATUSES = ("ok", "due", "printing", "nozzle_check", "head_cleaning", "problem", "overdue", "paused")
RESULTS = ("printed", "failed", "deferred")
PRESS = "PRESS"
POLL_S = 10  # how often to look for changes to publish
RETRY_S = (5, 15, 30, 60, 120, 300)
SUPPORT_URL = "https://github.com/partytimeexcellent/clogbot"


@dataclass(frozen=True)
class Broker:
    host: str
    port: int = 1883
    username: str | None = None
    password: str | None = None
    ssl: bool = False


def settings_broker(settings: Settings) -> Broker | None:
    if not settings.mqtt_host:
        return None
    return Broker(settings.mqtt_host, settings.mqtt_port, settings.mqtt_username, settings.mqtt_password)


async def supervisor_broker(token: str, url: str = "http://supervisor/services/mqtt") -> Broker | None:
    """The broker Home Assistant offers to apps, or None when no MQTT broker app is installed."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as resp:
                if resp.status != 200:
                    return None
                data = (await resp.json()).get("data") or {}
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        log.warning("couldn't ask Home Assistant for the MQTT broker: %s", exc)
        return None
    if not data.get("host"):
        return None
    return Broker(
        str(data["host"]),
        int(data.get("port") or 1883),
        data.get("username") or None,
        data.get("password") or None,
        bool(data.get("ssl")),
    )


# ------------------------------------------------------------------ payloads


def ink_key(name: str, index: int) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_") or f"ink_{index + 1}"


def _inks(state: PrinterState) -> list[tuple[str, str, int | None]]:
    """(key, name, level) per ink. IPP uses negative levels for "unknown"."""
    found = []
    for i, ink in enumerate(state.printer_info.get("inks") or []):
        level = ink.get("level")
        level = level if isinstance(level, int) and 0 <= level <= 100 else None
        name = str(ink.get("name") or f"Ink {i + 1}")
        found.append((ink_key(name, i), name, level))
    return found


def printer_status(sched: Scheduler, printer: PrinterConfig) -> str:
    state = sched.store.get(printer.id)
    now = sched.clock()
    if activity := sched.activity(printer.id):
        return activity
    if printer.paused:
        return "paused"
    if is_overdue(printer, state, now):
        return "overdue"
    if state.last_result == FAILED:
        return "problem"
    if is_due(printer, state, now):
        return "due"  # waiting for its allowed hours
    return "ok"


def state_payload(sched: Scheduler, printer: PrinterConfig) -> dict[str, Any]:
    state = sched.store.get(printer.id)
    now = sched.clock()
    due = due_at(printer, state)
    return {
        "status": printer_status(sched, printer),
        "last_print": state.last_success,
        "next_due": None if printer.paused else (due or now).isoformat(timespec="seconds"),
        "last_result": state.last_result,
        "last_reason": state.last_reason,
        "printer_state": state.printer_info.get("state"),
        "next_design": sched.next_design(printer.id),
        "overdue": "ON" if is_overdue(printer, state, now) else "OFF",
        "inks": {key: level for key, _name, level in _inks(state)},
        "ink_low": "ON" if low_inks(state.printer_info) else "OFF",
        "low_inks": [str(i["name"]) for i in low_inks(state.printer_info)],
        "last_used": state.last_used,
        "page_count": state.page_count,
    }


def discovery_payloads(sched: Scheduler, printer: PrinterConfig, topic: str, prefix: str) -> dict[str, dict[str, Any]]:
    """Discovery config topic -> config, for every entity of this printer."""
    pid = printer.id
    state = sched.store.get(pid)
    device: dict[str, Any] = {"identifiers": [f"clogbot_{pid}"], "name": printer.name}
    if model := state.printer_info.get("model"):
        device["model"] = model
    common = {
        "availability_topic": f"{topic}/status",
        "device": device,
        "origin": {"name": "ClogBot", "sw_version": __version__, "support_url": SUPPORT_URL},
        "state_topic": f"{topic}/{pid}/state",
    }

    def v(field: str) -> str:
        return "{{ value_json.%s }}" % field

    entities: dict[tuple[str, str], dict[str, Any]] = {
        ("sensor", "status"): {
            "name": "Status",
            "icon": "mdi:printer-check",
            "device_class": "enum",
            "options": list(STATUSES),
            "value_template": v("status"),
            "json_attributes_topic": common["state_topic"],
            "json_attributes_template": "{{ {'reason': value_json.last_reason, 'next_design': value_json.next_design} | tojson }}",
        },
        ("sensor", "last_print"): {"name": "Last print", "device_class": "timestamp", "value_template": v("last_print")},
        ("sensor", "next_due"): {"name": "Next print due", "device_class": "timestamp", "value_template": v("next_due")},
        ("sensor", "last_result"): {
            "name": "Last result",
            "device_class": "enum",
            "options": list(RESULTS),
            "value_template": v("last_result"),
        },
        ("sensor", "printer_state"): {
            "name": "Printer state",
            "icon": "mdi:printer",
            "entity_category": "diagnostic",
            "value_template": v("printer_state"),
        },
        ("binary_sensor", "overdue"): {"name": "Overdue", "device_class": "problem", "value_template": v("overdue")},
        ("binary_sensor", "ink_low"): {
            "name": "Ink low",
            "icon": "mdi:water-alert",
            "device_class": "problem",
            "value_template": v("ink_low"),
            "json_attributes_topic": common["state_topic"],
            "json_attributes_template": "{{ {'low_inks': value_json.low_inks} | tojson }}",
        },

        ("button", "print"): {
            "name": "Print test page",
            "icon": "mdi:printer",
            "command_topic": f"{topic}/{pid}/print",
            "payload_press": PRESS,
        },
    }
    if state.page_count is not None:  # only printers that report a page counter
        entities[("sensor", "last_used")] = {
            "name": "Last used",
            "icon": "mdi:printer-eye",
            "device_class": "timestamp",
            "value_template": v("last_used"),
        }
        entities[("sensor", "page_count")] = {
            "name": "Pages printed",
            "icon": "mdi:counter",
            "state_class": "total_increasing",
            "unit_of_measurement": "pages",
            "entity_category": "diagnostic",
            "value_template": v("page_count"),
        }
    for key, name, _level in _inks(state):
        entities[("sensor", f"ink_{key}")] = {
            "name": name,
            "icon": "mdi:water",
            "unit_of_measurement": "%",
            "state_class": "measurement",
            "value_template": "{{ value_json.inks.get('%s') }}" % key,
        }

    configs = {}
    for (component, obj), config in entities.items():
        if component == "button":
            base = {k: val for k, val in common.items() if k != "state_topic"}
        else:
            base = common
        configs[f"{prefix}/{component}/clogbot_{pid}/{obj}/config"] = {
            **base,
            **config,
            "unique_id": f"clogbot_{pid}_{obj}",
        }
    return configs


# ------------------------------------------------------------------ client


def _make_client(broker: Broker, will: aiomqtt.Will) -> aiomqtt.Client:
    return aiomqtt.Client(
        broker.host,
        broker.port,
        username=broker.username,
        password=broker.password,
        identifier=f"clogbot-{socket.gethostname()}"[:64],
        will=will,
        tls_context=ssl.create_default_context() if broker.ssl else None,
    )


class HaMqtt:
    def __init__(
        self,
        scheduler: Scheduler,
        find_broker: Callable[[], Awaitable[Broker | None]],
        *,
        topic: str = "clogbot",
        prefix: str = "homeassistant",
        make_client: Callable[[Broker, aiomqtt.Will], Any] = _make_client,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.scheduler = scheduler
        self.find_broker = find_broker
        self.topic = topic
        self.prefix = prefix
        self.make_client = make_client
        self.sleep = sleep
        self._status = "connecting"
        self._wake = asyncio.Event()
        self._published: dict[str, str] = {}  # retained topic -> payload last sent
        self._tasks: set[asyncio.Task] = set()

    def status(self) -> str:
        """off / connecting / connected / retrying / no_broker, for the web admin."""
        return self._status

    async def notify(self, _event: dict[str, Any] | None = None) -> None:
        """Publish soon. Used as an Events listener, so prints and failures show up at once."""
        self._wake.set()

    @property
    def availability(self) -> str:
        return f"{self.topic}/status"

    async def run(self) -> None:
        failures = 0
        while True:
            broker = await self.find_broker()
            if broker is None:
                if self._status != "no_broker":
                    log.warning("MQTT: no broker found, so there are no Home Assistant entities. Install the Mosquitto broker app.")
                self._status = "no_broker"
                await self.sleep(300)
                continue
            will = aiomqtt.Will(self.availability, "offline", qos=1, retain=True)
            try:
                async with self.make_client(broker, will) as client:
                    self._status = "connected"
                    if failures:
                        log.info("MQTT: connected again to %s:%s", broker.host, broker.port)
                    else:
                        log.info("MQTT: connected to %s:%s", broker.host, broker.port)
                    failures = 0
                    try:
                        await self._session(client)
                    except asyncio.CancelledError:
                        # Shutting down: a clean disconnect doesn't send the will, so say so ourselves.
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(client.publish(self.availability, "offline", qos=1, retain=True), 2)
                        raise
            except aiomqtt.MqttError as exc:
                if failures == 0:
                    log.warning("MQTT: lost or couldn't reach %s:%s (%s); retrying", broker.host, broker.port, exc)
                self._status = "retrying"
                await self.sleep(RETRY_S[min(failures, len(RETRY_S) - 1)])
                failures += 1

    async def _session(self, client: Any) -> None:
        self._published = {}
        await client.subscribe(f"{self.topic}/+/print")
        await client.subscribe(f"{self.prefix}/status")
        await client.publish(self.availability, "online", qos=1, retain=True)
        tasks = [asyncio.create_task(self._listen(client)), asyncio.create_task(self._publish_loop(client))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _publish_loop(self, client: Any) -> None:
        while True:
            self._wake.clear()
            await self.sync(client)
            try:
                await asyncio.wait_for(self._wake.wait(), POLL_S)
            except TimeoutError:
                pass

    async def sync(self, client: Any) -> None:
        """Publish whatever changed: discovery first, then state; clear removed printers."""
        wanted: dict[str, str] = {}
        states: dict[str, str] = {}
        for printer in list(self.scheduler.printers.values()):
            for t, config in discovery_payloads(self.scheduler, printer, self.topic, self.prefix).items():
                wanted[t] = json.dumps(config, separators=(",", ":"))
            states[f"{self.topic}/{printer.id}/state"] = json.dumps(
                state_payload(self.scheduler, printer), separators=(",", ":")
            )
        # Entities that no longer exist: an empty retained message removes them from Home Assistant.
        for t in [t for t in self._published if t not in wanted and t not in states]:
            await client.publish(t, b"", qos=1, retain=True)
            del self._published[t]
        for t, payload in [*wanted.items(), *states.items()]:
            if self._published.get(t) != payload:
                await client.publish(t, payload, qos=1, retain=True)
                self._published[t] = payload

    async def _listen(self, client: Any) -> None:
        async for message in client.messages:
            t = str(message.topic)
            payload = message.payload.decode(errors="replace") if isinstance(message.payload, bytes) else str(message.payload)
            if t == f"{self.prefix}/status":
                if payload == "online":  # Home Assistant restarted: send everything again
                    self._published = {}
                    self._wake.set()
                continue
            parts = t.split("/")
            if len(parts) >= 2 and parts[-1] == "print" and "/".join(parts[:-2]) == self.topic and payload == PRESS:
                self.press(parts[-2])

    def press(self, printer_id: str) -> None:
        """The "Print test page" button: print now, like the web admin's button."""
        sched = self.scheduler
        if printer_id not in sched.printers:
            return
        if sched.is_running(printer_id):
            log.info("%s: Print button pressed in Home Assistant, but it's busy", printer_id)
            return
        log.info("%s: Print button pressed in Home Assistant", printer_id)

        async def run() -> None:
            try:
                await sched.print_now(printer_id)
            except Busy as exc:
                log.info("%s: %s", printer_id, exc)
            finally:
                self._wake.set()

        task = asyncio.create_task(run(), name=f"mqtt-print-{printer_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self._wake.set()  # show "printing" straight away

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
