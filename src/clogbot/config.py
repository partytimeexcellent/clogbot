"""Loading and validating ClogBot's settings.

Two files live in the config directory:

* ``clogbot.yaml`` holds global settings. Environment variables (``CLOGBOT_*``, ``TZ``)
  override it.
* ``printers.yaml`` holds the list of printers. ClogBot owns this file; the web admin
  edits it.

As a Home Assistant app (detected by the ``SUPERVISOR_TOKEN`` variable the Supervisor
sets), the config folder is ``/data``, global settings come from the app's options in
``/data/options.json``, and Home Assistant handles sign-in.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from . import designs as designs_mod

MODES_AVAILABLE = ("ipp", "cups_remote")
MODES_PLANNED = ("usb", "driver")
PAGES = ("light", "standard", "heavy", "full")  # ink per print, see page.INK_MM2
PAGE_ALIASES = {"strip": "standard"}  # names from before ink levels
MIN_EVERY_DAYS = 0.5
MAX_EVERY_DAYS = 90
AUTH_MODES = ("password", "disabled")
HOMEASSISTANT_AUTH = "homeassistant"  # set by ClogBot itself inside Home Assistant
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_HOURS_RE = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$")


class ConfigError(ValueError):
    """Raised with every problem found, so the user can fix them all at once."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


@dataclass(frozen=True)
class AllowedHours:
    start: time
    end: time

    @classmethod
    def parse(cls, text: str) -> "AllowedHours":
        m = _HOURS_RE.match(text.strip())
        if not m:
            raise ValueError(f"allowed_hours must look like 09:00-20:00, got {text!r}")
        h1, m1, h2, m2 = (int(g) for g in m.groups())
        if h1 > 24 or h2 > 24 or m1 > 59 or m2 > 59:
            raise ValueError(f"allowed_hours has an invalid time: {text!r}")
        # 24:00 is accepted as "end of day".
        start = time(0, 0) if h1 == 24 else time(h1, m1)
        end = time(23, 59, 59) if h2 == 24 else time(h2, m2)
        return cls(start, end)

    def contains(self, t: time) -> bool:
        if self.start <= self.end:
            return self.start <= t <= self.end
        # Window wraps past midnight, e.g. 22:00-06:00.
        return t >= self.start or t <= self.end

    def __str__(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M}"


@dataclass(frozen=True)
class PrinterConfig:
    id: str
    name: str
    mode: str
    uri: str
    every_days: float = 7
    allowed_hours: AllowedHours = field(default_factory=lambda: AllowedHours.parse("09:00-20:00"))
    page: str = "standard"
    designs: tuple[str, ...] = designs_mod.DEFAULT_DESIGNS  # rotated through on strip pages
    media: str = "auto"
    overdue_after_days: float = 3
    skip_if_used: bool = False
    nozzle_check_every: int = 0  # Epson: a nozzle check after every Nth test page; 0 = never
    paused: bool = False

    @property
    def cups_queue(self) -> str:
        """Name of the CUPS queue ClogBot creates for this printer (ipp mode)."""
        return f"clogbot-{self.id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "mode": self.mode,
            "uri": self.uri,
            "every_days": self.every_days,
            "allowed_hours": str(self.allowed_hours),
            "page": self.page,
            "designs": list(self.designs),
            "media": self.media,
            "overdue_after_days": self.overdue_after_days,
            "skip_if_used": self.skip_if_used,
            "nozzle_check_every": self.nozzle_check_every,
            "paused": self.paused,
        }


@dataclass(frozen=True)
class Settings:
    config_dir: Path
    log_level: str = "info"
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("UTC"))
    http_host: str = "0.0.0.0"
    http_port: int = 8080
    api_token: str | None = None
    webhook_url: str | None = None
    manage_cups: bool = True
    cups_socket: str = "/run/cups/cups.sock"
    check_interval_minutes: float = 60
    stagger_minutes: float = 3
    job_timeout_minutes: float = 10
    auth: str = "password"
    admin_password: str | None = None
    homeassistant: bool = False  # running as a Home Assistant app
    mqtt: bool = True  # inside Home Assistant: use the broker the Supervisor offers
    mqtt_host: str | None = None
    mqtt_port: int = 1883
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    mqtt_topic: str = "clogbot"
    discovery_prefix: str = "homeassistant"

    @property
    def printers_file(self) -> Path:
        return self.config_dir / "printers.yaml"

    @property
    def state_file(self) -> Path:
        return self.config_dir / "state.json"

    @property
    def token_file(self) -> Path:
        return self.config_dir / "api_token"

    @property
    def secret_file(self) -> Path:
        return self.config_dir / "session_secret"


MAX_NOZZLE_CHECK_EVERY = 52


def _as_count(value: Any, name: str, problems: list[str], maximum: int) -> int:
    """A whole number from 0 to maximum (true/false count as numbers in YAML; refuse them)."""
    if isinstance(value, bool) or not (isinstance(value, int) or (isinstance(value, str) and value.strip().isdigit())):
        problems.append(f"{name} must be a whole number from 0 to {maximum}, got {value!r}")
        return 0
    number = int(value)
    if not 0 <= number <= maximum:
        problems.append(f"{name} must be a whole number from 0 to {maximum}, got {number}")
        return 0
    return number


def _as_bool(value: Any, name: str, problems: list[str]) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("0", "false", "no", "off"):
        return False
    problems.append(f"{name} must be true or false, got {value!r}")
    return False


def _as_number(value: Any, name: str, problems: list[str], minimum: float, maximum: float | None = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        problems.append(f"{name} must be a number, got {value!r}")
        return minimum
    if number != number:  # NaN
        problems.append(f"{name} must be a number, got {value!r}")
        return minimum
    if number < minimum:
        problems.append(f"{name} must be at least {minimum:g}, got {number:g}")
    elif maximum is not None and number > maximum:
        problems.append(f"{name} must be at most {maximum:g}, got {number:g}")
    return number


def validate_webhook_url(url: str) -> str | None:
    """Return a problem description, or None if the URL is acceptable."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return "webhook_url must start with http:// or https://"
    if not parts.hostname:
        return "webhook_url has no host"
    if parts.username or parts.password:
        return "webhook_url must not contain a username or password; use a token in the path instead"
    return None


def validate_printer_uri(mode: str, uri: str) -> str | None:
    parts = urlsplit(uri)
    if mode in ("ipp", "cups_remote"):
        if parts.scheme not in ("ipp", "ipps"):
            return f"uri for mode {mode} must start with ipp:// or ipps://, got {uri!r}"
        if not parts.hostname:
            return f"uri has no host: {uri!r}"
        if mode == "cups_remote" and not parts.path.startswith("/printers/"):
            return f"uri for cups_remote must look like ipp://host:631/printers/<queue>, got {uri!r}"
    return None


def parse_printers(data: Any) -> list[PrinterConfig]:
    if data is None:
        return []
    if not isinstance(data, list):
        raise ConfigError(["printers.yaml must contain a list of printers"])
    problems: list[str] = []
    printers: list[PrinterConfig] = []
    seen: set[str] = set()
    for index, raw in enumerate(data, start=1):
        where = f"printer {index}"
        if not isinstance(raw, dict):
            problems.append(f"{where}: must be a mapping of settings")
            continue
        pid = str(raw.get("id", "")).strip()
        if not _ID_RE.match(pid):
            problems.append(f"{where}: id must be lowercase letters, digits, - or _ (max 40), got {pid!r}")
        elif pid in seen:
            problems.append(f"{where}: duplicate id {pid!r}")
        seen.add(pid)
        where = f"printer {pid or index}"

        unknown = set(raw) - {f for f in PrinterConfig.__dataclass_fields__}
        if unknown:
            problems.append(f"{where}: unknown settings {', '.join(sorted(unknown))}")

        mode = str(raw.get("mode", "ipp"))
        if mode in MODES_PLANNED:
            problems.append(f"{where}: mode {mode!r} is planned but not available in this version")
        elif mode not in MODES_AVAILABLE:
            problems.append(f"{where}: mode must be one of {', '.join(MODES_AVAILABLE)}, got {mode!r}")

        uri = str(raw.get("uri", "")).strip()
        if not uri:
            problems.append(f"{where}: uri is required")
        elif problem := validate_printer_uri(mode, uri):
            problems.append(f"{where}: {problem}")

        page = str(raw.get("page", "standard"))
        page = PAGE_ALIASES.get(page, page)
        if page not in PAGES:
            problems.append(f"{where}: page must be one of {', '.join(PAGES)}, got {page!r}")

        chosen = _as_designs(raw.get("designs", list(designs_mod.DEFAULT_DESIGNS)), f"{where}: designs", problems)

        try:
            hours = AllowedHours.parse(str(raw.get("allowed_hours", "09:00-20:00")))
        except ValueError as exc:
            problems.append(f"{where}: {exc}")
            hours = AllowedHours.parse("09:00-20:00")

        printers.append(
            PrinterConfig(
                id=pid,
                name=(str(raw.get("name") or "").strip() or pid)[:80],
                mode=mode,
                uri=uri,
                every_days=_as_number(raw.get("every_days", 7), f"{where}: every_days", problems, MIN_EVERY_DAYS, MAX_EVERY_DAYS),
                allowed_hours=hours,
                page=page,
                designs=chosen,
                media=str(raw.get("media", "auto")),
                overdue_after_days=_as_number(
                    raw.get("overdue_after_days", 3), f"{where}: overdue_after_days", problems, 0, 90
                ),
                skip_if_used=_as_bool(raw.get("skip_if_used", False), f"{where}: skip_if_used", problems),
                nozzle_check_every=_as_count(
                    raw.get("nozzle_check_every", 0), f"{where}: nozzle_check_every", problems, MAX_NOZZLE_CHECK_EVERY
                ),
                paused=_as_bool(raw.get("paused", False), f"{where}: paused", problems),
            )
        )
    if problems:
        raise ConfigError(problems)
    return printers


def _as_designs(value: Any, where: str, problems: list[str]) -> tuple[str, ...]:
    """A non-empty list of known design ids, returned in catalogue order without repeats."""
    if isinstance(value, str):
        value = [v.strip() for v in value.split(",")]
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
        problems.append(f"{where} must be a list of design names")
        return designs_mod.DEFAULT_DESIGNS
    unknown = [v for v in value if v not in designs_mod.DESIGN_IDS]
    if unknown:
        problems.append(f"{where}: unknown design {unknown[0]!r}; choose from {', '.join(designs_mod.DESIGN_IDS)}")
    chosen = tuple(d for d in designs_mod.DESIGN_IDS if d in value)
    if not chosen and not unknown:
        problems.append(f"{where}: choose at least one design")
    return chosen or designs_mod.DEFAULT_DESIGNS


def load_printers(path: Path) -> list[PrinterConfig]:
    if not path.exists():
        return []
    with path.open() as fh:
        try:
            data = yaml.safe_load(fh)
        except yaml.YAMLError as exc:
            raise ConfigError([f"{path.name} is not valid YAML: {exc}"]) from exc
    return parse_printers(data)


def save_printers(path: Path, printers: list[PrinterConfig]) -> None:
    """Write printers.yaml atomically."""
    tmp = path.with_suffix(".yaml.tmp")
    header = "# Managed by ClogBot. Edit through the web admin, or by hand while ClogBot is stopped.\n"
    tmp.write_text(header + yaml.safe_dump([p.to_dict() for p in printers], sort_keys=False))
    os.replace(tmp, path)


_ENV_MAP = {
    "log_level": "CLOGBOT_LOG_LEVEL",
    "http_host": "CLOGBOT_HTTP_HOST",
    "http_port": "CLOGBOT_HTTP_PORT",
    "api_token": "CLOGBOT_API_TOKEN",
    "webhook_url": "CLOGBOT_WEBHOOK_URL",
    "manage_cups": "CLOGBOT_MANAGE_CUPS",
    "cups_socket": "CLOGBOT_CUPS_SOCKET",
    "check_interval_minutes": "CLOGBOT_CHECK_INTERVAL_MINUTES",
    "stagger_minutes": "CLOGBOT_STAGGER_MINUTES",
    "job_timeout_minutes": "CLOGBOT_JOB_TIMEOUT_MINUTES",
    "auth": "CLOGBOT_AUTH",
    "admin_password": "CLOGBOT_ADMIN_PASSWORD",
    "mqtt": "CLOGBOT_MQTT",
    "mqtt_host": "CLOGBOT_MQTT_HOST",
    "mqtt_port": "CLOGBOT_MQTT_PORT",
    "mqtt_username": "CLOGBOT_MQTT_USERNAME",
    "mqtt_password": "CLOGBOT_MQTT_PASSWORD",
    "mqtt_topic": "CLOGBOT_MQTT_TOPIC",
    "discovery_prefix": "CLOGBOT_DISCOVERY_PREFIX",
}
# The options a Home Assistant user can set on the app's Configuration tab.
HA_OPTIONS = ("log_level", "webhook_url", "mqtt", "mqtt_host", "mqtt_port", "mqtt_username", "mqtt_password")
_TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*$")


def load_settings(env: dict[str, str] | None = None) -> Settings:
    env = dict(os.environ if env is None else env)
    homeassistant = bool(env.get("SUPERVISOR_TOKEN"))
    config_dir = Path(env.get("CLOGBOT_CONFIG_DIR") or ("/data" if homeassistant else "/config"))
    raw: dict[str, Any] = {}
    global_file = config_dir / "clogbot.yaml"
    options_file = config_dir / "options.json"
    if homeassistant:
        raw = _load_ha_options(options_file)
    elif global_file.exists():
        try:
            raw = yaml.safe_load(global_file.read_text()) or {}
        except yaml.YAMLError as exc:
            raise ConfigError([f"clogbot.yaml is not valid YAML: {exc}"]) from exc
        if not isinstance(raw, dict):
            raise ConfigError(["clogbot.yaml must be a mapping of settings"])

    problems: list[str] = []
    unknown = set(raw) - set(_ENV_MAP) - {"tz"}
    if unknown and not homeassistant:
        problems.append(f"clogbot.yaml: unknown settings {', '.join(sorted(unknown))}")
    for key, var in _ENV_MAP.items():
        if var in env and env[var] != "":
            raw[key] = env[var]
    if homeassistant:
        raw["auth"] = HOMEASSISTANT_AUTH  # Home Assistant signs people in; see api.py

    tz_name = env.get("TZ") or raw.get("tz") or "UTC"
    try:
        tz = ZoneInfo(str(tz_name))
    except (ZoneInfoNotFoundError, ValueError):
        problems.append(f"unknown timezone {tz_name!r}")
        tz = ZoneInfo("UTC")

    log_level = str(raw.get("log_level", "info")).lower()
    if log_level not in ("debug", "info", "warning", "error"):
        problems.append(f"log_level must be debug, info, warning or error, got {log_level!r}")

    webhook = raw.get("webhook_url") or None
    if webhook and (problem := validate_webhook_url(str(webhook))):
        problems.append(problem)

    port = int(_as_number(raw.get("http_port", 8080), "http_port", problems, 1))

    auth = str(raw.get("auth", "password")).strip().lower()
    if auth not in AUTH_MODES and not (homeassistant and auth == HOMEASSISTANT_AUTH):
        problems.append(f"auth must be password or disabled, got {auth!r}")

    mqtt_port = int(_as_number(raw.get("mqtt_port") or 1883, "mqtt_port", problems, 1, 65535))
    topics = {}
    for key, default in (("mqtt_topic", "clogbot"), ("discovery_prefix", "homeassistant")):
        topics[key] = str(raw.get(key) or default).strip("/")
        if not _TOPIC_RE.match(topics[key]):
            problems.append(f"{key} must be letters, digits, - or _ separated by /, got {topics[key]!r}")

    settings = Settings(
        config_dir=config_dir,
        log_level=log_level,
        tz=tz,
        http_host=str(raw.get("http_host", "0.0.0.0")),
        http_port=port,
        api_token=str(raw["api_token"]) if raw.get("api_token") else None,
        webhook_url=str(webhook) if webhook else None,
        manage_cups=_as_bool(raw.get("manage_cups", True), "manage_cups", problems),
        cups_socket=str(raw.get("cups_socket", "/run/cups/cups.sock")),
        check_interval_minutes=_as_number(raw.get("check_interval_minutes", 60), "check_interval_minutes", problems, 1),
        stagger_minutes=_as_number(raw.get("stagger_minutes", 3), "stagger_minutes", problems, 0),
        job_timeout_minutes=_as_number(raw.get("job_timeout_minutes", 10), "job_timeout_minutes", problems, 1),
        auth=auth,
        admin_password=str(raw["admin_password"]) if raw.get("admin_password") else None,
        homeassistant=homeassistant,
        mqtt=_as_bool(raw.get("mqtt", True), "mqtt", problems),
        mqtt_host=str(raw["mqtt_host"]).strip() if raw.get("mqtt_host") else None,
        mqtt_port=mqtt_port,
        mqtt_username=str(raw["mqtt_username"]) if raw.get("mqtt_username") else None,
        mqtt_password=str(raw["mqtt_password"]) if raw.get("mqtt_password") else None,
        **topics,
    )
    if problems:
        raise ConfigError(problems)
    return settings


def _load_ha_options(path: Path) -> dict[str, Any]:
    """The app's options from Home Assistant. Unknown keys are ignored (older or newer app versions)."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except ValueError as exc:
        raise ConfigError([f"{path.name} is not valid JSON: {exc}"]) from exc
    if not isinstance(data, dict):
        raise ConfigError([f"{path.name} must be a JSON object"])
    return {k: v for k, v in data.items() if k in HA_OPTIONS and v not in (None, "")}
