"""Epson maintenance commands: nozzle check and head cleaning.

IPP has no maintenance operation, but Epson inkjets accept their "remote mode" commands
when they arrive as a raw (``application/octet-stream``) job. These are the same bytes
Gutenprint's ``escputil`` sends (``escputil -n`` / ``escputil -c``); both were tested on an
ET-2800 over Wi-Fi (research/ET-2800.md).
"""

from __future__ import annotations

from typing import Any

from . import ipp

NOZZLE_CHECK = "nozzle_check"
HEAD_CLEANING = "head_cleaning"
ACTIONS = (NOZZLE_CHECK, HEAD_CLEANING)
LABELS = {NOZZLE_CHECK: "nozzle check", HEAD_CLEANING: "head cleaning"}

RAW_FORMAT = "application/octet-stream"

# Leave packet mode and reset, then enter remote mode ("REMOTE1").
_START = b"\x00\x00\x00\x1b\x01@EJL 1284.4\n@EJL     \n" + b"\x1b@\x1b@" + b"\x1b(R\x08\x00\x00REMOTE1"
# Leave remote mode, then reset.
_END = b"\x1b\x00\x00\x00" + b"\x1b\x00\x0c\x1b\x00\x1b\x00"

_BODIES = {
    # VI: select the version-independent form; NC: print the nozzle pattern.
    NOZZLE_CHECK: b"VI\x02\x00\x00\x00" + b"NC\x02\x00\x00\x10" + b"NC\x02\x00\x00\x00",
    # CH with 0: clean all colours.
    HEAD_CLEANING: b"CH\x02\x00\x00\x00",
}


def command(action: str) -> bytes:
    return _START + _BODIES[action] + _END


def supports_maintenance(attrs: dict[str, Any]) -> bool:
    """True for Epson printers that accept raw jobs over IPP."""
    model = str(attrs.get("printer-make-and-model") or "")
    formats = [str(f) for f in ipp.as_list(attrs.get("document-format-supported"))]
    return model.upper().startswith("EPSON") and RAW_FORMAT in formats
