"""Running as a Home Assistant app: options, ingress-only access, and MQTT entities."""

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from clogbot import mqtt
from clogbot.api import create_app
from clogbot.auth import Auth
from clogbot.config import ConfigError, Settings, load_settings, parse_printers
from clogbot.events import Events
from clogbot.runner import FAILED, PRINTED, Outcome, printer_summary
from clogbot.scheduler import Scheduler
from clogbot.state import StateStore

from .conftest import ET2800_ATTRS

TZ = ZoneInfo("UTC")
NOW = datetime(2026, 11, 23, 12, tzinfo=TZ)
TOKEN = "s3cret-token"


# ------------------------------------------------------------------ settings


def test_detects_home_assistant_and_reads_app_options(tmp_path):
    (tmp_path / "options.json").write_text(
        json.dumps({"log_level": "debug", "webhook_url": "https://ntfy.sh/x", "mqtt": True, "mqtt_host": "", "future_option": 1})
    )
    s = load_settings({"SUPERVISOR_TOKEN": "t", "CLOGBOT_CONFIG_DIR": str(tmp_path), "TZ": "Europe/London"})
    assert s.homeassistant and s.auth == "homeassistant"
    assert s.log_level == "debug" and s.webhook_url == "https://ntfy.sh/x"
    assert s.mqtt and s.mqtt_host is None  # empty option = use the Supervisor's broker
    assert s.tz.key == "Europe/London"
    assert s.printers_file == tmp_path / "printers.yaml"


def test_home_assistant_uses_data_folder_by_default():
    s = load_settings({"SUPERVISOR_TOKEN": "t"})
    assert str(s.config_dir) == "/data"


def test_home_assistant_ignores_a_login_setting(tmp_path):
    # The login is Home Assistant's; an env var can't turn ClogBot's own login back on.
    s = load_settings({"SUPERVISOR_TOKEN": "t", "CLOGBOT_CONFIG_DIR": str(tmp_path), "CLOGBOT_AUTH": "disabled"})
    assert s.auth == "homeassistant"


def test_standalone_cant_choose_home_assistant_login(tmp_path):
    with pytest.raises(ConfigError):
        load_settings({"CLOGBOT_CONFIG_DIR": str(tmp_path), "CLOGBOT_AUTH": "homeassistant"})


def test_standalone_mqtt_settings(tmp_path):
    s = load_settings(
        {"CLOGBOT_CONFIG_DIR": str(tmp_path), "CLOGBOT_MQTT_HOST": "broker.lan", "CLOGBOT_MQTT_PORT": "1884", "CLOGBOT_MQTT_TOPIC": "home/clogbot"}
    )
    assert (s.mqtt_host, s.mqtt_port, s.mqtt_topic, s.homeassistant) == ("broker.lan", 1884, "home/clogbot", False)
    assert mqtt.settings_broker(s) == mqtt.Broker("broker.lan", 1884)


@pytest.mark.parametrize("bad", ["a/+/b", "#", "a//b", "has space"])
def test_mqtt_topic_is_checked(tmp_path, bad):
    with pytest.raises(ConfigError):
        load_settings({"CLOGBOT_CONFIG_DIR": str(tmp_path), "CLOGBOT_MQTT_TOPIC": bad})


def test_bad_options_file(tmp_path):
    (tmp_path / "options.json").write_text("{nope")
    with pytest.raises(ConfigError):
        load_settings({"SUPERVISOR_TOKEN": "t", "CLOGBOT_CONFIG_DIR": str(tmp_path)})


# ------------------------------------------------------------------ fixtures


class StubRunner:
    def __init__(self):
        self.printed = 0
        self.gate: asyncio.Event | None = None

    async def run(self, printer, *, now, design="bars"):
        if self.gate:
            await self.gate.wait()
        self.printed += 1
        return Outcome(PRINTED, "printed", job_id=9)

    async def status(self, printer):
        return ET2800_ATTRS


@pytest.fixture
def sched(tmp_path):
    settings = Settings(config_dir=tmp_path, tz=TZ, stagger_minutes=0, homeassistant=True, auth="homeassistant")
    printers = parse_printers([{"id": "eco", "name": "EcoTank", "uri": "ipp://10.0.0.2/ipp/print", "every_days": 7}])
    store = StateStore(tmp_path / "state.json")
    return Scheduler(settings, printers, store, StubRunner(), Events(None), clock=lambda: NOW)


# ------------------------------------------------------------------ ingress


async def test_ingress_only_without_token(aiohttp_client, sched):
    # The test client connects from 127.0.0.1, which isn't the ingress proxy.
    c = await aiohttp_client(create_app(sched, TOKEN, auth=Auth("homeassistant", None, b"k" * 32)))
    assert (await c.get("/")).status == 403
    assert (await c.get("/api/status")).status == 403
    assert (await c.get("/assets/app.js")).status == 403
    assert (await c.get("/api/health")).status == 200  # Docker's health check
    r = await c.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status == 200


async def test_through_ingress_no_login_needed(aiohttp_client, sched):
    app = create_app(sched, TOKEN, auth=Auth("homeassistant", None, b"k" * 32), ingress=("127.0.0.1",))
    c = await aiohttp_client(app)
    info = await (await c.get("/api/session")).json()
    assert info["auth"] == "homeassistant" and info["signed_in"] is True
    assert (await c.get("/api/status")).status == 200
    assert (await c.get("/")).status == 200
    # Changing things still needs the CSRF header.
    assert (await c.post("/api/printers/eco/print")).status == 403
    settings = await (await c.get("/api/settings")).json()
    assert settings["homeassistant"] is True and settings["mqtt"] == "off"


# ------------------------------------------------------------------ MQTT payloads


def test_state_payload_before_first_print(sched):
    p = sched.printers["eco"]
    s = mqtt.state_payload(sched, p)
    assert s["status"] == "due"  # never printed: due now, waiting for allowed hours or the next check
    assert s["next_due"] == NOW.isoformat(timespec="seconds")  # never printed: due now
    assert s["last_print"] is None and s["overdue"] == "OFF" and s["inks"] == {}


def test_state_payload_after_prints_and_status(sched):
    p = sched.printers["eco"]
    state = sched.store.get("eco")
    state.last_success = (NOW - timedelta(days=2)).isoformat()
    state.last_result = PRINTED
    state.printer_info = printer_summary(ET2800_ATTRS)
    s = mqtt.state_payload(sched, p)
    assert s["status"] == "ok"
    assert s["next_due"] == (NOW + timedelta(days=5)).isoformat(timespec="seconds")
    assert s["inks"] == {"black_ink": 30, "cyan_ink": 72, "magenta_ink": 72, "yellow_ink": 72}
    assert s["printer_state"] == "idle"


@pytest.mark.parametrize(
    "days_ago, result, paused, expected",
    [
        (2, PRINTED, False, "ok"),
        (8, PRINTED, False, "due"),
        (2, FAILED, False, "problem"),
        (11, FAILED, False, "overdue"),
        (11, FAILED, True, "paused"),
    ],
)
def test_status(sched, days_ago, result, paused, expected):
    if paused:
        sched.set_printers(parse_printers([{"id": "eco", "uri": "ipp://10.0.0.2/ipp/print", "paused": True}]))
    state = sched.store.get("eco")
    state.last_success = (NOW - timedelta(days=days_ago)).isoformat()
    state.last_result = result
    assert mqtt.printer_status(sched, sched.printers["eco"]) == expected
    if not paused:
        assert mqtt.state_payload(sched, sched.printers["eco"])["overdue"] == ("ON" if expected == "overdue" else "OFF")


def test_negative_ink_levels_are_unknown(sched):
    sched.store.get("eco").printer_info = printer_summary({**ET2800_ATTRS, "marker-levels": [-1, 50, -3, 101]})
    assert mqtt.state_payload(sched, sched.printers["eco"])["inks"] == {
        "black_ink": None, "cyan_ink": 50, "magenta_ink": None, "yellow_ink": None
    }


def test_discovery_entities(sched):
    sched.store.get("eco").printer_info = printer_summary(ET2800_ATTRS)
    configs = mqtt.discovery_payloads(sched, sched.printers["eco"], "clogbot", "homeassistant")
    by_id = {c["unique_id"]: (t, c) for t, c in configs.items()}
    assert set(by_id) == {
        f"clogbot_eco_{x}"
        for x in ("status", "last_print", "next_due", "last_result", "printer_state", "overdue", "ink_low", "print",
                  "ink_black_ink", "ink_cyan_ink", "ink_magenta_ink", "ink_yellow_ink")
    }
    topic, status = by_id["clogbot_eco_status"]
    assert topic == "homeassistant/sensor/clogbot_eco/status/config"
    assert status["state_topic"] == "clogbot/eco/state" and status["availability_topic"] == "clogbot/status"
    assert status["device"] == {"identifiers": ["clogbot_eco"], "name": "EcoTank", "model": "EPSON ET-2800 Series"}
    assert status["options"] == list(mqtt.STATUSES)
    topic, button = by_id["clogbot_eco_print"]
    assert topic == "homeassistant/button/clogbot_eco/print/config"
    assert button["command_topic"] == "clogbot/eco/print" and "state_topic" not in button
    _, ink = by_id["clogbot_eco_ink_black_ink"]
    assert ink["name"] == "Black ink" and ink["unit_of_measurement"] == "%"
    assert by_id["clogbot_eco_overdue"][0].startswith("homeassistant/binary_sensor/")
    # Every config is valid JSON for Home Assistant.
    for config in configs.values():
        json.dumps(config)


def test_ink_names_become_safe_keys():
    assert mqtt.ink_key("Photo Black ink", 0) == "photo_black_ink"
    assert mqtt.ink_key("Ink (C)", 1) == "ink_c"
    assert mqtt.ink_key("---", 2) == "ink_3"


# ------------------------------------------------------------------ MQTT client


class FakeClient:
    def __init__(self):
        self.published: list[tuple[str, str | bytes, bool]] = []
        self.subscribed: list[str] = []
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    async def subscribe(self, topic):
        self.subscribed.append(topic)

    async def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))

    @property
    def messages(self):
        async def gen():
            while True:
                topic, payload = await self.incoming.get()
                yield SimpleNamespace(topic=topic, payload=payload)

        return gen()

    def topics(self):
        return [t for t, _p, _r in self.published]


async def test_sync_publishes_only_changes_and_removes_printers(sched):
    ha = mqtt.HaMqtt(sched, None)
    client = FakeClient()
    await ha.sync(client)
    first = client.topics()
    assert "clogbot/eco/state" in first and "homeassistant/sensor/clogbot_eco/status/config" in first
    assert first.index("homeassistant/sensor/clogbot_eco/status/config") < first.index("clogbot/eco/state")
    assert all(retain for _t, _p, retain in client.published)

    client.published.clear()
    await ha.sync(client)
    assert client.published == []  # nothing changed

    sched.store.get("eco").printer_info = printer_summary(ET2800_ATTRS)
    await ha.sync(client)
    assert "homeassistant/sensor/clogbot_eco/ink_black_ink/config" in client.topics()
    assert "clogbot/eco/state" in client.topics()

    client.published.clear()
    sched.set_printers([])
    await ha.sync(client)
    cleared = {t for t, p, _r in client.published if p == b""}
    assert "clogbot/eco/state" in cleared and "homeassistant/button/clogbot_eco/print/config" in cleared
    assert len(cleared) == len(client.published)


async def test_run_connects_handles_button_and_says_offline(sched):
    client = FakeClient()
    made = []

    def make_client(broker, will):
        made.append((broker, will))
        return client

    async def find():
        return mqtt.Broker("core-mosquitto", 1883, "addons", "pw")

    ha = mqtt.HaMqtt(sched, find, make_client=make_client)
    task = asyncio.create_task(ha.run())
    for _ in range(100):
        if "clogbot/eco/state" in client.topics():
            break
        await asyncio.sleep(0.01)
    assert ha.status() == "connected"
    assert made[0][1].topic == "clogbot/status" and made[0][1].payload == "offline"
    assert ("clogbot/status", "online", True) in client.published
    assert set(client.subscribed) == {"clogbot/+/print", "homeassistant/status"}

    await client.incoming.put(("clogbot/eco/print", b"PRESS"))
    await client.incoming.put(("clogbot/ghost/print", b"PRESS"))  # unknown printer: ignored
    for _ in range(100):
        if sched.runner.printed:
            break
        await asyncio.sleep(0.01)
    assert sched.runner.printed == 1

    # Home Assistant restarting makes ClogBot send discovery again.
    client.published.clear()
    await client.incoming.put(("homeassistant/status", b"online"))
    for _ in range(100):
        if "homeassistant/sensor/clogbot_eco/status/config" in client.topics():
            break
        await asyncio.sleep(0.01)
    assert "homeassistant/sensor/clogbot_eco/status/config" in client.topics()

    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert client.published[-1] == ("clogbot/status", "offline", True)
    await ha.stop()


async def test_no_broker_and_retry(sched):
    sleeps = []
    calls = {"n": 0}

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 3:
            raise asyncio.CancelledError

    async def find():
        calls["n"] += 1
        return None if calls["n"] == 1 else mqtt.Broker("x")

    def make_client(broker, will):
        raise mqtt.aiomqtt.MqttError("refused")

    ha = mqtt.HaMqtt(sched, find, make_client=make_client, sleep=sleep)
    with pytest.raises(asyncio.CancelledError):
        await ha.run()
    assert sleeps == [300, 5, 15]
    assert ha.status() == "retrying"


async def test_supervisor_broker(aiohttp_server):
    from aiohttp import web

    async def services(request):
        assert request.headers["Authorization"] == "Bearer tok"
        return web.json_response(
            {"result": "ok", "data": {"host": "core-mosquitto", "port": 1883, "ssl": False, "username": "addons", "password": "pw"}}
        )

    async def missing(request):
        return web.json_response({"result": "error", "message": "No mqtt service"}, status=400)

    app = web.Application()
    app.router.add_get("/services/mqtt", services)
    app.router.add_get("/missing", missing)
    server = await aiohttp_server(app)
    broker = await mqtt.supervisor_broker("tok", str(server.make_url("/services/mqtt")))
    assert broker == mqtt.Broker("core-mosquitto", 1883, "addons", "pw", False)
    assert await mqtt.supervisor_broker("tok", str(server.make_url("/missing"))) is None


# ------------------------------------------------------------------ app package


def test_image_leaves_the_config_folder_to_clogbot():
    """Setting CLOGBOT_CONFIG_DIR in the image made the app save to /config, which Home
    Assistant throws away on every update (0.2.0 to 0.4.0 lost printers that way)."""
    from pathlib import Path

    dockerfile = (Path(__file__).parent.parent / "Dockerfile").read_text()
    assert not [line for line in dockerfile.splitlines() if "CLOGBOT_CONFIG_DIR" in line and not line.startswith("#")]


def test_app_package_matches_the_code():
    from pathlib import Path

    import yaml

    from clogbot import __version__
    from clogbot.config import HA_OPTIONS

    root = Path(__file__).parent.parent
    app = yaml.safe_load((root / "ha-app/config.yaml").read_text())
    labels = yaml.safe_load((root / "ha-app/translations/en.yaml").read_text())
    assert app["version"] == __version__
    assert set(app["schema"]) == set(HA_OPTIONS) == set(labels["configuration"])
    assert set(app["options"]) <= set(app["schema"])
    assert app["ingress"] is True and app["ingress_port"] == 8080
    assert "mqtt:want" in app["services"]
    assert app["hassio_api"] is True and "hassio_role" not in app  # default role: read-only info
    for name in ("icon.png", "logo.png", "dark_icon.png", "dark_logo.png", "DOCS.md", "CHANGELOG.md"):
        assert (root / "ha-app" / name).exists(), name
