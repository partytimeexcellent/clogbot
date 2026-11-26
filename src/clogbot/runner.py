"""One maintenance print, start to finish: pre-flight, paper choice, submit, track."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable

from . import epson, ipp
from .config import PrinterConfig
from .page import Media, media_from_keyword, render_pdf, resolve_design

log = logging.getLogger(__name__)

PRINTED = "printed"
FAILED = "failed"
DEFERRED = "deferred"  # printer busy; try again at the next check, not a failure

PREFLIGHT_ATTRS = [
    "printer-state",
    "printer-state-reasons",
    "printer-state-message",
    "printer-is-accepting-jobs",
    "media-ready",
    "media-default",
    "media-col-ready",
    "media-col-default",
    "marker-names",
    "marker-colors",
    "marker-levels",
    "marker-low-levels",
    "printer-make-and-model",
    "document-format-supported",
]

# printer-state-reasons that mean "a person has to do something" (RFC 8011 / PWG 5100.x).
BLOCKING_REASONS = {
    "media-empty": "out of paper",
    "media-needed": "out of paper",
    "media-jam": "paper jam",
    "marker-supply-empty": "out of ink",
    "marker-waste-full": "ink waste pad full",
    "door-open": "a door or cover is open",
    "cover-open": "a door or cover is open",
    "input-tray-missing": "paper tray missing",
    "output-tray-missing": "output tray missing",
    "output-area-full": "output tray full",
    "shutdown": "shutting down",
    "paused": "paused",
    "offline": "offline",
    "other": "an error",
}


@dataclass
class Outcome:
    result: str
    reason: str
    job_id: int | None = None
    duration_s: float | None = None
    printer_info: dict[str, Any] = field(default_factory=dict)
    design: str | None = None  # the test page design that was sent


class PrinterProblem(Exception):
    def __init__(self, reason: str, *, deferred: bool = False, info: dict[str, Any] | None = None):
        self.reason = reason
        self.deferred = deferred
        self.info = info or {}
        super().__init__(reason)


def _reasons(attrs: dict[str, Any]) -> list[str]:
    return [str(r) for r in ipp.as_list(attrs.get("printer-state-reasons")) if r and r != "none"]


def printer_summary(attrs: dict[str, Any]) -> dict[str, Any]:
    """The parts of the printer's status worth keeping in state and showing to people."""
    names = ipp.as_list(attrs.get("marker-names"))
    levels = ipp.as_list(attrs.get("marker-levels"))
    lows = ipp.as_list(attrs.get("marker-low-levels"))
    colours = ipp.as_list(attrs.get("marker-colors"))
    inks = []
    for i, name in enumerate(names):
        inks.append(
            {
                "name": name,
                "color": colours[i] if i < len(colours) else None,
                "level": levels[i] if i < len(levels) else None,
                "low": lows[i] if i < len(lows) else None,
            }
        )
    return {
        "state": ipp.PRINTER_STATES.get(attrs.get("printer-state"), "unknown"),
        "reasons": _reasons(attrs),
        "model": attrs.get("printer-make-and-model"),
        "media": attrs.get("media-ready") if isinstance(attrs.get("media-ready"), str) else ipp.as_list(attrs.get("media-ready")),
        "inks": inks,
        "maintenance": epson.supports_maintenance(attrs),
    }


def check_ready(attrs: dict[str, Any]) -> None:
    """Raise PrinterProblem if the printer can't take a maintenance print right now."""
    state = ipp.PRINTER_STATES.get(attrs.get("printer-state"), "unknown")
    problems = []
    for reason in _reasons(attrs):
        # "-report" and "-warning" suffixes are informational (e.g. marker-supply-low-warning).
        if reason.endswith(("-report", "-warning")):
            continue
        base = reason.removesuffix("-error")
        if base in BLOCKING_REASONS:
            problems.append(BLOCKING_REASONS[base])
    if problems:
        raise PrinterProblem(", ".join(dict.fromkeys(problems)))
    if state == "stopped":
        message = attrs.get("printer-state-message") or "printer is stopped"
        raise PrinterProblem(str(message))
    if attrs.get("printer-is-accepting-jobs") is False:
        raise PrinterProblem("printer is not accepting jobs")
    if state == "processing":
        raise PrinterProblem("printer is busy", deferred=True)


def _margins_from(col: dict[str, Any]) -> tuple[float, float, float, float] | None:
    keys = ("media-top-margin", "media-right-margin", "media-bottom-margin", "media-left-margin")
    if all(isinstance(col.get(k), int) for k in keys):
        return tuple(col[k] / 100 for k in keys)  # hundredths of mm -> mm
    return None


def choose_media(configured: str, attrs: dict[str, Any]) -> Media:
    """Pick the paper: the user's choice, else what is loaded, else the printer's default.

    Never guesses: if the printer reports nothing usable, the print fails with a clear
    reason rather than risking a paper-size prompt on the printer's panel.
    """
    if configured and configured != "auto":
        keyword = configured
    else:
        ready = ipp.as_list(attrs.get("media-ready"))
        default = attrs.get("media-default")
        keyword = next((m for m in ready if isinstance(m, str) and m), None) or default
    if not keyword or not isinstance(keyword, str):
        raise PrinterProblem("the printer did not report which paper is loaded; set media in the printer's settings")
    try:
        media = media_from_keyword(keyword)
    except ValueError as exc:
        raise PrinterProblem(str(exc)) from exc

    # Margins come from the matching media-col-ready entry when the printer gives them.
    for col in ipp.as_list(attrs.get("media-col-ready")) + ipp.as_list(attrs.get("media-col-default")):
        if not isinstance(col, dict):
            continue
        size = col.get("media-size") or {}
        if (
            abs(size.get("x-dimension", 0) / 100 - media.width_mm) < 1.5
            and abs(size.get("y-dimension", 0) / 100 - media.height_mm) < 1.5
        ):
            margins = _margins_from(col)
            if margins:
                return Media(media.keyword, media.width_mm, media.height_mm, margins)
    return media


def job_attributes(media: Media) -> list[ipp.Attr]:
    return [
        ipp.Attr("media", ipp.TAG_KEYWORD, media.keyword),
        ipp.Attr("print-color-mode", ipp.TAG_KEYWORD, "color"),
        ipp.Attr("print-quality", ipp.TAG_ENUM, 4),  # normal
        ipp.Attr("print-scaling", ipp.TAG_KEYWORD, "none"),
        ipp.Attr("copies", ipp.TAG_INTEGER, 1),
    ]


ClientFactory = Callable[[str], ipp.IPPClient]


class Runner:
    def __init__(
        self,
        *,
        ensure_queue: Callable[[PrinterConfig], Awaitable[str]],
        job_timeout_s: float,
        poll_interval_s: float = 5,
        client_factory: ClientFactory = ipp.IPPClient,
        clock: Callable[[], datetime] = datetime.now,
    ):
        self.ensure_queue = ensure_queue
        self.job_timeout_s = job_timeout_s
        self.poll_interval_s = poll_interval_s
        self.client = client_factory
        self.clock = clock

    async def status(self, printer: PrinterConfig) -> dict[str, Any]:
        attrs = await self.client(printer.uri).get_printer_attributes(PREFLIGHT_ATTRS)
        return attrs

    async def run(self, printer: PrinterConfig, *, now: datetime, design: str = "bars") -> Outcome:
        started = time.monotonic()
        info: dict[str, Any] = {}
        try:
            # 1. Pre-flight. The query also wakes a sleeping printer.
            try:
                attrs = await self.status(printer)
            except ipp.IPPError as exc:
                raise PrinterProblem(f"printer unreachable ({exc})") from exc
            info = printer_summary(attrs)
            check_ready(attrs)
            media = choose_media(printer.media, attrs)

            # 2. Where the job goes: our CUPS queue (ipp) or the remote CUPS queue.
            if printer.mode == "ipp":
                try:
                    target = await self.ensure_queue(printer)
                except Exception as exc:  # noqa: BLE001 - lpadmin errors are reported as text
                    raise PrinterProblem(f"could not set up the print queue ({exc})") from exc
            else:
                target = printer.uri
            client = self.client(target)

            # 3. Submit.
            design = resolve_design(media, printer.page, design)
            pdf = render_pdf(media, printer.page, printer.name, now, design)
            try:
                job_id, _ = await client.print_job(
                    pdf, "application/pdf", f"ClogBot maintenance {now:%Y-%m-%d}", job_attributes(media)
                )
            except ipp.IPPError as exc:
                raise PrinterProblem(f"printer rejected the job ({exc})") from exc
            log.info("%s: job %s submitted (%s, %s, %s)", printer.id, job_id, media.keyword, printer.page, design)

            # 4. Track until the job is really finished.
            outcome = await self._track(printer, client, job_id, started, info)
            outcome.design = design
            return outcome
        except PrinterProblem as problem:
            result = DEFERRED if problem.deferred else FAILED
            return Outcome(result, problem.reason, duration_s=time.monotonic() - started, printer_info=info)

    async def maintain(self, printer: PrinterConfig, action: str) -> Outcome:
        """Send an Epson nozzle check or head cleaning straight to the printer.

        Goes to the printer's own IPP address, not through CUPS, which would try to
        convert the raw command. Returns PRINTED when the printer finished the job.
        """
        started = time.monotonic()
        info: dict[str, Any] = {}
        label = epson.LABELS[action]
        try:
            if printer.mode != "ipp":
                raise PrinterProblem(f"{label} needs a printer added with its own address (mode ipp)")
            try:
                attrs = await self.status(printer)
            except ipp.IPPError as exc:
                raise PrinterProblem(f"printer unreachable ({exc})") from exc
            info = printer_summary(attrs)
            if not info["maintenance"]:
                raise PrinterProblem(f"{label} is only available for Epson printers that accept raw jobs")
            check_ready(attrs)
            client = self.client(printer.uri)
            try:
                job_id, _ = await client.print_job(
                    epson.command(action), epson.RAW_FORMAT, f"ClogBot {label}", []
                )
            except ipp.IPPError as exc:
                raise PrinterProblem(f"printer rejected the {label} ({exc})") from exc
            log.info("%s: %s sent as job %s", printer.id, label, job_id)
            return await self._track(printer, client, job_id, started, info)
        except PrinterProblem as problem:
            result = DEFERRED if problem.deferred else FAILED
            return Outcome(result, problem.reason, duration_s=time.monotonic() - started, printer_info=info)

    async def _track(
        self, printer: PrinterConfig, client: ipp.IPPClient, job_id: int, started: float, info: dict[str, Any]
    ) -> Outcome:
        deadline = time.monotonic() + self.job_timeout_s
        last_state = None
        errors = 0
        while True:
            try:
                job = await client.get_job(job_id)
                errors = 0
            except ipp.IPPError as exc:
                errors += 1
                if errors >= 5:
                    job = {"job-state": None}
                    log.warning("%s: lost track of job %s: %s", printer.id, job_id, exc)
                else:
                    await asyncio.sleep(self.poll_interval_s)
                    continue
            state = job.get("job-state")
            if state != last_state:
                log.debug("%s: job %s is %s", printer.id, job_id, state)
                last_state = state
            if state == "completed":
                return Outcome(PRINTED, "printed", job_id, time.monotonic() - started, info)
            if state in ("canceled", "aborted"):
                message = job.get("job-printer-state-message") or job.get("job-state-message") or state
                return Outcome(FAILED, f"job {state}: {message}", job_id, time.monotonic() - started, info)
            if state is None or time.monotonic() >= deadline:
                # Cancel before anyone retries, so the page can never print twice.
                try:
                    await client.cancel_job(job_id)
                    cancelled = "cancelled"
                except ipp.IPPError as exc:
                    cancelled = f"cancel failed: {exc}"
                why = "lost track of the job" if state is None else f"job did not finish within {self.job_timeout_s / 60:g} min"
                return Outcome(FAILED, f"{why} ({cancelled})", job_id, time.monotonic() - started, info)
            await asyncio.sleep(self.poll_interval_s)
