"""What ClogBot remembers between restarts, saved atomically as JSON."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

HISTORY_LIMIT = 200


@dataclass
class HistoryEntry:
    time: str
    result: str
    reason: str
    trigger: str
    job_id: int | None = None
    duration_s: float | None = None
    count: int = 1  # identical repeats (e.g. "offline" every hour) are merged
    first_time: str | None = None
    kind: str = "print"  # print, nozzle_check or head_cleaning
    design: str | None = None  # which test page design printed


@dataclass
class PrinterState:
    last_success: str | None = None
    last_attempt: str | None = None
    last_result: str | None = None
    last_reason: str | None = None
    consecutive_failures: int = 0
    overdue_notified: bool = False
    printer_info: dict[str, Any] = field(default_factory=dict)
    printer_info_time: str | None = None
    history: list[HistoryEntry] = field(default_factory=list)
    design_turn: int = 0  # position in the design rotation; moves on after each good print
    page_count: int | None = None  # the printer's total page counter (SNMP), last reading
    page_count_time: str | None = None
    own_pages: int = 0  # pages ClogBot printed since that reading
    pages_since_check: int = 0  # test pages printed since the last nozzle check
    last_used: str | None = None  # when the counter showed someone else printing
    skip_notified: str | None = None  # last_used value a "skipped" event was sent for
    low_inks: list[str] = field(default_factory=list)  # inks an "ink_low" event was sent for
    added: str | None = None  # when ClogBot first saw this printer; the first test page counts from here

    @property
    def last_success_dt(self) -> datetime | None:
        return datetime.fromisoformat(self.last_success) if self.last_success else None

    @property
    def added_dt(self) -> datetime | None:
        return datetime.fromisoformat(self.added) if self.added else None

    @property
    def last_used_dt(self) -> datetime | None:
        return datetime.fromisoformat(self.last_used) if self.last_used else None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PrinterState":
        fields = HistoryEntry.__dataclass_fields__
        history = [HistoryEntry(**{k: v for k, v in h.items() if k in fields}) for h in data.get("history", [])]
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__ and k != "history"}
        return cls(**known, history=history)


class StateStore:
    def __init__(self, path: Path):
        self.path = path
        self.printers: dict[str, PrinterState] = {}
        self._lock = asyncio.Lock()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text())
            self.printers = {pid: PrinterState.from_dict(p) for pid, p in data.get("printers", {}).items()}
        except (ValueError, TypeError) as exc:
            # Keep the broken file for inspection instead of silently overwriting it.
            backup = self.path.with_suffix(".json.broken")
            os.replace(self.path, backup)
            log.error("state file was unreadable (%s); moved it to %s and starting fresh", exc, backup.name)
            self.printers = {}

    def get(self, printer_id: str) -> PrinterState:
        return self.printers.setdefault(printer_id, PrinterState())

    async def save(self) -> None:
        async with self._lock:
            data = {"version": 1, "printers": {pid: s.to_dict() for pid, s in self.printers.items()}}
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=1))
            os.replace(tmp, self.path)

    def record(
        self,
        printer_id: str,
        *,
        when: datetime,
        result: str,
        reason: str,
        trigger: str,
        job_id: int | None = None,
        duration_s: float | None = None,
        printer_info: dict[str, Any] | None = None,
        design: str | None = None,
    ) -> PrinterState:
        s = self.get(printer_id)
        stamp = when.isoformat(timespec="seconds")
        s.last_attempt = stamp
        s.last_result = result
        s.last_reason = reason
        if result == "printed":
            s.last_success = stamp
            s.own_pages += 1
            s.pages_since_check += 1
            s.design_turn += 1
            s.consecutive_failures = 0
            s.overdue_notified = False
        elif result == "failed":
            s.consecutive_failures += 1
        if printer_info:
            s.printer_info = printer_info
            s.printer_info_time = stamp
        last = next((h for h in reversed(s.history) if h.kind == "print"), None)
        if last and last is s.history[-1] and result != "printed" and last.result == result and last.reason == reason and last.trigger == trigger:
            last.first_time = last.first_time or last.time
            last.time = stamp
            last.count += 1
            return s
        s.history.append(
            HistoryEntry(
                time=stamp,
                result=result,
                reason=reason,
                trigger=trigger,
                job_id=job_id,
                duration_s=round(duration_s, 1) if duration_s is not None else None,
                design=design,
            )
        )
        del s.history[:-HISTORY_LIMIT]
        return s

    def record_maintenance(
        self,
        printer_id: str,
        *,
        when: datetime,
        kind: str,
        result: str,
        reason: str,
        job_id: int | None = None,
        duration_s: float | None = None,
        trigger: str = "manual",
    ) -> PrinterState:
        """Log a nozzle check or head cleaning. Doesn't affect the print schedule."""
        s = self.get(printer_id)
        if result == "printed" and kind == "nozzle_check":
            s.own_pages += 1
            s.pages_since_check = 0
        s.history.append(
            HistoryEntry(
                time=when.isoformat(timespec="seconds"),
                result=result,
                reason=reason,
                trigger=trigger,
                job_id=job_id,
                duration_s=round(duration_s, 1) if duration_s is not None else None,
                kind=kind,
            )
        )
        del s.history[:-HISTORY_LIMIT]
        return s

    def note(self, printer_id: str, *, when: datetime, result: str, reason: str, trigger: str = "schedule") -> None:
        """Add a history line that doesn't change the last result (e.g. a skipped print)."""
        s = self.get(printer_id)
        s.history.append(HistoryEntry(time=when.isoformat(timespec="seconds"), result=result, reason=reason, trigger=trigger))
        del s.history[:-HISTORY_LIMIT]

    def recent(self, printer_id: str, kind: str, result: str, since: datetime) -> list[HistoryEntry]:
        return [
            h
            for h in self.get(printer_id).history
            if h.kind == kind and h.result == result and datetime.fromisoformat(h.time) >= since
        ]
