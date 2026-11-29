"""Deciding when each printer prints, and running prints one at a time per printer.

No cron: a printer is due when its last successful print is older than ``every_days``.
Checks run every ``check_interval_minutes``, so a print missed while the printer or
server was off happens at the first check after both are back (within allowed hours).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Awaitable, Callable

from . import designs, epson
from . import events as ev
from .config import PrinterConfig, Settings
from .runner import DEFERRED, FAILED, PRINTED, Outcome, Runner, printer_summary
from .state import PrinterState, StateStore

log = logging.getLogger(__name__)


def due_at(printer: PrinterConfig, state: PrinterState) -> datetime | None:
    """When the next print is due; None means "now".

    A printer that has never printed counts from when it was added, so adding one
    doesn't print a page straight away. With skip_if_used, someone else printing counts like a test page: the timer starts
    again from when the page counter went up."""
    last = state.last_success_dt or state.added_dt
    used = state.last_used_dt if printer.skip_if_used else None
    if used and (last is None or used > last):
        last = used
    if last is None:
        return None
    return last + timedelta(days=printer.every_days)


def skipped(printer: PrinterConfig, state: PrinterState, now: datetime) -> bool:
    """A test page would be due by now, but the printer was used since the last one."""
    if not printer.skip_if_used or printer.paused or state.last_used_dt is None:
        return False
    last = state.last_success_dt or state.added_dt
    if last is not None and state.last_used_dt <= last:
        return False
    return last is None or now >= last + timedelta(days=printer.every_days)


def low_inks(info: dict) -> list[dict]:
    """Inks at or below the printer's own "low" level."""
    found = []
    for ink in info.get("inks") or []:
        level, low = ink.get("level"), ink.get("low")
        if isinstance(level, int) and isinstance(low, int) and 0 <= level <= low:
            found.append({"name": ink.get("name"), "level": level, "low": low})
    return found


def is_due(printer: PrinterConfig, state: PrinterState, now: datetime) -> bool:
    if printer.paused:
        return False
    when = due_at(printer, state)
    return when is None or now >= when


def is_overdue(printer: PrinterConfig, state: PrinterState, now: datetime) -> bool:
    when = due_at(printer, state)
    if when is None or printer.paused:
        return False
    return now >= when + timedelta(days=printer.overdue_after_days)


def in_window(printer: PrinterConfig, now: datetime) -> bool:
    return printer.allowed_hours.contains(now.timetz().replace(tzinfo=None))


# Epson's advice: if two cleanings don't clear a clog, let the printer rest for hours.
CLEANINGS_ALLOWED = 2
CLEANING_WINDOW = timedelta(hours=6)


class Busy(Exception):
    pass


class CoolingDown(Exception):
    def __init__(self, message: str, until: datetime):
        super().__init__(message)
        self.until = until


class Scheduler:
    def __init__(
        self,
        settings: Settings,
        printers: list[PrinterConfig],
        store: StateStore,
        runner: Runner,
        events: ev.Events,
        *,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], asyncio.Future] = asyncio.sleep,
        page_counter: Callable[[PrinterConfig], Awaitable[int | None]] | None = None,
    ):
        self.settings = settings
        self.store = store
        self.runner = runner
        self.events = events
        self.clock = clock or (lambda: datetime.now(settings.tz))
        self.sleep = sleep
        self.page_counter = page_counter
        self.printers: dict[str, PrinterConfig] = {}
        self._running: dict[str, str] = {}  # printer id -> what it is doing
        self._tasks: set[asyncio.Task] = set()
        self._stagger_lock = asyncio.Lock()
        self._last_start: float | None = None
        self.set_printers(printers)

    def set_printers(self, printers: list[PrinterConfig]) -> None:
        self.printers = {p.id: p for p in printers}
        now = self.clock().isoformat(timespec="seconds")
        for p in printers:
            if p.id not in self.store.printers:  # new to ClogBot: start its timer now
                self.store.get(p.id).added = now

    def is_running(self, printer_id: str) -> bool:
        return printer_id in self._running

    def activity(self, printer_id: str) -> str | None:
        """"printing", "nozzle_check", "head_cleaning" or None."""
        return self._running.get(printer_id)

    def cleaning_blocked_until(self, printer_id: str) -> datetime | None:
        now = self.clock()
        done = self.store.recent(printer_id, epson.HEAD_CLEANING, PRINTED, now - CLEANING_WINDOW)
        if len(done) < CLEANINGS_ALLOWED:
            return None
        oldest = sorted(datetime.fromisoformat(h.time) for h in done)[-CLEANINGS_ALLOWED]
        return oldest + CLEANING_WINDOW

    # ------------------------------------------------------------ checks

    async def tick(self) -> None:
        now = self.clock()
        changed = False
        for printer in self.printers.values():
            state = self.store.get(printer.id)
            if is_overdue(printer, state, now) and not state.overdue_notified:
                state.overdue_notified = True
                changed = True
                self.events.emit(
                    ev.OVERDUE,
                    printer.id,
                    printer.name,
                    now,
                    reason=f"no successful print since {state.last_success}",
                    last_success=state.last_success,
                    last_reason=state.last_reason,
                )
            if skipped(printer, state, now) and state.skip_notified != state.last_used:
                state.skip_notified = state.last_used
                changed = True
                when = due_at(printer, state)
                reason = f"the printer was used on {state.last_used}, so no test page is needed yet"
                self.store.note(printer.id, when=now, result=ev.SKIPPED, reason=reason)
                self.events.emit(
                    ev.SKIPPED, printer.id, printer.name, now, reason=reason, last_used=state.last_used,
                    next_due=when.isoformat(timespec="seconds") if when else None,
                )
            if printer.id in self._running:
                continue
            if is_due(printer, state, now) and in_window(printer, now):
                self._start(printer, "schedule")
            else:
                # Keep status and ink levels fresh for the web admin. Query only, never prints.
                self._background(self._quiet_refresh(printer.id), f"status-{printer.id}")
        if changed:
            await self.store.save()

    def _background(self, coro, name: str) -> None:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _quiet_refresh(self, printer_id: str) -> None:
        try:
            await self.refresh_status(printer_id)
        except Exception as exc:  # noqa: BLE001 - an offline printer is normal here
            log.debug("%s: status check failed: %s", printer_id, exc)

    def _start(self, printer: PrinterConfig, trigger: str) -> asyncio.Task:
        self._running[printer.id] = "printing"
        task = asyncio.create_task(self._run(printer, trigger), name=f"print-{printer.id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def print_now(self, printer_id: str) -> Outcome:
        """Print immediately, ignoring the schedule (pre-flight checks still apply)."""
        printer = self.printers.get(printer_id)
        if printer is None:
            raise KeyError(printer_id)
        if printer_id in self._running:
            raise Busy(f"{printer_id} is already printing")
        return await self._start(printer, "manual")

    async def maintain(self, printer_id: str, action: str) -> Outcome:
        """Run an Epson nozzle check or head cleaning. Doesn't change the print schedule."""
        printer = self.printers.get(printer_id)
        if printer is None:
            raise KeyError(printer_id)
        if action not in epson.ACTIONS:
            raise ValueError(action)
        if printer_id in self._running:
            raise Busy(f"{printer.name} is busy ({self._running[printer_id].replace('_', ' ')})")
        if action == epson.HEAD_CLEANING and (until := self.cleaning_blocked_until(printer_id)):
            raise CoolingDown(
                f"{CLEANINGS_ALLOWED} cleanings in the last {CLEANING_WINDOW.seconds // 3600} hours. "
                "Let the printer rest so ink can soak through, then run a nozzle check first.",
                until,
            )
        self._running[printer_id] = action
        try:
            return await self._maintain(printer, action, "manual")
        finally:
            self._running.pop(printer_id, None)

    async def _maintain(self, printer: PrinterConfig, action: str, trigger: str) -> Outcome:
        log.info("%s: starting %s (%s)", printer.id, epson.LABELS[action], trigger)
        try:
            outcome = await self.runner.maintain(printer, action)
        except Exception as exc:  # noqa: BLE001
            log.exception("%s: unexpected error", printer.id)
            outcome = Outcome(FAILED, f"internal error: {exc}")
        state = self.store.record_maintenance(
            printer.id,
            when=self.clock(),
            kind=action,
            result=outcome.result,
            reason=outcome.reason,
            job_id=outcome.job_id,
            duration_s=outcome.duration_s,
            trigger=trigger,
        )
        if outcome.printer_info:
            state.printer_info = outcome.printer_info
            state.printer_info_time = self.clock().isoformat(timespec="seconds")
            self._check_inks(printer, state)
        await self.store.save()
        if trigger == "schedule" and action == epson.NOZZLE_CHECK:
            if outcome.result == PRINTED:
                self.events.emit(
                    ev.NOZZLE_CHECK, printer.id, printer.name, self.clock(), job_id=outcome.job_id,
                    reason="printed a nozzle check: look for gaps or missing lines in the pattern",
                )
            else:
                log.warning("%s: scheduled nozzle check didn't print: %s", printer.id, outcome.reason)
        return outcome

    def nozzle_check_due(self, printer: PrinterConfig) -> bool:
        """A nozzle check goes with the next scheduled test page."""
        state = self.store.get(printer.id)
        return (
            printer.nozzle_check_every > 0
            and printer.mode == "ipp"
            and bool(state.printer_info.get("maintenance"))
            and state.pages_since_check >= printer.nozzle_check_every
        )

    def next_design(self, printer_id: str) -> str:
        """The design the printer's next test page will use (before any paper-size fallback)."""
        printer = self.printers[printer_id]
        return designs.next_design(printer.designs, self.store.get(printer_id).design_turn)

    async def refresh_status(self, printer_id: str) -> PrinterState:
        """Ask the printer for its current status (ink levels etc.) without printing."""
        printer = self.printers[printer_id]
        state = self.store.get(printer_id)
        attrs = await self.runner.status(printer)
        state.printer_info = printer_summary(attrs)
        state.printer_info_time = self.clock().isoformat(timespec="seconds")
        self._check_inks(printer, state)
        await self._read_counter(printer, state)
        await self.store.save()
        return state

    async def _read_counter(self, printer: PrinterConfig, state: PrinterState) -> None:
        """Note when the page counter went up by more than ClogBot's own pages."""
        if self.page_counter is None or printer.mode != "ipp" or printer.id in self._running:
            return
        try:
            count = await self.page_counter(printer)
        except Exception as exc:  # noqa: BLE001 - SNMP is optional
            log.debug("%s: page counter unavailable: %s", printer.id, exc)
            return
        if count is None:
            return
        now = self.clock()
        if state.page_count is not None and count - state.page_count > state.own_pages:
            log.info("%s: printed %d page(s) since the last check; counts as used",
                     printer.id, count - state.page_count - state.own_pages)
            state.last_used = now.isoformat(timespec="seconds")
        state.page_count = count
        state.page_count_time = now.isoformat(timespec="seconds")
        state.own_pages = 0

    def _check_inks(self, printer: PrinterConfig, state: PrinterState) -> None:
        """Send "ink_low" once when an ink reaches its low level; again after a refill."""
        low = low_inks(state.printer_info)
        names = [str(i["name"]) for i in low]
        new = [i for i in low if str(i["name"]) not in state.low_inks]
        if new and state.printer_info.get("inks"):
            reason = ", ".join(f"{i['name']} is low ({i['level']}%)" for i in new)
            self.events.emit(ev.INK_LOW, printer.id, printer.name, self.clock(), reason=reason, inks=low)
        if state.printer_info.get("inks"):
            state.low_inks = names

    async def _run(self, printer: PrinterConfig, trigger: str) -> Outcome:
        try:
            await self._wait_for_stagger()
            now = self.clock()
            design = self.next_design(printer.id)
            log.info("%s: starting %s maintenance print (%s)", printer.id, trigger, design)
            try:
                outcome = await self.runner.run(printer, now=now, design=design)
            except Exception as exc:  # noqa: BLE001 - never let one printer kill the scheduler
                log.exception("%s: unexpected error", printer.id)
                outcome = Outcome(FAILED, f"internal error: {exc}")
            await self._record(printer, trigger, now, outcome)
            if outcome.result == PRINTED and trigger == "schedule" and self.nozzle_check_due(printer):
                self._running[printer.id] = epson.NOZZLE_CHECK
                await self._maintain(printer, epson.NOZZLE_CHECK, "schedule")
            return outcome
        finally:
            self._running.pop(printer.id, None)

    async def _wait_for_stagger(self) -> None:
        """Keep job starts at least stagger_minutes apart across all printers."""
        gap = self.settings.stagger_minutes * 60
        async with self._stagger_lock:
            if self._last_start is not None:
                wait = self._last_start + gap - time.monotonic()
                if wait > 0:
                    await self.sleep(wait)
            self._last_start = time.monotonic()

    async def _record(self, printer: PrinterConfig, trigger: str, when: datetime, outcome: Outcome) -> None:
        state = self.store.get(printer.id)
        repeat = (
            outcome.result != PRINTED
            and state.last_result == outcome.result
            and state.last_reason == outcome.reason
        )
        self.store.record(
            printer.id,
            when=self.clock(),
            result=outcome.result,
            reason=outcome.reason,
            trigger=trigger,
            job_id=outcome.job_id,
            duration_s=outcome.duration_s,
            printer_info=outcome.printer_info,
            design=outcome.design,
        )
        if outcome.printer_info:
            self._check_inks(printer, state)
        await self.store.save()
        details = {"reason": outcome.reason, "trigger": trigger, "job_id": outcome.job_id}
        if outcome.design:
            details["design"] = outcome.design
        if outcome.result == PRINTED:
            self.events.emit(ev.PRINTED, printer.id, printer.name, when, **details)
        elif outcome.result == FAILED:
            # Report a failure once, not every hour while the printer stays off; the
            # "overdue" event covers a printer that stays unavailable for days.
            if trigger == "manual" or not repeat:
                self.events.emit(
                    ev.FAILED,
                    printer.id,
                    printer.name,
                    when,
                    consecutive_failures=state.consecutive_failures,
                    **details,
                )
        elif outcome.result == DEFERRED:
            log.info("%s: deferred (%s); will try again at the next check", printer.id, outcome.reason)

    # ------------------------------------------------------------ main loop

    async def run_forever(self) -> None:
        interval = self.settings.check_interval_minutes * 60
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("scheduler check failed")
            await self.sleep(interval)

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
