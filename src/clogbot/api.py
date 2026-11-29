"""REST API and the web admin.

Every ``/api`` route except health, session, login and logout needs either
``Authorization: Bearer <token>`` (scripts) or the web admin's session cookie. Requests
that change something using the cookie must also send ``X-ClogBot: 1``. Browsers won't
add that header to a cross-site request without CORS approval, so another web page
can't make your browser act on ClogBot.

Inside Home Assistant there is no ClogBot login. Home Assistant signs people in and
forwards them through its ingress proxy, so anything without the API token must come
from that proxy's address.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from . import __version__, designs, epson, ipp, logo, scan, snmp
from .auth import COOKIE, Auth
from .config import (
    MAX_EVERY_DAYS,
    MIN_EVERY_DAYS,
    PAGE_ALIASES,
    PAGES,
    ConfigError,
    PrinterConfig,
    Settings,
    parse_printers,
    save_printers,
    validate_printer_uri,
)
from .logbuffer import LogBuffer
from .page import INK_MM2, media_from_keyword, render_pdf, render_svg
from .runner import PREFLIGHT_ATTRS, PrinterProblem, check_ready, choose_media, job_attributes, printer_summary
from .scheduler import Busy, CoolingDown, Scheduler, due_at, in_window, low_inks

log = logging.getLogger(__name__)

SCHEDULER = web.AppKey("scheduler", Scheduler)
TOKEN = web.AppKey("token", str)
AUTH = web.AppKey("auth", Auth)
CUPS = web.AppKey("cups", object)
LOGS = web.AppKey("logs", object)
BACKGROUND = web.AppKey("background", set)
EDIT_LOCK = web.AppKey("edit_lock", asyncio.Lock)
INGRESS = web.AppKey("ingress", tuple)
MQTT = web.AppKey("mqtt", object)
HOST_NETWORKS = web.AppKey("host_networks", object)
SCAN_LOCK = web.AppKey("scan_lock", asyncio.Lock)

INGRESS_PROXY = ("172.30.32.2",)  # the Supervisor's ingress proxy

WEB_DIR = Path(__file__).parent / "web"
PUBLIC_API = {"/api/health", "/api/session", "/api/login", "/api/logout"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
)


def load_or_create_token(settings: Settings) -> str:
    """Use CLOGBOT_API_TOKEN if set; otherwise a token saved in the config folder."""
    if settings.api_token:
        return settings.api_token
    path: Path = settings.token_file
    if path.exists():
        token = path.read_text().strip()
        if token:
            return token
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(token + "\n")
    log.warning("Created an API token in %s. Use it as: Authorization: Bearer <token>", path)
    return token


def _error(status: int, message: str, **extra: Any) -> web.Response:
    return web.json_response({"error": message, **extra}, status=status)


def _bearer_ok(request: web.Request) -> bool:
    scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
    expected = request.app[TOKEN]
    return scheme.lower() == "bearer" and hmac.compare_digest(supplied.strip().encode(), expected.encode())


def _session_ok(request: web.Request) -> bool:
    auth = request.app[AUTH]
    return auth.disabled or auth.valid_session(request.cookies.get(COOKIE))


@web.middleware
async def security_middleware(request: web.Request, handler):
    path = request.path
    if request.app[AUTH].homeassistant and path != "/api/health" and not _bearer_ok(request):
        if request.remote not in request.app[INGRESS]:
            return _error(403, "open ClogBot from the Home Assistant sidebar")
    if path.startswith("/api/") and path not in PUBLIC_API:
        if not _bearer_ok(request):
            if not _session_ok(request):
                return _error(401, "sign in, or send Authorization: Bearer <API token>")
            if request.method not in SAFE_METHODS and request.headers.get("X-ClogBot") != "1":
                return _error(403, "missing X-ClogBot header")
    elif path in ("/api/login", "/api/logout") and request.headers.get("X-ClogBot") != "1":
        return _error(403, "missing X-ClogBot header")
    response = await handler(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if not path.startswith("/api/"):
        response.headers.setdefault("Content-Security-Policy", CSP)
        if path.startswith("/assets/"):
            # Check back each time (a cheap 304 when unchanged), so an upgrade never runs old JS.
            response.headers.setdefault("Cache-Control", "no-cache")
    else:
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# ------------------------------------------------------------------ helpers


def _printer_view(request: web.Request, printer: PrinterConfig) -> dict[str, Any]:
    sched = request.app[SCHEDULER]
    state = sched.store.get(printer.id)
    now = sched.clock()
    due = due_at(printer, state)
    blocked = sched.cleaning_blocked_until(printer.id)
    return {
        **printer.to_dict(),
        "printing": sched.is_running(printer.id),
        "activity": sched.activity(printer.id),
        "last_success": state.last_success,
        "last_attempt": state.last_attempt,
        "last_result": state.last_result,
        "last_reason": state.last_reason,
        "consecutive_failures": state.consecutive_failures,
        "next_due": due.isoformat(timespec="seconds") if due else "now",
        "in_allowed_hours": in_window(printer, now),
        "printer": state.printer_info,
        "printer_checked": state.printer_info_time,
        "maintenance": bool(state.printer_info.get("maintenance")) and printer.mode == "ipp",
        "cleaning_blocked_until": blocked.isoformat(timespec="seconds") if blocked else None,
        "next_design": sched.next_design(printer.id),
        "page_count": state.page_count,
        "pages_since_check": state.pages_since_check,
        "last_used": state.last_used,
        "low_inks": [i["name"] for i in low_inks(state.printer_info)],
    }


def _get_printer(request: web.Request) -> PrinterConfig:
    sched = request.app[SCHEDULER]
    pid = request.match_info["printer_id"]
    printer = sched.printers.get(pid)
    if printer is None:
        raise web.HTTPNotFound(text=f'{{"error": "no printer with id {pid}"}}', content_type="application/json")
    return printer


async def _json_body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text='{"error": "body must be JSON"}', content_type="application/json") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text='{"error": "body must be a JSON object"}', content_type="application/json")
    return body


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    return slug or "printer"


def _background(request: web.Request, coro) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    request.app[BACKGROUND].add(task)
    task.add_done_callback(request.app[BACKGROUND].discard)


# ------------------------------------------------------------------ session


async def session(request: web.Request) -> web.Response:
    auth = request.app[AUTH]
    return web.json_response(
        {
            "version": __version__,
            "auth": auth.mode if auth.disabled else ("password" if auth.configured else "unconfigured"),
            "signed_in": _session_ok(request) or _bearer_ok(request),
        }
    )


async def login(request: web.Request) -> web.Response:
    auth = request.app[AUTH]
    client = request.remote or "unknown"
    if not auth.configured:
        return _error(409, "no admin password is set; set CLOGBOT_ADMIN_PASSWORD and restart ClogBot")
    if auth.locked_out(client):
        return _error(429, "too many wrong passwords; wait 5 minutes")
    body = await _json_body(request)
    if not auth.check_password(str(body.get("password", ""))):
        auth.note_failure(client)
        log.warning("Failed web admin sign-in from %s", client)
        await asyncio.sleep(0.5)
        return _error(401, "wrong password")
    auth.clear_failures(client)
    value, max_age = auth.new_session()
    response = web.json_response({"signed_in": True})
    secure = request.secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
    response.set_cookie(COOKIE, value, max_age=max_age, httponly=True, samesite="Strict", secure=secure, path="/")
    return response


async def logout(request: web.Request) -> web.Response:
    response = web.json_response({"signed_in": False})
    response.del_cookie(COOKIE, path="/")
    return response


# ------------------------------------------------------------------ status


async def health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "version": __version__})


async def status(request: web.Request) -> web.Response:
    sched = request.app[SCHEDULER]
    return web.json_response(
        {
            "version": __version__,
            "time": sched.clock().isoformat(timespec="seconds"),
            "printers": [_printer_view(request, p) for p in sched.printers.values()],
        }
    )


async def printer_detail(request: web.Request) -> web.Response:
    return web.json_response(_printer_view(request, _get_printer(request)))


async def history(request: web.Request) -> web.Response:
    printer = _get_printer(request)
    state = request.app[SCHEDULER].store.get(printer.id)
    return web.json_response([vars(h) for h in reversed(state.history)])


# ------------------------------------------------------------------ actions


async def print_now(request: web.Request) -> web.Response:
    sched = request.app[SCHEDULER]
    printer = _get_printer(request)
    wait = request.query.get("wait", "").lower() in ("1", "true", "yes")
    try:
        if wait:
            outcome = await sched.print_now(printer.id)
            return web.json_response(
                {"result": outcome.result, "reason": outcome.reason, "job_id": outcome.job_id},
                status=200 if outcome.result == "printed" else 502,
            )
        if sched.is_running(printer.id):
            raise Busy(f"{printer.name} is busy")
        _background(request, sched.print_now(printer.id))
        return web.json_response({"result": "started"}, status=202)
    except Busy as exc:
        return _error(409, str(exc))


async def maintain(request: web.Request) -> web.Response:
    """POST /api/printers/{id}/nozzle-check or /clean-heads. Runs in the background."""
    sched = request.app[SCHEDULER]
    printer = _get_printer(request)
    action = {"nozzle-check": epson.NOZZLE_CHECK, "clean-heads": epson.HEAD_CLEANING}[request.match_info["action"]]
    if sched.is_running(printer.id):
        return _error(409, f"{printer.name} is busy ({sched.activity(printer.id).replace('_', ' ')})")
    if action == epson.HEAD_CLEANING and (until := sched.cleaning_blocked_until(printer.id)):
        return _error(
            429,
            "two head cleanings in the last 6 hours. Let the printer rest so ink can soak through, then run a nozzle check.",
            until=until.isoformat(timespec="seconds"),
        )

    async def run() -> None:
        try:
            await sched.maintain(printer.id, action)
        except (Busy, CoolingDown) as exc:
            log.info("%s: %s", printer.id, exc)

    _background(request, run())
    return web.json_response({"result": "started", "action": action}, status=202)


async def refresh(request: web.Request) -> web.Response:
    sched = request.app[SCHEDULER]
    printer = _get_printer(request)
    try:
        state = await sched.refresh_status(printer.id)
    except ipp.IPPError as exc:
        return _error(502, f"printer unreachable: {exc}")
    return web.json_response(state.printer_info)


async def identify(request: web.Request) -> web.Response:
    printer = _get_printer(request)
    try:
        await ipp.IPPClient(printer.uri).identify()
    except ipp.IPPError as exc:
        return _error(502, str(exc))
    return web.json_response({"ok": True})


async def page(request: web.Request) -> web.Response:
    """Preview the test page. Uses the printer's loaded paper when reachable, else Letter/A4."""
    sched = request.app[SCHEDULER]
    printer = _get_printer(request)
    fmt = request.match_info["fmt"]
    try:
        attrs = await sched.runner.status(printer)
        media = choose_media(printer.media, attrs)
    except (ipp.IPPError, PrinterProblem):
        fallback = printer.media if printer.media != "auto" else "na_letter_8.5x11in"
        media = media_from_keyword(fallback)
    style = request.query.get("page", printer.page)
    style = PAGE_ALIASES.get(style, style)
    if style not in PAGES:
        style = printer.page
    design = request.query.get("design", "")
    if design not in designs.DESIGN_IDS:
        design = sched.next_design(printer.id)
    now = datetime.now(sched.settings.tz)
    if fmt == "pdf":
        return web.Response(body=render_pdf(media, style, printer.name, now, design), content_type="application/pdf")
    return web.Response(text=render_svg(media, style, printer.name, now, design), content_type="image/svg+xml")


def _design_levels(design_id: str) -> list[str]:
    """The ink levels a design can print at (on A4 or Letter); others print plain bars."""
    if design_id == designs.BARS:
        return [level for level in PAGES if level != "full"]
    return [
        level for level in PAGES
        if level != "full" and designs.layout(design_id, INK_MM2[level], logo.ink_mm2()) is not None
    ]


async def design_list(_request: web.Request) -> web.Response:
    return web.json_response(
        {
            "designs": [
                {"id": d.id, "label": d.label, "note": d.note, "levels": _design_levels(d.id)}
                for d in designs.CATALOGUE
            ],
            "default": list(designs.DEFAULT_DESIGNS),
            "levels": [{"id": level, "ink_mm2": INK_MM2[level]} for level in PAGES],
        }
    )


async def design_thumbnail(request: web.Request) -> web.Response:
    design_id = request.match_info["design_id"]
    if design_id not in designs.DESIGN_IDS:
        return _error(404, f"no design called {design_id}")
    return web.Response(
        text=designs.thumbnail_svg(design_id),
        content_type="image/svg+xml",
        headers={"Cache-Control": "private, max-age=86400"},
    )


# ------------------------------------------------------------------ editing printers


async def _save(request: web.Request, dicts: list[dict[str, Any]]) -> list[PrinterConfig] | web.Response:
    try:
        printers = parse_printers(dicts)
    except ConfigError as exc:
        return _error(400, "; ".join(exc.problems), problems=exc.problems)
    sched = request.app[SCHEDULER]
    save_printers(sched.settings.printers_file, printers)
    sched.set_printers(printers)
    return printers


async def create_printer(request: web.Request) -> web.Response:
    body = await _json_body(request)
    async with request.app[EDIT_LOCK]:
        sched = request.app[SCHEDULER]
        current = [p.to_dict() for p in sched.printers.values()]
        if not str(body.get("id") or "").strip():
            base = _slug(str(body.get("name") or ""))
            pid, n = base, 2
            while pid in sched.printers:
                pid, n = f"{base[:37]}-{n}", n + 1
            body["id"] = pid
        result = await _save(request, current + [body])
        if isinstance(result, web.Response):
            return result
        printer = sched.printers[str(body["id"]).strip()]
        await sched.store.save()  # keep when it was added
        log.info("Added printer %s (%s)", printer.id, printer.uri)
        return web.json_response(_printer_view(request, printer), status=201)


async def update_printer(request: web.Request) -> web.Response:
    old = _get_printer(request)
    body = await _json_body(request)
    if "id" in body and body["id"] != old.id:
        return _error(400, "a printer's id can't be changed; add a new printer instead")
    async with request.app[EDIT_LOCK]:
        sched = request.app[SCHEDULER]
        dicts = [({**p.to_dict(), **body, "id": p.id} if p.id == old.id else p.to_dict()) for p in sched.printers.values()]
        result = await _save(request, dicts)
        if isinstance(result, web.Response):
            return result
        new = sched.printers[old.id]
        cups = request.app[CUPS]
        if cups is not None and (new.uri != old.uri or new.mode != old.mode or new.name != old.name):
            await cups.forget_queue(old.cups_queue)
        log.info("Updated printer %s", old.id)
        return web.json_response(_printer_view(request, new))


async def delete_printer(request: web.Request) -> web.Response:
    printer = _get_printer(request)
    async with request.app[EDIT_LOCK]:
        sched = request.app[SCHEDULER]
        if sched.is_running(printer.id):
            return _error(409, f"{printer.name} is busy; try again when it has finished")
        result = await _save(request, [p.to_dict() for p in sched.printers.values() if p.id != printer.id])
        if isinstance(result, web.Response):
            return result
        sched.store.printers.pop(printer.id, None)
        await sched.store.save()
        cups = request.app[CUPS]
        if cups is not None:
            await cups.remove_queue(printer.cups_queue)
        log.info("Removed printer %s", printer.id)
        return web.json_response({"deleted": printer.id})


async def check_printer(request: web.Request) -> web.Response:
    """Test an address before saving: reachable, ready, paper, and a Validate-Job. Prints nothing."""
    body = await _json_body(request)
    mode = str(body.get("mode") or "ipp")
    uri = str(body.get("uri") or "").strip()
    if problem := validate_printer_uri(mode, uri):
        return _error(400, problem)
    requested = PREFLIGHT_ATTRS + ["printer-info", "printer-name"]
    try:
        if mode == "ipp":
            uri, attrs = await ipp.find_printer(uri, requested)
        else:
            attrs = await ipp.IPPClient(uri, timeout=15).get_printer_attributes(requested)
    except ipp.IPPError as exc:
        return web.json_response({"ok": False, "problems": [f"printer unreachable: {exc}"]})
    client = ipp.IPPClient(uri, timeout=15)
    problems: list[str] = []
    try:
        check_ready(attrs)
    except PrinterProblem as exc:
        problems.append(exc.reason)
    media_keyword = None
    try:
        media = choose_media(str(body.get("media") or "auto"), attrs)
        media_keyword = media.keyword
        formats = [str(f) for f in ipp.as_list(attrs.get("document-format-supported"))]
        if mode == "cups_remote":
            fmt = "application/pdf"
        else:
            fmt = next(
                (f for f in ("image/pwg-raster", "image/urf", "application/pdf", "image/jpeg") if f in formats),
                None,
            )
            if fmt is None:
                problems.append(
                    "the printer doesn't accept any driverless format (PWG raster, URF, PDF or JPEG); "
                    "it will need a driver (planned)"
                )
        if fmt:
            try:
                await client.validate_job(fmt, job_attributes(media))
            except ipp.IPPError as exc:
                problems.append(f"the printer would reject the test page: {exc}")
    except PrinterProblem as exc:
        problems.append(exc.reason)
    summary = printer_summary(attrs)
    page_count = None
    if mode == "ipp" and (host := urlsplit(uri).hostname):
        try:
            page_count = await snmp.page_count(host)
        except snmp.SNMPError as exc:
            log.debug("check: no page counter from %s: %s", host, exc)
    return web.json_response(
        {
            "ok": not problems,
            "problems": problems,
            "uri": uri,  # may differ from the one sent: the printer answered at another path
            "printer": summary,
            "media": media_keyword,
            "name": attrs.get("printer-info") or attrs.get("printer-make-and-model") or attrs.get("printer-name"),
            "maintenance": summary["maintenance"] and mode == "ipp",
            "page_count": page_count,  # None: "skip if used" can't work with this printer
        }
    )


async def scan_networks(request: web.Request) -> web.Response:
    """Networks worth scanning, most likely first."""
    lookup = request.app[HOST_NETWORKS]
    host = await lookup() if lookup else []
    uris = [p.uri for p in request.app[SCHEDULER].printers.values()]
    return web.json_response({"networks": scan.guess_networks(uris, host)})


async def scan_network(request: web.Request) -> web.Response:
    """Look for printers in a local network. Prints nothing."""
    body = await _json_body(request)
    try:
        network = scan.parse_network(str(body.get("network") or ""))
    except scan.ScanError as exc:
        return _error(400, str(exc))
    lock = request.app[SCAN_LOCK]
    if lock.locked():
        return _error(409, "a scan is already running")
    async with lock:
        result = await scan.scan(network)
    known = {p.uri: p.id for p in request.app[SCHEDULER].printers.values()}
    for found in result["printers"]:
        found["added"] = known.get(found["uri"])
    return web.json_response(result)


# ------------------------------------------------------------------ logs and settings


async def logs(request: web.Request) -> web.Response:
    buffer: LogBuffer | None = request.app[LOGS]
    if buffer is None:
        return web.json_response([])
    return web.json_response(buffer.lines(request.query.get("level", "info")))


def _mask_url(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname}{':' + str(parts.port) if parts.port else ''}/…"


async def settings_view(request: web.Request) -> web.Response:
    s = request.app[SCHEDULER].settings
    auth = request.app[AUTH]
    return web.json_response(
        {
            "version": __version__,
            "timezone": s.tz.key,
            "config_dir": str(s.config_dir),
            "webhook": _mask_url(s.webhook_url),
            "check_interval_minutes": s.check_interval_minutes,
            "stagger_minutes": s.stagger_minutes,
            "job_timeout_minutes": s.job_timeout_minutes,
            "auth": auth.mode,
            "homeassistant": s.homeassistant,
            "mqtt": request.app[MQTT].status() if request.app[MQTT] else "off",
            "every_days_range": [MIN_EVERY_DAYS, MAX_EVERY_DAYS],
        }
    )


# ------------------------------------------------------------------ web admin files


async def index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


def create_app(
    scheduler: Scheduler,
    token: str,
    *,
    auth: Auth | None = None,
    cups: Any = None,
    log_buffer: LogBuffer | None = None,
    mqtt: Any = None,
    ingress: tuple[str, ...] = INGRESS_PROXY,
    host_networks: Any = None,
) -> web.Application:
    app = web.Application(middlewares=[security_middleware], client_max_size=64 * 1024)
    app[SCHEDULER] = scheduler
    app[TOKEN] = token
    app[AUTH] = auth or Auth("password", None, secrets.token_bytes(32))
    app[CUPS] = cups
    app[LOGS] = log_buffer
    app[BACKGROUND] = set()
    app[EDIT_LOCK] = asyncio.Lock()
    app[INGRESS] = ingress
    app[MQTT] = mqtt
    app[HOST_NETWORKS] = host_networks
    app[SCAN_LOCK] = asyncio.Lock()
    p = "/api/printers/{printer_id}"
    app.add_routes(
        [
            web.get("/api/health", health),
            web.get("/api/session", session),
            web.post("/api/login", login),
            web.post("/api/logout", logout),
            web.get("/api/status", status),
            web.get("/api/designs", design_list),
            web.get("/api/designs/{design_id}.svg", design_thumbnail),
            web.post("/api/printers", create_printer),
            web.post("/api/check", check_printer),
            web.get("/api/scan", scan_networks),
            web.post("/api/scan", scan_network),
            web.get(p, printer_detail),
            web.put(p, update_printer),
            web.delete(p, delete_printer),
            web.get(p + "/history", history),
            web.post(p + "/print", print_now),
            web.post(p + "/refresh", refresh),
            web.post(p + "/identify", identify),
            web.post(p + "/{action:nozzle-check|clean-heads}", maintain),
            web.get(p + r"/page.{fmt:pdf|svg}", page),
            web.get("/api/logs", logs),
            web.get("/api/settings", settings_view),
            web.get("/", index),
        ]
    )
    if WEB_DIR.is_dir():
        app.router.add_static("/assets", WEB_DIR / "assets", append_version=False)
    return app
