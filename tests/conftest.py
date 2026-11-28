from __future__ import annotations

import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

# Attributes captured from a real Epson ET-2800 (research/et2800-attributes.txt).
ET2800_ATTRS = {
    "printer-state": 3,
    "printer-state-reasons": "none",
    "printer-is-accepting-jobs": True,
    "media-ready": "na_letter_8.5x11in",
    "media-default": "na_letter_8.5x11in",
    "media-col-ready": {
        "media-size": {"x-dimension": 21590, "y-dimension": 27940},
        "media-top-margin": 300,
        "media-left-margin": 300,
        "media-right-margin": 300,
        "media-bottom-margin": 300,
        "media-type": "stationery",
        "media-source": "main",
    },
    "marker-names": ["Black ink", "Cyan ink", "Magenta ink", "Yellow ink"],
    "marker-colors": ["#000000", "#00FFFF", "#FF00FF", "#FFFF00"],
    "marker-levels": [30, 72, 72, 72],
    "marker-low-levels": [15, 15, 15, 15],
    "printer-make-and-model": "EPSON ET-2800 Series",
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def simulator(tmp_path_factory) -> str:
    """An ippeveprinter (CUPS's IPP Everywhere printer simulator) accepting PDF."""
    binary = shutil.which("ippeveprinter")
    if not binary:
        pytest.skip("ippeveprinter not installed")
    spool: Path = tmp_path_factory.mktemp("spool")
    port = _free_port()
    log = spool / "ippeveprinter.log"
    # -r off: no DNS-SD registration, which fails (and stops the simulator) without Avahi.
    proc = subprocess.Popen(
        [binary, "-p", str(port), "-d", str(spool), "-f", "application/pdf,image/pwg-raster", "-k", "-r", "off",
         "-n", "localhost", "ClogBot Test"],
        stdout=subprocess.DEVNULL,
        stderr=log.open("w"),
    )
    try:
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail(f"simulator did not start: {log.read_text()[-2000:]}")
        time.sleep(0.3)
        if proc.poll() is not None:
            pytest.fail(f"simulator exited ({proc.returncode}): {log.read_text()[-2000:]}")
        yield f"ipp://127.0.0.1:{port}/ipp/print"
    finally:
        proc.terminate()
        proc.wait(5)
