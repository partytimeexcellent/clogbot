"""Web admin: login, editing printers, Epson maintenance, and the page itself."""

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from clogbot import epson
from clogbot.api import create_app
from clogbot.auth import COOKIE, Auth
from clogbot.config import ConfigError, Settings, load_printers, parse_printers
from clogbot.events import Events
from clogbot.runner import FAILED, PRINTED, Outcome
from clogbot.scheduler import Scheduler
from clogbot.state import StateStore

from .conftest import ET2800_ATTRS

TOKEN = "s3cret-token"
PASSWORD = "correct horse battery"
TZ = ZoneInfo("UTC")
NOW = datetime(2026, 11, 23, 12, tzinfo=TZ)
CSRF = {"X-ClogBot": "1"}
BEARER = {"Authorization": f"Bearer {TOKEN}"}

# The exact bytes that worked on the ET-2800 (from escputil, research/ET-2800.md).
TESTED_NOZZLE_CHECK = (
    b"\x00\x00\x00\x1b\x01@EJL 1284.4\n@EJL     \n\x1b@\x1b@\x1b(R\x08\x00\x00REMOTE1VI\x02\x00\x00\x00"
    b"NC\x02\x00\x00\x10NC\x02\x00\x00\x00\x1b\x00\x00\x00\x1b\x00\x0c\x1b\x00\x1b\x00"
)
TESTED_HEAD_CLEANING = (
    b"\x00\x00\x00\x1b\x01@EJL 1284.4\n@EJL     \n\x1b@\x1b@\x1b(R\x08\x00\x00REMOTE1CH\x02\x00\x00\x00"
    b"\x1b\x00\x00\x00\x1b\x00\x0c\x1b\x00\x1b\x00"
)


class StubRunner:
    def __init__(self):
        self.maintained = []
        self.gate: asyncio.Event | None = None

    async def run(self, printer, *, now, design="bars"):
        return Outcome(PRINTED, "printed", job_id=9)

    async def status(self, printer):
        return {**ET2800_ATTRS, "document-format-supported": ["image/urf", "application/octet-stream"]}

    async def maintain(self, printer, action):
        if self.gate:
            await self.gate.wait()
        self.maintained.append(action)
        return Outcome(PRINTED, "printed", job_id=20, printer_info={"maintenance": True, "state": "idle"})


class FakeCups:
    def __init__(self):
        self.calls = []

    async def forget_queue(self, queue):
        self.calls.append(("forget", queue))

    async def remove_queue(self, queue):
        self.calls.append(("remove", queue))


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def setup(tmp_path):
    settings = Settings(config_dir=tmp_path, tz=TZ, stagger_minutes=0)
    printers = parse_printers([{"id": "eco", "name": "EcoTank", "uri": "ipp://10.0.0.2/ipp/print"}])
    store = StateStore(tmp_path / "state.json")
    clock = Clock(NOW)
    runner = StubRunner()
    sched = Scheduler(settings, printers, store, runner, Events(None), clock=clock)
    return {"settings": settings, "sched": sched, "store": store, "clock": clock, "runner": runner, "cups": FakeCups()}


def make_client(aiohttp_client, setup, auth):
    return aiohttp_client(create_app(setup["sched"], TOKEN, auth=auth, cups=setup["cups"]))


@pytest.fixture
async def client(aiohttp_client, setup):
    """Signed-in browser session (cookie) for a ClogBot with a password set."""
    c = await make_client(aiohttp_client, setup, Auth("password", PASSWORD, b"k" * 32))
    r = await c.post("/api/login", json={"password": PASSWORD}, headers=CSRF)
    assert r.status == 200
    return c


async def wait_idle(sched, pid="eco"):
    for _ in range(100):
        if not sched.is_running(pid):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("still running")


# ------------------------------------------------------------------ Epson commands


def test_epson_commands_match_the_bytes_tested_on_the_et2800():
    assert epson.command(epson.NOZZLE_CHECK) == TESTED_NOZZLE_CHECK
    assert epson.command(epson.HEAD_CLEANING) == TESTED_HEAD_CLEANING


@pytest.mark.parametrize(
    "model, formats, expected",
    [
        ("EPSON ET-2800 Series", ["image/urf", "application/octet-stream"], True),
        ("EPSON ET-2800 Series", ["image/urf"], False),
        ("Brother MFC-8710DW", ["application/octet-stream"], False),
        (None, None, False),
    ],
)
def test_maintenance_only_for_epson_with_raw_jobs(model, formats, expected):
    assert epson.supports_maintenance({"printer-make-and-model": model, "document-format-supported": formats}) is expected


# ------------------------------------------------------------------ login


def test_session_cookie_rules():
    clock = Clock(1_000_000.0)
    auth = Auth("password", PASSWORD, b"k" * 32, clock=clock)
    cookie, max_age = auth.new_session()
    assert auth.valid_session(cookie)
    assert not auth.valid_session(cookie[:-1] + ("0" if cookie[-1] != "0" else "1"))
    assert not auth.valid_session("garbage")
    clock.now += max_age + 1
    assert not auth.valid_session(cookie)
    # Changing the password signs everyone out.
    clock.now = 1_000_000.0
    assert not Auth("password", "new password", b"k" * 32, clock=clock).valid_session(cookie)


async def test_login_sets_a_strict_httponly_cookie(aiohttp_client, setup):
    c = await make_client(aiohttp_client, setup, Auth("password", PASSWORD, b"k" * 32))
    assert (await (await c.get("/api/session")).json())["signed_in"] is False
    assert (await c.get("/api/status")).status == 401
    r = await c.post("/api/login", json={"password": PASSWORD}, headers=CSRF)
    assert r.status == 200
    header = r.headers["Set-Cookie"]
    assert COOKIE in header and "HttpOnly" in header and "SameSite=Strict" in header
    assert (await c.get("/api/status")).status == 200
    await c.post("/api/logout", headers=CSRF)
    assert (await c.get("/api/status")).status == 401


async def test_wrong_passwords_are_limited(aiohttp_client, setup):
    c = await make_client(aiohttp_client, setup, Auth("password", PASSWORD, b"k" * 32))
    for _ in range(5):
        assert (await c.post("/api/login", json={"password": "nope"}, headers=CSRF)).status == 401
    r = await c.post("/api/login", json={"password": PASSWORD}, headers=CSRF)
    assert r.status == 429


async def test_cookie_requests_that_change_things_need_the_csrf_header(client):
    assert (await client.post("/api/printers/eco/refresh")).status == 403
    assert (await client.post("/api/printers/eco/refresh", headers=CSRF)).status == 200
    assert (await client.post("/api/login", json={"password": PASSWORD})).status == 403


async def test_bearer_token_still_works_without_the_csrf_header(aiohttp_client, setup):
    c = await make_client(aiohttp_client, setup, Auth("password", PASSWORD, b"k" * 32))
    assert (await c.post("/api/printers/eco/refresh", headers=BEARER)).status == 200


async def test_no_password_means_nobody_can_sign_in(aiohttp_client, setup):
    c = await make_client(aiohttp_client, setup, Auth("password", None, b"k" * 32))
    assert (await (await c.get("/api/session")).json())["auth"] == "unconfigured"
    assert (await c.post("/api/login", json={"password": ""}, headers=CSRF)).status == 409
    assert (await c.get("/api/status")).status == 401


async def test_login_can_be_turned_off_explicitly(aiohttp_client, setup):
    c = await make_client(aiohttp_client, setup, Auth("disabled", None, b"k" * 32))
    assert (await c.get("/api/status")).status == 200
    assert (await c.post("/api/printers/eco/refresh")).status == 403  # CSRF header still needed
    assert (await c.post("/api/printers/eco/refresh", headers=CSRF)).status == 200


# ------------------------------------------------------------------ the page


async def test_admin_page_is_served_with_a_strict_csp(aiohttp_client, setup):
    c = await make_client(aiohttp_client, setup, Auth("password", PASSWORD, b"k" * 32))
    r = await c.get("/")
    assert r.status == 200
    assert "assets/app.js" in await r.text()
    assert "script-src 'self'" in r.headers["Content-Security-Policy"]
    for asset in ("app.js", "style.css", "icon.svg"):
        assert (await c.get(f"/assets/{asset}")).status == 200


# ------------------------------------------------------------------ editing printers


async def test_add_printer_makes_an_id_and_saves_the_file(client, setup):
    r = await client.post(
        "/api/printers",
        json={"name": "Office Inkjet!", "mode": "ipp", "uri": "ipp://10.0.0.9/ipp/print", "every_days": 4.5},
        headers=CSRF,
    )
    assert r.status == 201, await r.text()
    body = await r.json()
    assert body["id"] == "office-inkjet"
    assert body["every_days"] == 4.5
    saved = {p.id: p for p in load_printers(setup["settings"].printers_file)}
    assert saved["office-inkjet"].every_days == 4.5
    assert "eco" in saved


async def test_add_printer_reports_every_problem(client):
    r = await client.post(
        "/api/printers",
        json={"name": "Bad", "uri": "http://nope", "every_days": 200, "allowed_hours": "9-5"},
        headers=CSRF,
    )
    assert r.status == 400
    problems = " ".join((await r.json())["problems"])
    assert "ipp://" in problems and "at most 90" in problems and "allowed_hours" in problems


async def test_edit_printer_custom_interval_and_pause(client, setup):
    r = await client.put("/api/printers/eco", json={"every_days": 3, "paused": True}, headers=CSRF)
    assert r.status == 200
    p = setup["sched"].printers["eco"]
    assert p.every_days == 3 and p.paused
    assert setup["cups"].calls == []  # address unchanged, so the CUPS queue stays

    r = await client.put("/api/printers/eco", json={"uri": "ipp://10.0.0.3/ipp/print"}, headers=CSRF)
    assert r.status == 200
    assert setup["cups"].calls == [("forget", "clogbot-eco")]

    assert (await client.put("/api/printers/eco", json={"id": "other"}, headers=CSRF)).status == 400


async def test_choose_designs_and_preview_them(client, setup):
    r = await client.get("/api/designs")
    cat = await r.json()
    assert cat["designs"][0]["id"] == "bars" and len(cat["designs"]) == 11
    assert "bars" not in cat["default"] and len(cat["default"]) == 10
    assert [lv["id"] for lv in cat["levels"]] == ["light", "standard", "heavy", "full"]
    by_id = {d["id"]: d for d in cat["designs"]}
    assert by_id["target"]["levels"] == ["standard", "heavy"]
    assert by_id["dots"]["levels"] == ["light", "standard", "heavy"]

    r = await client.put("/api/printers/eco", json={"designs": ["dots", "bars"]}, headers=CSRF)
    body = await r.json()
    assert r.status == 200 and body["designs"] == ["bars", "dots"] and body["next_design"] == "bars"
    assert setup["sched"].printers["eco"].designs == ("bars", "dots")

    for bad in ([], ["glitter"], "nope"):
        r = await client.put("/api/printers/eco", json={"designs": bad}, headers=CSRF)
        assert r.status == 400, bad

    r = await client.get("/api/designs/honeycomb.svg")
    assert r.status == 200 and r.content_type == "image/svg+xml" and "<path" in await r.text()
    assert (await client.get("/api/designs/glitter.svg")).status == 404
    r = await client.get("/api/printers/eco/page.svg?design=arches")
    assert "Arches" in await r.text()

    r = await client.put("/api/printers/eco", json={"page": "heavy"}, headers=CSRF)
    assert r.status == 200 and (await r.json())["page"] == "heavy"
    r = await client.get("/api/printers/eco/page.svg?design=arches")
    assert "Heavy ink" in await r.text()
    r = await client.get("/api/printers/eco/page.svg?design=dots&page=strip")
    assert "Standard ink" in await r.text()
    assert (await client.put("/api/printers/eco", json={"page": "huge"}, headers=CSRF)).status == 400


async def test_delete_printer_removes_queue_and_history(client, setup):
    await client.post("/api/printers/eco/print?wait=true", headers=CSRF)
    assert setup["store"].get("eco").history
    r = await client.delete("/api/printers/eco", headers=CSRF)
    assert r.status == 200
    assert "eco" not in setup["sched"].printers
    assert "eco" not in setup["store"].printers
    assert ("remove", "clogbot-eco") in setup["cups"].calls
    assert load_printers(setup["settings"].printers_file) == []


def test_interval_limits():
    with pytest.raises(ConfigError):
        parse_printers([{"id": "a", "uri": "ipp://h/ipp/print", "every_days": 0.25}])
    with pytest.raises(ConfigError):
        parse_printers([{"id": "a", "uri": "ipp://h/ipp/print", "every_days": 91}])
    assert parse_printers([{"id": "a", "uri": "ipp://h/ipp/print", "every_days": 90}])[0].every_days == 90


@pytest.mark.simulator
async def test_check_printer_prints_nothing(client, simulator):
    r = await client.post("/api/check", json={"mode": "ipp", "uri": simulator}, headers=CSRF)
    body = await r.json()
    assert body["ok"], body
    assert body["media"]


async def test_check_printer_unreachable(client):
    r = await client.post("/api/check", json={"mode": "ipp", "uri": "ipp://127.0.0.1:9/ipp/print"}, headers=CSRF)
    body = await r.json()
    assert body["ok"] is False and "unreachable" in body["problems"][0]


# ------------------------------------------------------------------ maintenance


async def test_nozzle_check_runs_in_background_and_is_logged(client, setup):
    r = await client.post("/api/printers/eco/nozzle-check", headers=CSRF)
    assert r.status == 202
    await wait_idle(setup["sched"])
    assert setup["runner"].maintained == [epson.NOZZLE_CHECK]
    hist = await (await client.get("/api/printers/eco/history", headers=CSRF)).json()
    assert hist[0]["kind"] == "nozzle_check" and hist[0]["result"] == PRINTED
    # Maintenance doesn't count as the scheduled print.
    assert setup["store"].get("eco").last_success is None


async def test_busy_printer_refuses_a_second_job(client, setup):
    setup["runner"].gate = asyncio.Event()
    assert (await client.post("/api/printers/eco/clean-heads", headers=CSRF)).status == 202
    await asyncio.sleep(0.01)
    view = await (await client.get("/api/printers/eco")).json()
    assert view["activity"] == "head_cleaning"
    assert (await client.post("/api/printers/eco/print", headers=CSRF)).status == 409
    assert (await client.post("/api/printers/eco/nozzle-check", headers=CSRF)).status == 409
    setup["runner"].gate.set()
    await wait_idle(setup["sched"])


async def test_two_cleanings_then_rest(client, setup):
    for _ in range(2):
        assert (await client.post("/api/printers/eco/clean-heads", headers=CSRF)).status == 202
        await wait_idle(setup["sched"])
        setup["clock"].now += timedelta(minutes=5)
    r = await client.post("/api/printers/eco/clean-heads", headers=CSRF)
    assert r.status == 429
    assert (await r.json())["until"] == "2026-11-23T18:00:00+00:00"
    # A nozzle check is still allowed while cleaning rests.
    assert (await client.post("/api/printers/eco/nozzle-check", headers=CSRF)).status == 202
    await wait_idle(setup["sched"])
    setup["clock"].now = NOW + timedelta(hours=6, minutes=1)
    assert (await client.post("/api/printers/eco/clean-heads", headers=CSRF)).status == 202
    await wait_idle(setup["sched"])


async def test_failed_cleanings_dont_count_toward_the_limit(setup):
    sched, store = setup["sched"], setup["store"]
    for _ in range(3):
        store.record_maintenance("eco", when=NOW, kind=epson.HEAD_CLEANING, result=FAILED, reason="offline")
    assert sched.cleaning_blocked_until("eco") is None


def test_old_history_without_kind_still_loads(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"version": 1, "printers": {"eco": {"history": [{"time": "2026-11-01T10:00:00+00:00", '
                    '"result": "printed", "reason": "printed", "trigger": "schedule", "future_field": 1}]}}}')
    store = StateStore(path)
    store.load()
    assert store.get("eco").history[0].kind == "print"


async def test_assets_are_revalidated_so_upgrades_show_up(client):
    r = await client.get("/assets/app.js")
    assert r.status == 200 and r.headers["Cache-Control"] == "no-cache"
