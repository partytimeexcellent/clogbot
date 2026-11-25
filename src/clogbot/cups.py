"""Running the container's private CUPS and managing ClogBot's queues in it.

CUPS listens only on a unix socket, so it never clashes with another CUPS on port 631.
For ``ipp`` printers ClogBot creates a driverless queue (``lpadmin -m everywhere``); CUPS
and cups-filters then convert the PDF test page to whatever raster the printer accepts.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from pathlib import Path

from .config import PrinterConfig

log = logging.getLogger(__name__)


class CupsError(Exception):
    pass


async def _run(*args: str, env: dict[str, str] | None = None, timeout: float = 90) -> str:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, **(env or {})},
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        raise CupsError(f"{args[0]} timed out after {timeout:g}s") from None
    text = out.decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        raise CupsError(f"{args[0]} failed ({proc.returncode}): {text}")
    return text


class Cups:
    def __init__(self, socket_path: str, *, manage: bool, conf_dir: str = "/etc/cups"):
        self.socket_path = socket_path
        self.manage = manage
        self.conf_dir = conf_dir
        self._proc: asyncio.subprocess.Process | None = None
        self._watch: asyncio.Task | None = None
        self._queues: dict[str, str] = {}  # queue name -> device URI it was created with
        self._lock = asyncio.Lock()

    @property
    def env(self) -> dict[str, str]:
        return {"CUPS_SERVER": self.socket_path}

    def queue_uri(self, queue: str) -> str:
        return f"ipp+unix://{self.socket_path}/printers/{queue}"

    # ------------------------------------------------------------ daemon

    async def start(self) -> None:
        if not self.manage:
            return
        if not shutil.which("cupsd"):
            raise CupsError("cupsd is not installed; set CLOGBOT_MANAGE_CUPS=false to use an external CUPS")
        Path(self.socket_path).parent.mkdir(parents=True, exist_ok=True)
        await self._spawn()
        self._watch = asyncio.create_task(self._watchdog(), name="cupsd-watchdog")

    async def _spawn(self) -> None:
        self._proc = await asyncio.create_subprocess_exec("cupsd", "-f", "-c", f"{self.conf_dir}/cupsd.conf")
        for _ in range(100):
            if Path(self.socket_path).exists():
                log.info("CUPS started (pid %s)", self._proc.pid)
                return
            if self._proc.returncode is not None:
                break
            await asyncio.sleep(0.1)
        raise CupsError("cupsd did not start; see the log above")

    async def _watchdog(self) -> None:
        while True:
            assert self._proc is not None
            code = await self._proc.wait()
            log.error("cupsd exited with code %s; restarting in 5 s", code)
            self._queues.clear()
            await asyncio.sleep(5)
            try:
                await self._spawn()
            except CupsError as exc:
                log.error("%s", exc)

    async def stop(self) -> None:
        if self._watch:
            self._watch.cancel()
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), 10)
            except TimeoutError:
                self._proc.kill()

    # ------------------------------------------------------------ queues

    async def ensure_queue(self, printer: PrinterConfig) -> str:
        """Create (or update) the driverless queue for an ipp printer; return its IPP URI.

        CUPS has to reach the printer to build the queue, so this fails while the printer is
        off; the caller treats that like any other "printer offline" problem.
        """
        queue = printer.cups_queue
        async with self._lock:
            if self._queues.get(queue) != printer.uri:
                log.info("Setting up CUPS queue %s for %s", queue, printer.uri)
                await _run(
                    "lpadmin",
                    "-h", self.socket_path,
                    "-p", queue,
                    "-E",
                    "-v", printer.uri,
                    "-m", "everywhere",
                    "-D", f"ClogBot: {printer.name}",
                    "-o", "printer-error-policy=abort-job",
                    env=self.env,
                )
                self._queues[queue] = printer.uri
        return self.queue_uri(queue)

    async def remove_queue(self, queue: str) -> None:
        async with self._lock:
            try:
                await _run("lpadmin", "-h", self.socket_path, "-x", queue, env=self.env)
            except CupsError as exc:
                log.debug("removing %s: %s", queue, exc)
            self._queues.pop(queue, None)

    async def forget_queue(self, queue: str) -> None:
        """Make the next ensure_queue rebuild the queue (e.g. after the printer changed)."""
        async with self._lock:
            self._queues.pop(queue, None)
