from datetime import time

import pytest

from clogbot.config import AllowedHours, ConfigError, load_printers, load_settings, parse_printers, save_printers


def test_minimal_printer_gets_defaults():
    [p] = parse_printers([{"id": "eco", "uri": "ipp://192.168.1.5/ipp/print"}])
    assert p.mode == "ipp"
    assert p.every_days == 7
    assert p.page == "standard"
    assert p.media == "auto"
    assert str(p.allowed_hours) == "09:00-20:00"
    assert p.cups_queue == "clogbot-eco"


def test_all_problems_reported_together():
    with pytest.raises(ConfigError) as err:
        parse_printers(
            [
                {"id": "Bad Id", "uri": "http://x"},
                {"id": "a", "uri": "ipp://h/p", "mode": "usb"},
                {"id": "a", "uri": "ipp://h/p", "every_days": 0, "page": "huge", "colour": 1},
            ]
        )
    text = " | ".join(err.value.problems)
    assert "id must be lowercase" in text
    assert "must start with ipp://" in text
    assert "planned but not available" in text
    assert "duplicate id" in text
    assert "every_days must be at least" in text
    assert "page must be one of" in text
    assert "unknown settings colour" in text


def test_cups_remote_needs_printers_path():
    with pytest.raises(ConfigError):
        parse_printers([{"id": "r", "mode": "cups_remote", "uri": "ipp://server:631/ipp/print"}])
    [p] = parse_printers([{"id": "r", "mode": "cups_remote", "uri": "ipp://server:631/printers/Office"}])
    assert p.mode == "cups_remote"


@pytest.mark.parametrize(
    "window,inside,outside",
    [
        ("09:00-20:00", time(9, 0), time(20, 1)),
        ("22:00-06:00", time(23, 30), time(12, 0)),
        ("00:00-24:00", time(23, 59, 30), None),
    ],
)
def test_allowed_hours(window, inside, outside):
    hours = AllowedHours.parse(window)
    assert hours.contains(inside)
    if outside:
        assert not hours.contains(outside)


def test_round_trip(tmp_path):
    path = tmp_path / "printers.yaml"
    printers = parse_printers([{"id": "eco", "name": "EcoTank", "uri": "ipps://10.0.0.2/ipp/print", "every_days": 3.5}])
    save_printers(path, printers)
    assert load_printers(path) == printers
    assert path.read_text().startswith("# Managed by ClogBot")


def test_settings_env_overrides_file(tmp_path):
    (tmp_path / "clogbot.yaml").write_text("log_level: debug\nstagger_minutes: 5\n")
    s = load_settings({"CLOGBOT_CONFIG_DIR": str(tmp_path), "CLOGBOT_STAGGER_MINUTES": "1", "TZ": "America/New_York"})
    assert s.log_level == "debug"
    assert s.stagger_minutes == 1
    assert s.tz.key == "America/New_York"


@pytest.mark.parametrize(
    "url,ok",
    [
        ("https://ntfy.sh/topic", True),
        ("http://homeassistant.local:8123/api/webhook/abc", True),
        ("file:///etc/passwd", False),
        ("https://user:pw@example.com/hook", False),
    ],
)
def test_webhook_url_validation(tmp_path, url, ok):
    env = {"CLOGBOT_CONFIG_DIR": str(tmp_path), "CLOGBOT_WEBHOOK_URL": url}
    if ok:
        assert load_settings(env).webhook_url == url
    else:
        with pytest.raises(ConfigError):
            load_settings(env)


def test_bad_timezone(tmp_path):
    with pytest.raises(ConfigError, match="unknown timezone"):
        load_settings({"CLOGBOT_CONFIG_DIR": str(tmp_path), "TZ": "Mars/Olympus"})


def test_old_strip_page_becomes_standard_ink():
    [p] = parse_printers([{"id": "eco", "uri": "ipp://192.168.1.5/ipp/print", "page": "strip"}])
    assert p.page == "standard" and p.to_dict()["page"] == "standard"
    for level in ("light", "heavy", "full"):
        [p] = parse_printers([{"id": "eco", "uri": "ipp://192.168.1.5/ipp/print", "page": level}])
        assert p.page == level
