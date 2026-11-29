"""Start ClogBot: load settings, start CUPS, the scheduler and the API."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

from aiohttp import web

from . import __version__, snmp
from .api import create_app, load_or_create_token
from .auth import Auth, load_or_create_secret
from .config import ConfigError, load_printers, load_settings
from .cups import Cups, CupsError
from .events import Events
from .logbuffer import LogBuffer
from .mqtt import HaMqtt, settings_broker, supervisor_broker
from .scan import supervisor_networks
from .runner import Runner
from .scheduler import Scheduler
from .state import StateStore

log = logging.getLogger("clogbot")


async def run() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        logging.basicConfig(level=logging.INFO)
        for problem in exc.problems:
            log.error("settings: %s", problem)
        return 2
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    log_buffer = LogBuffer()
    log_buffer.setLevel(logging.DEBUG if settings.log_level == "debug" else logging.INFO)
    logging.getLogger().addHandler(log_buffer)
    log.info("ClogBot %s starting (config in %s, timezone %s)", __version__, settings.config_dir, settings.tz.key)
    settings.config_dir.mkdir(parents=True, exist_ok=True)

    try:
        printers = load_printers(settings.printers_file)
    except ConfigError as exc:
        for problem in exc.problems:
            log.error("printers.yaml: %s", problem)
        return 2
    if not printers:
        log.warning("No printers configured yet. Add them to %s", settings.printers_file)

    store = StateStore(settings.state_file)
    store.load()
    events = Events(settings.webhook_url)
    cups = Cups(settings.cups_socket, manage=settings.manage_cups)
    try:
        await cups.start()
    except CupsError as exc:
        log.error("%s", exc)
        return 3

    runner = Runner(ensure_queue=cups.ensure_queue, job_timeout_s=settings.job_timeout_minutes * 60)
    scheduler = Scheduler(settings, printers, store, runner, events, page_counter=snmp.printer_page_count)
    for p in printers:
        log.info("Printer %s (%s, %s): every %g days, %s%s", p.id, p.mode, p.uri, p.every_days, p.allowed_hours, ", paused" if p.paused else "")

    auth = Auth(settings.auth, settings.admin_password, load_or_create_secret(settings.secret_file))
    if settings.homeassistant:
        log.info("Running as a Home Assistant app: open ClogBot from the Home Assistant sidebar")
    elif settings.auth == "disabled":
        log.warning("Web admin login is turned off (CLOGBOT_AUTH=disabled): anyone who can reach port %s can use it", settings.http_port)
    elif not settings.admin_password:
        log.warning("No admin password set: the web admin can't be used until you set CLOGBOT_ADMIN_PASSWORD")
    mqtt = _make_mqtt(settings, scheduler)
    if mqtt:
        events.listeners.append(mqtt.notify)
    host_networks = None
    if settings.homeassistant:
        token = os.environ.get("SUPERVISOR_TOKEN", "")

        async def host_networks() -> list[str]:
            return await supervisor_networks(token)

    app = create_app(
        scheduler, load_or_create_token(settings), auth=auth, cups=cups, log_buffer=log_buffer, mqtt=mqtt,
        host_networks=host_networks,
    )
    app_runner = web.AppRunner(app, access_log=None)
    await app_runner.setup()
    await web.TCPSite(app_runner, settings.http_host, settings.http_port).start()
    log.info("Web admin and API listening on %s:%s", settings.http_host, settings.http_port)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    loop_task = asyncio.create_task(scheduler.run_forever(), name="scheduler")
    mqtt_task = asyncio.create_task(mqtt.run(), name="mqtt") if mqtt else None
    await stop.wait()
    log.info("Stopping")
    loop_task.cancel()
    if mqtt and mqtt_task:
        mqtt_task.cancel()
        await asyncio.gather(mqtt_task, return_exceptions=True)
        await mqtt.stop()
    await scheduler.stop()
    await events.drain()
    await app_runner.cleanup()
    await cups.stop()
    return 0


def _make_mqtt(settings, scheduler: Scheduler) -> HaMqtt | None:
    """MQTT entities: on by default inside Home Assistant, elsewhere only once mqtt_host is set."""
    if not settings.mqtt:
        return None
    if settings.mqtt_host:
        broker = settings_broker(settings)

        async def find():
            return broker
    elif settings.homeassistant:
        token = os.environ.get("SUPERVISOR_TOKEN", "")

        async def find():
            return await supervisor_broker(token)
    else:
        return None
    return HaMqtt(scheduler, find, topic=settings.mqtt_topic, prefix=settings.discovery_prefix)


def main() -> None:
    sys.exit(asyncio.run(run()))


if __name__ == "__main__":
    main()
