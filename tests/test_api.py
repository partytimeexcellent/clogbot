from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from clogbot.api import create_app, load_or_create_token
from clogbot.config import Settings, parse_printers
from clogbot.events import Events
from clogbot.runner import PRINTED, Outcome
from clogbot.scheduler import Scheduler
from clogbot.state import StateStore

from .conftest import ET2800_ATTRS

TOKEN = "s3cret-token"


class StubRunner:
    async def run(self, printer, *, now, design="bars"):
        return Outcome(PRINTED, "printed", job_id=9)

    async def status(self, printer):
        return ET2800_ATTRS


@pytest.fixture
async def client(tmp_path, aiohttp_client):
    tz = ZoneInfo("UTC")
    settings = Settings(config_dir=tmp_path, tz=tz, stagger_minutes=0)
    printers = parse_printers([{"id": "eco", "name": "EcoTank", "uri": "ipp://10.0.0.2/ipp/print"}])
    sched = Scheduler(settings, printers, StateStore(tmp_path / "state.json"), StubRunner(), Events(None),
                      clock=lambda: datetime(2026, 11, 23, 12, tzinfo=tz))
    return await aiohttp_client(create_app(sched, TOKEN))


AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def test_health_needs_no_token(client):
    r = await client.get("/api/health")
    assert r.status == 200


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}])
async def test_everything_else_needs_the_token(client, headers):
    r = await client.get("/api/status", headers=headers)
    assert r.status == 401
    r = await client.post("/api/printers/eco/print", headers=headers)
    assert r.status == 401


async def test_status_and_print(client):
    r = await client.get("/api/status", headers=AUTH)
    body = await r.json()
    assert body["printers"][0]["id"] == "eco"
    assert body["printers"][0]["next_due"] == "2026-11-30T12:00:00+00:00"  # a week after it was added

    r = await client.post("/api/printers/eco/print?wait=true", headers=AUTH)
    assert r.status == 200
    assert (await r.json())["job_id"] == 9

    r = await client.get("/api/printers/eco/history", headers=AUTH)
    assert (await r.json())[0]["trigger"] == "manual"


async def test_unknown_printer(client):
    r = await client.get("/api/printers/nope", headers=AUTH)
    assert r.status == 404


async def test_page_preview_uses_loaded_paper(client):
    r = await client.get("/api/printers/eco/page.pdf", headers=AUTH)
    assert r.status == 200
    assert b"/MediaBox [0 0 612 792]" in await r.read()
    r = await client.get("/api/printers/eco/page.svg", headers=AUTH)
    assert "<svg" in await r.text()


def test_token_created_once_with_private_permissions(tmp_path):
    settings = Settings(config_dir=tmp_path)
    token = load_or_create_token(settings)
    assert len(token) > 30
    assert (tmp_path / "api_token").stat().st_mode & 0o077 == 0
    assert load_or_create_token(settings) == token
