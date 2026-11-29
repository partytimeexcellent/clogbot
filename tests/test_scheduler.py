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
    for p in sched.printers.values():
        store.get(p.id).added = None  # known from before, never printed: due now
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


# ------------------------------------------------------------------ skip if used


def test_use_restarts_the_timer_only_when_turned_on():
    from clogbot.scheduler import skipped

    state = PrinterState(last_success=at(1).isoformat(), last_used=at(5).isoformat())
    assert due_at(printer(every_days=7), state) == at(8)
    p = printer(every_days=7, skip_if_used=True)
    assert due_at(p, state) == at(12)
    assert not is_due(p, state, at(9)) and not skipped(p, state, at(7)) and skipped(p, state, at(9))
    # Use before the last test page doesn't matter.
    assert due_at(p, PrinterState(last_success=at(5).isoformat(), last_used=at(1).isoformat())) == at(12)
    # Used but never printed by ClogBot: no test page needed yet.
    assert due_at(p, PrinterState(last_used=at(5).isoformat())) == at(12)


def make_counted(tmp_path, counts, **kw):
    sched, store, emitted, clock, sleeps = make(tmp_path, [Outcome(PRINTED, "printed")], **kw)
    readings = list(counts)

    async def counter(p):
        return readings.pop(0)

    sched.page_counter = counter
    return sched, store, emitted, clock


async def test_page_counter_marks_use_but_not_clogbots_own_pages(tmp_path):
    sched, store, emitted, clock = make_counted(tmp_path, [100, 100, 101, 103], printers=[printer(skip_if_used=True)])
    state = store.get("eco")
    await sched.refresh_status("eco")  # first reading: a baseline
    assert state.page_count == 100 and state.last_used is None
    await sched.refresh_status("eco")
    assert state.last_used is None
    # ClogBot printed one page; the counter going up by one isn't "used".
    store.record("eco", when=clock.now, result=PRINTED, reason="printed", trigger="schedule")
    await sched.refresh_status("eco")
    assert state.page_count == 101 and state.last_used is None and state.own_pages == 0
    clock.now = at(3, 15)
    await sched.refresh_status("eco")
    assert state.last_used == at(3, 15).isoformat(timespec="seconds")


async def test_skipped_print_is_reported_once_and_not_printed(tmp_path):
    p = printer(skip_if_used=True, every_days=7)
    sched, store, emitted, clock = make_counted(tmp_path, [50] * 10, printers=[p])
    state = store.get("eco")
    state.last_success = at(1, 10).isoformat()
    state.last_used = at(5, 10).isoformat()
    clock.now = at(9, 10)  # a test page was due on the 8th
    await sched.tick()
    await settle(sched)
    await sched.tick()
    await settle(sched)
    assert sched.runner.runs == 0
    assert [e["event"] for e in emitted] == ["skipped"]
    assert emitted[0]["next_due"] == at(12, 10).isoformat(timespec="seconds")
    assert state.history[-1].result == "skipped" and state.last_result is None
    clock.now = at(12, 10)
    await sched.tick()
    await settle(sched)
    assert sched.runner.runs == 1


async def test_no_counter_for_cups_printers_or_without_snmp(tmp_path):
    cups = parse_printers([{"id": "eco", "mode": "cups_remote", "uri": "ipp://cups:631/printers/Q"}])[0]
    sched, store, _, _ = make_counted(tmp_path, [], printers=[cups])
    await sched.refresh_status("eco")  # would fail if it asked the counter
    assert store.get("eco").page_count is None

    sched, store, _, _ = make_counted(tmp_path, [], printers=[printer()])

    async def broken(p):
        raise OSError("no SNMP")

    sched.page_counter = broken
    await sched.refresh_status("eco")
    assert store.get("eco").page_count is None


# ------------------------------------------------------------------ ink low


async def test_ink_low_event_once_per_ink_and_again_after_refill(tmp_path):
    sched, store, emitted, _clock, _ = make(tmp_path, [Outcome(PRINTED, "printed")], printers=[printer(paused=True)])
    levels = {"Black ink": 30, "Cyan ink": 70}

    async def status(p):
        return {"printer-state": 3, "marker-names": list(levels), "marker-levels": list(levels.values()),
                "marker-low-levels": [15, 15]}

    sched.runner.status = status
    await sched.refresh_status("eco")
    assert emitted == []
    levels["Black ink"] = 12
    await sched.refresh_status("eco")
    await sched.refresh_status("eco")
    levels["Cyan ink"] = 15
    await sched.refresh_status("eco")
    await sched.events.drain()
    assert [(e["event"], e["reason"]) for e in emitted] == [
        ("ink_low", "Black ink is low (12%)"), ("ink_low", "Cyan ink is low (15%)")]
    assert [i["name"] for i in emitted[1]["inks"]] == ["Black ink", "Cyan ink"]
    levels["Black ink"] = 100  # refilled
    await sched.refresh_status("eco")
    levels["Black ink"] = 10
    await sched.refresh_status("eco")
    await sched.events.drain()
    assert [e["reason"] for e in emitted][-1] == "Black ink is low (10%)"


async def test_unknown_levels_are_never_low(tmp_path):
    from clogbot.scheduler import low_inks

    assert low_inks({"inks": [{"name": "K", "level": -3, "low": 15}, {"name": "C", "level": 10, "low": None}]}) == []


# ------------------------------------------------------------------ scheduled nozzle check


def test_nozzle_check_every_setting():
    from clogbot.config import ConfigError

    assert printer().nozzle_check_every == 0
    assert printer(nozzle_check_every=4).nozzle_check_every == 4
    assert printer(nozzle_check_every="6").to_dict()["nozzle_check_every"] == 6
    for bad in (-1, 53, 2.5, True, "often"):
        with pytest.raises(ConfigError, match="nozzle_check_every"):
            printer(nozzle_check_every=bad)


def with_maintenance(sched, store):
    calls = []

    async def maintain(p, action):
        calls.append(action)
        return Outcome(PRINTED, "printed", job_id=99)

    sched.runner.maintain = maintain
    store.get("eco").printer_info = {"maintenance": True}
    return calls


async def test_nozzle_check_after_every_nth_scheduled_page(tmp_path):
    sched, store, emitted, clock, _ = make(tmp_path, [Outcome(PRINTED, "printed")], printers=[printer(nozzle_check_every=2, every_days=7)])
    calls = with_maintenance(sched, store)
    await sched.tick()
    await settle(sched)
    assert calls == [] and store.get("eco").pages_since_check == 1
    await sched.print_now("eco")  # manual pages count, but never trigger a check themselves
    await settle(sched)
    assert calls == [] and store.get("eco").pages_since_check == 2
    clock.now += timedelta(days=7)
    await sched.tick()
    await settle(sched)
    assert calls == ["nozzle_check"]
    state = store.get("eco")
    assert state.pages_since_check == 0
    assert [(h.kind, h.trigger) for h in state.history][-1] == ("nozzle_check", "schedule")
    assert [e["event"] for e in emitted] == ["printed", "printed", "printed", "nozzle_check"]
    assert not sched.is_running("eco")


async def test_no_scheduled_nozzle_check_when_off_or_unsupported(tmp_path):
    for p, supported in ((printer(), True), (printer(nozzle_check_every=1), False)):
        sched, store, _, _, _ = make(tmp_path, [Outcome(PRINTED, "printed")], printers=[p])
        calls = with_maintenance(sched, store)
        store.get("eco").printer_info = {"maintenance": supported}
        await sched.tick()
        await settle(sched)
        assert sched.runner.runs == 1 and calls == []


async def test_a_manual_nozzle_check_restarts_the_count(tmp_path):
    sched, store, _, _, _ = make(tmp_path, [Outcome(PRINTED, "printed")], printers=[printer(nozzle_check_every=3)])
    with_maintenance(sched, store)
    store.get("eco").pages_since_check = 2
    await sched.maintain("eco", "nozzle_check")
    assert store.get("eco").pages_since_check == 0


# ------------------------------------------------------------------ newly added printers


async def test_a_new_printer_waits_a_cycle_before_its_first_page(tmp_path):
    sched, store, emitted, clock, _ = make(tmp_path, [Outcome(PRINTED, "printed")])
    sched.set_printers([printer(), printer(id="new", name="New")])
    state = store.get("new")
    assert state.added == at(2, 10).isoformat(timespec="seconds")
    assert due_at(sched.printers["new"], state) == at(2, 10) + timedelta(days=7)

    await sched.tick()
    await settle(sched)
    assert [e["printer_id"] for e in emitted if e["event"] == "printed"] == ["eco"]  # only the known one

    clock.now = at(9, 10)
    await sched.tick()
    await settle(sched)
    assert store.get("new").last_result == PRINTED


async def test_saving_printers_again_doesnt_restart_the_timer(tmp_path):
    sched, store, _, clock, _ = make(tmp_path, [])
    sched.set_printers([printer(id="new", name="New")])
    first = store.get("new").added
    clock.now = at(5, 10)
    sched.set_printers([printer(id="new", name="New", every_days=3)])
    assert store.get("new").added == first
    assert is_due(sched.printers["new"], store.get("new"), clock.now)  # 3 days after it was added
