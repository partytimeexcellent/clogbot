import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from clogbot.config import Settings, parse_printers
from clogbot.events import Events
from clogbot.runner import DEFERRED, FAILED, PRINTED, Outcome
from clogbot.scheduler import Busy, Scheduler, due_at, in_window, is_due, is_overdue
from clogbot.state import PrinterState, StateStore

TZ = ZoneInfo("America/New_York")


def printer(**kw):
    return parse_printers([{"id": "eco", "uri": "ipp://10.0.0.2/ipp/print", **kw}])[0]


def at(day, hour=12):
    return datetime(2026, 11, day, hour, 0, tzinfo=TZ)


def test_never_printed_is_due_now():
    assert due_at(printer(), PrinterState()) is None
    assert is_due(printer(), PrinterState(), at(1))


def test_due_after_every_days():
    state = PrinterState(last_success=at(1).isoformat())
    p = printer(every_days=7)
    assert not is_due(p, state, at(7))
    assert is_due(p, state, at(8))


def test_paused_is_never_due_or_overdue():
    state = PrinterState(last_success=at(1).isoformat())
    p = printer(paused=True)
    assert not is_due(p, state, at(30))
    assert not is_overdue(p, state, at(30))


def test_overdue_after_grace():
    state = PrinterState(last_success=at(1).isoformat())
    p = printer(every_days=7, overdue_after_days=3)
    assert not is_overdue(p, state, at(10))
    assert is_overdue(p, state, at(11))


def test_window():
    p = printer(allowed_hours="09:00-20:00")
    assert in_window(p, at(1, 9))
    assert not in_window(p, at(1, 21))


class FakeRunner:
    def __init__(self, results):
        self.results = list(results)
        self.runs = 0
        self.gate: asyncio.Event | None = None

    async def run(self, printer, *, now, design="bars"):
        self.runs += 1
        if self.gate:
            await self.gate.wait()
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]

    async def status(self, printer):
        self.status_checks = getattr(self, "status_checks", 0) + 1
        return {"printer-state": 3, "printer-make-and-model": "EPSON ET-2800 Series",
                "marker-names": ["Black ink"], "marker-levels": [26]}


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def make(tmp_path, results, printers=None, stagger=0):
    settings = Settings(config_dir=tmp_path, tz=TZ, stagger_minutes=stagger)
    store = StateStore(tmp_path / "state.json")
    events = Events(None)
    emitted = []

    async def listener(payload):
        emitted.append(payload)

    events.listeners.append(listener)
    clock = Clock(at(2, 10))
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    sched = Scheduler(settings, printers or [printer()], store, FakeRunner(results), events, clock=clock, sleep=fake_sleep)
    return sched, store, emitted, clock, sleeps


async def settle(sched):
    await asyncio.gather(*sched._tasks)
    await sched.events.drain()


async def test_tick_prints_when_due_and_records_success(tmp_path):
    sched, store, emitted, clock, _ = make(tmp_path, [Outcome(PRINTED, "printed", job_id=7)])
    await sched.tick()
    await settle(sched)
    s = store.get("eco")
    assert s.last_success == clock.now.isoformat(timespec="seconds")
    assert [e["event"] for e in emitted] == ["printed"]
    assert (tmp_path / "state.json").exists()

    # Not due again the same day.
    await sched.tick()
    await settle(sched)
    assert sched.runner.runs == 1


async def test_outside_allowed_hours_waits(tmp_path):
    sched, _, _, clock, _ = make(tmp_path, [Outcome(PRINTED, "printed")])
    clock.now = at(2, 22)
    await sched.tick()
    assert sched.runner.runs == 0


async def test_repeated_failures_reported_once_and_history_collapses(tmp_path):
    sched, store, emitted, clock, _ = make(tmp_path, [Outcome(FAILED, "printer unreachable (x)")])
    for hour in (10, 11, 12):
        clock.now = at(2, hour)
        await sched.tick()
        await settle(sched)
    assert [e["event"] for e in emitted] == ["failed"]
    s = store.get("eco")
    assert s.consecutive_failures == 3
    assert len(s.history) == 1 and s.history[0].count == 3


async def test_deferred_is_not_a_failure(tmp_path):
    sched, store, emitted, _, _ = make(tmp_path, [Outcome(DEFERRED, "printer is busy")])
    await sched.tick()
    await settle(sched)
    assert emitted == []
    assert store.get("eco").consecutive_failures == 0


async def test_overdue_event_once(tmp_path):
    sched, store, emitted, clock, _ = make(tmp_path, [Outcome(FAILED, "offline")])
    store.get("eco").last_success = at(1).isoformat()
    store.get("eco").last_result = FAILED
    store.get("eco").last_reason = "offline"
    clock.now = at(12, 22)  # outside hours: no print attempt, only the overdue check
    await sched.tick()
    await sched.tick()
    await sched.events.drain()
    assert [e["event"] for e in emitted] == ["overdue"]


async def test_print_now_while_printing_is_refused(tmp_path):
    sched, *_ = make(tmp_path, [Outcome(PRINTED, "printed")])
    sched.runner.gate = asyncio.Event()
    first = asyncio.create_task(sched.print_now("eco"))
    await asyncio.sleep(0)
    with pytest.raises(Busy):
        await sched.print_now("eco")
    sched.runner.gate.set()
    assert (await first).result == PRINTED


async def test_prints_are_staggered(tmp_path):
    printers = [printer(), parse_printers([{"id": "two", "uri": "ipp://10.0.0.3/ipp/print"}])[0]]
    sched, _, _, _, sleeps = make(tmp_path, [Outcome(PRINTED, "printed")], printers=printers, stagger=3)
    await sched.tick()
    await settle(sched)
    assert sched.runner.runs == 2
    assert len(sleeps) == 1 and 170 < sleeps[0] <= 180


async def test_unexpected_runner_error_is_recorded(tmp_path):
    sched, store, emitted, _, _ = make(tmp_path, [Outcome(PRINTED, "printed")])

    async def boom(printer, *, now, design="bars"):
        raise RuntimeError("kaput")

    sched.runner.run = boom
    await sched.tick()
    await settle(sched)
    assert store.get("eco").last_result == FAILED
    assert "kaput" in store.get("eco").last_reason


async def test_tick_refreshes_status_of_printers_that_are_not_due(tmp_path):
    sched, store, _, _, _ = make(tmp_path, [Outcome(PRINTED, "printed")], printers=[printer(paused=True)])
    await sched.tick()
    await settle(sched)
    assert sched.runner.runs == 0
    info = store.get("eco").printer_info
    assert info["state"] == "idle" and info["inks"][0]["level"] == 26


async def test_designs_rotate_after_each_good_print(tmp_path):
    p = printer(designs=["dots", "chevrons"])
    sched, store, _emitted, _clock, _sleeps = make(
        tmp_path, [Outcome(PRINTED, "ok"), Outcome(FAILED, "jam"), Outcome(PRINTED, "ok"), Outcome(PRINTED, "ok")], printers=[p]
    )
    seen = []
    real_run = sched.runner.run

    async def run(printer, *, now, design="bars"):
        seen.append(design)
        outcome = await real_run(printer, now=now, design=design)
        return Outcome(outcome.result, outcome.reason, design=design)

    sched.runner.run = run
    for _ in range(4):
        await sched.print_now("eco")
    # Catalogue order, and a failed print doesn't use up its design: it's tried again.
    assert seen == ["chevrons", "dots", "dots", "chevrons"]
    assert [h.design for h in store.get("eco").history] == seen
    assert sched.next_design("eco") == "dots"
