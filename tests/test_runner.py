from datetime import datetime

import pytest

from clogbot import ipp
from clogbot.config import parse_printers
from clogbot.runner import DEFERRED, FAILED, PRINTED, PrinterProblem, Runner, check_ready, choose_media

from .conftest import ET2800_ATTRS


def attrs(**changes):
    return {**ET2800_ATTRS, **changes}


def test_et2800_is_ready_and_uses_letter_with_3mm_margins():
    check_ready(ET2800_ATTRS)
    media = choose_media("auto", ET2800_ATTRS)
    assert media.keyword == "na_letter_8.5x11in"
    assert media.margins_mm == (3, 3, 3, 3)


@pytest.mark.parametrize(
    "reasons,message",
    [
        (["media-empty-error"], "out of paper"),
        (["marker-supply-empty-error", "media-jam-error"], "out of ink, paper jam"),
        (["cover-open"], "a door or cover is open"),
    ],
)
def test_blocking_reasons(reasons, message):
    with pytest.raises(PrinterProblem, match=message) as err:
        check_ready(attrs(**{"printer-state-reasons": reasons}))
    assert not err.value.deferred


def test_warnings_do_not_block():
    check_ready(attrs(**{"printer-state-reasons": ["marker-supply-low-warning", "media-low-report"]}))


def test_busy_printer_is_deferred():
    with pytest.raises(PrinterProblem) as err:
        check_ready(attrs(**{"printer-state": 4}))
    assert err.value.deferred


def test_media_override_and_missing_media():
    assert choose_media("iso_a4_210x297mm", ET2800_ATTRS).keyword == "iso_a4_210x297mm"
    with pytest.raises(PrinterProblem, match="did not report which paper"):
        choose_media("auto", attrs(**{"media-ready": None, "media-default": None}))


class FakeClient:
    """Stands in for IPPClient; records calls and plays back job states."""

    def __init__(self, printer_attrs, job_states, fail_print=False):
        self.printer_attrs = printer_attrs
        self.job_states = list(job_states)
        self.fail_print = fail_print
        self.calls = []

    def __call__(self, uri):
        self.calls.append(("client", uri))
        return self

    async def get_printer_attributes(self, requested=None):
        if isinstance(self.printer_attrs, Exception):
            raise self.printer_attrs
        return self.printer_attrs

    async def print_job(self, document, fmt, name, job_attrs):
        self.calls.append(("print", fmt, {a.name: a.value for a in job_attrs}))
        if self.fail_print:
            raise ipp.IPPError("client-error-document-format-not-supported")
        return 42, None

    async def get_job(self, job_id):
        state = self.job_states.pop(0) if len(self.job_states) > 1 else self.job_states[0]
        return {"job-state": state, "job-state-message": "msg"}

    async def cancel_job(self, job_id):
        self.calls.append(("cancel", job_id))


PRINTER = parse_printers([{"id": "eco", "uri": "ipp://10.0.0.2/ipp/print"}])[0]
REMOTE = parse_printers([{"id": "r", "mode": "cups_remote", "uri": "ipp://srv:631/printers/Office"}])[0]


def make_runner(client, timeout=60):
    async def ensure_queue(printer):
        return "ipp+unix:///run/cups/cups.sock/printers/" + printer.cups_queue

    return Runner(ensure_queue=ensure_queue, job_timeout_s=timeout, poll_interval_s=0, client_factory=client)


async def test_successful_print_goes_through_cups_queue():
    client = FakeClient(ET2800_ATTRS, ["pending", "processing", "completed"])
    outcome = await make_runner(client).run(PRINTER, now=datetime(2026, 1, 1))
    assert outcome.result == PRINTED and outcome.job_id == 42
    assert ("client", "ipp+unix:///run/cups/cups.sock/printers/clogbot-eco") in client.calls
    _, fmt, job = next(c for c in client.calls if c[0] == "print")
    assert fmt == "application/pdf"
    assert job["media"] == "na_letter_8.5x11in"
    assert job["print-color-mode"] == "color"
    assert outcome.printer_info["inks"][1] == {"name": "Cyan ink", "color": "#00FFFF", "level": 72, "low": 15}


async def test_cups_remote_prints_straight_to_remote_queue():
    client = FakeClient(ET2800_ATTRS, ["completed"])
    outcome = await make_runner(client).run(REMOTE, now=datetime(2026, 1, 1))
    assert outcome.result == PRINTED
    assert not any("cups.sock" in str(c) for c in client.calls)


async def test_offline_printer_fails_without_submitting():
    client = FakeClient(ipp.IPPError("No route to host"), ["completed"])
    outcome = await make_runner(client).run(PRINTER, now=datetime(2026, 1, 1))
    assert outcome.result == FAILED
    assert "unreachable" in outcome.reason
    assert not any(c[0] == "print" for c in client.calls)


async def test_busy_printer_defers():
    client = FakeClient(attrs(**{"printer-state": 4}), ["completed"])
    outcome = await make_runner(client).run(PRINTER, now=datetime(2026, 1, 1))
    assert outcome.result == DEFERRED


async def test_aborted_job_is_a_failure():
    client = FakeClient(ET2800_ATTRS, ["processing", "aborted"])
    outcome = await make_runner(client).run(PRINTER, now=datetime(2026, 1, 1))
    assert outcome.result == FAILED and "aborted" in outcome.reason


async def test_stuck_job_is_cancelled_so_it_cannot_print_twice():
    client = FakeClient(ET2800_ATTRS, ["processing"])
    outcome = await make_runner(client, timeout=0).run(PRINTER, now=datetime(2026, 1, 1))
    assert outcome.result == FAILED
    assert "did not finish" in outcome.reason and "cancelled" in outcome.reason
    assert ("cancel", 42) in client.calls


async def test_rejected_job_is_reported():
    client = FakeClient(ET2800_ATTRS, ["completed"], fail_print=True)
    outcome = await make_runner(client).run(PRINTER, now=datetime(2026, 1, 1))
    assert outcome.result == FAILED and "rejected" in outcome.reason


@pytest.mark.simulator
async def test_real_ipp_print_to_simulator(simulator):
    """Full submit-and-track against CUPS's printer simulator (no CUPS queue in between)."""
    printer = parse_printers([{"id": "sim", "uri": simulator, "media": "na_letter_8.5x11in"}])[0]

    async def direct(p):
        return p.uri

    runner = Runner(ensure_queue=direct, job_timeout_s=60, poll_interval_s=0.5)
    outcome = await runner.run(printer, now=datetime(2026, 1, 1))
    assert outcome.result == PRINTED, outcome.reason
    assert outcome.job_id
