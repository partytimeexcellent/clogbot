"""Web admin login: one password, a signed session cookie, and a limit on failed attempts.

The cookie holds an expiry time and an HMAC of it, so sessions survive restarts without a
session table. The HMAC also covers a fingerprint of the password, so changing the
password signs everyone out.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path

COOKIE = "clogbot_session"
SESSION_DAYS = 30
MAX_FAILURES = 5
FAILURE_WINDOW_S = 300


def load_or_create_secret(path: Path) -> bytes:
    if path.exists():
        data = path.read_bytes().strip()
        if len(data) >= 32:
            return data
    data = secrets.token_hex(32).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data + b"\n")
    return data


class Auth:
    def __init__(self, mode: str, password: str | None, secret: bytes, *, clock=time.time):
        self.mode = mode
        self.password = password or None
        self.secret = secret
        self.clock = clock
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    @property
    def disabled(self) -> bool:
        """No ClogBot login: turned off, or Home Assistant signs people in instead."""
        return self.mode in ("disabled", "homeassistant")

    @property
    def homeassistant(self) -> bool:
        return self.mode == "homeassistant"

    @property
    def configured(self) -> bool:
        """False when login is on but no password was set, so nobody can sign in yet."""
        return self.disabled or self.password is not None

    def _sign(self, expires: int) -> str:
        fingerprint = hashlib.sha256((self.password or "").encode()).digest()
        return hmac.new(self.secret, str(expires).encode() + b"." + fingerprint, hashlib.sha256).hexdigest()

    def check_password(self, supplied: str) -> bool:
        if self.password is None:
            return False
        return hmac.compare_digest(supplied.encode(), self.password.encode())

    def new_session(self) -> tuple[str, int]:
        """Cookie value and max-age in seconds."""
        max_age = SESSION_DAYS * 86400
        expires = int(self.clock()) + max_age
        return f"{expires}.{self._sign(expires)}", max_age

    def valid_session(self, value: str | None) -> bool:
        if not value or self.password is None:
            return False
        expires_text, _, signature = value.partition(".")
        if not expires_text.isdigit() or int(expires_text) < self.clock():
            return False
        return hmac.compare_digest(signature, self._sign(int(expires_text)))

    # ------------------------------------------------------------ rate limit

    def _recent(self, client: str) -> deque[float]:
        attempts = self._failures[client]
        cutoff = self.clock() - FAILURE_WINDOW_S
        while attempts and attempts[0] < cutoff:
            attempts.popleft()
        return attempts

    def locked_out(self, client: str) -> bool:
        return len(self._recent(client)) >= MAX_FAILURES

    def note_failure(self, client: str) -> None:
        self._recent(client).append(self.clock())
        if len(self._failures) > 10_000:  # don't let random clients grow this forever
            self._failures.clear()

    def clear_failures(self, client: str) -> None:
        self._failures.pop(client, None)
