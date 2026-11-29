"""Events (printed, failed, overdue, ...) sent to the log, the webhook and in-process listeners."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Awaitable, Callable

import aiohttp

from . import __version__

log = logging.getLogger(__name__)

PRINTED = "printed"
FAILED = "failed"
DEFERRED = "deferred"
OVERDUE = "overdue"
SKIPPED = "skipped"
INK_LOW = "ink_low"
NOZZLE_CHECK = "nozzle_check"

Listener = Callable[[dict[str, Any]], Awaitable[None]]


class Events:
    def __init__(self, webhook_url: str | None, *, timeout: float = 10):
        self.webhook_url = webhook_url
        self.timeout = timeout
        self.listeners: list[Listener] = []
        self._tasks: set[asyncio.Task] = set()

    def emit(self, event: str, printer_id: str, printer_name: str, when: datetime, **details: Any) -> dict[str, Any]:
        payload = {
            "event": event,
            "printer_id": printer_id,
            "printer_name": printer_name,
            "time": when.isoformat(timespec="seconds"),
            "source": f"clogbot/{__version__}",
            **details,
        }
        log.info("event %s for %s: %s", event, printer_id, details.get("reason", ""))
        targets: list[Awaitable[None]] = [listener(payload) for listener in self.listeners]
        if self.webhook_url:
            targets.append(self._post(payload))
        for coro in targets:
            task = asyncio.create_task(coro)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return payload

    async def _post(self, payload: dict[str, Any]) -> None:
        assert self.webhook_url
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout)) as session:
                async with session.post(
                    self.webhook_url,
                    json=payload,
                    allow_redirects=False,
                    headers={"User-Agent": f"ClogBot/{__version__}"},
                ) as resp:
                    if resp.status >= 300:
                        log.warning("webhook returned HTTP %s for %s", resp.status, payload["event"])
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            log.warning("webhook failed for %s: %s", payload["event"], exc)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
