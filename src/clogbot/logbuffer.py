"""Keep the most recent log lines in memory for the web admin's log page."""

from __future__ import annotations

import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any


class LogBuffer(logging.Handler):
    def __init__(self, size: int = 500):
        super().__init__()
        self.records: deque[dict[str, Any]] = deque(maxlen=size)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad log call must not break logging
            message = str(record.msg)
        if record.exc_info and record.exc_info[1] is not None:
            message += f" ({record.exc_info[1]!r})"
        self.records.append(
            {
                "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="seconds"),
                "level": record.levelname.lower(),
                "logger": record.name,
                "message": message,
            }
        )

    def lines(self, minimum: str = "debug", limit: int = 500) -> list[dict[str, Any]]:
        order = ["debug", "info", "warning", "error", "critical"]
        floor = order.index(minimum) if minimum in order else 0
        picked = [r for r in self.records if order.index(r["level"]) >= floor]
        return picked[-limit:]
