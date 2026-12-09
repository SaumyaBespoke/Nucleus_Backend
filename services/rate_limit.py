"""Rate limits for sign-in and the chat assistant (H-02).

Limits are counted IN MEMORY, PER PROCESS. They are not shared between uvicorn
workers or backend instances: with N processes, a client can make up to N times
the configured number of attempts. The initial deployment runs a single worker;
moving to several workers or instances needs a shared backend (for example
Redis) behind ``RateLimitBackend`` - endpoint code does not change.

Settings (environment, read when the process starts):

* RATE_LIMIT_ENABLED                      true
* RATE_LIMIT_LOGIN_FAILURES               5     failed sign-ins per email ...
* RATE_LIMIT_LOGIN_WINDOW_SECONDS         900   ... per 15 minutes; further WRONG passwords get 429.
                                                A correct password is always accepted and clears
                                                the count, so nobody can lock an employee out.
* RATE_LIMIT_LOGIN_SOURCE_LIMIT           600   sign-in attempts per source address ...
* RATE_LIMIT_LOGIN_SOURCE_WINDOW_SECONDS  60    ... per minute (0 turns the ceiling off)
* RATE_LIMIT_CHAT_PER_MINUTE              20    chat turns per user per minute
* RATE_LIMIT_CHAT_PER_DAY                 400   chat turns per user per day

Browser sign-ins reach the API through the NextAuth server, so they all arrive
from that server's address. The source ceiling is therefore deliberately
generous: it only stops a flood, never ordinary use by all employees together.
"""

from __future__ import annotations

import hashlib
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Rule:
    key: str
    limit: int
    window_seconds: float


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: int = 0  # whole seconds until the first rule that refused frees a slot


class RateLimitBackend(Protocol):
    """Storage for sliding-window event counts. Implementations must be thread-safe."""

    def hit(self, rules: list[Rule], now: float) -> Decision:
        """Atomically: refuse if any rule is full; otherwise record one event for every rule."""

    def blocked(self, rule: Rule, now: float) -> Decision:
        """Whether ``rule`` is full, without recording anything."""

    def record(self, rule: Rule, now: float) -> None:
        """Record one event for ``rule`` (no check)."""

    def reset(self, key: str) -> None:
        """Forget every event for ``key``."""

    def clear(self) -> None:
        """Forget everything (tests)."""


class InMemoryBackend:
    """Sliding windows in a dict of deques, guarded by one lock. Per process only."""

    def __init__(self, max_keys: int = 100_000):
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def _window(self, rule: Rule, now: float) -> deque[float]:
        events = self._events.get(rule.key)
        if events is None:
            if len(self._events) >= self._max_keys:
                self._evict(now)
            events = self._events.setdefault(rule.key, deque())
        cutoff = now - rule.window_seconds
        while events and events[0] <= cutoff:
            events.popleft()
        return events

    def _evict(self, now: float) -> None:
        """Bound memory: drop keys with no recent events, then the oldest half if still full."""
        for key in [k for k, v in self._events.items() if not v]:
            del self._events[key]
        if len(self._events) >= self._max_keys:
            ordered = sorted(self._events, key=lambda k: self._events[k][-1])
            for key in ordered[: len(ordered) // 2]:
                del self._events[key]

    @staticmethod
    def _retry_after(events: deque[float], rule: Rule, now: float) -> int:
        return max(1, math.ceil(events[0] + rule.window_seconds - now))

    def hit(self, rules: list[Rule], now: float) -> Decision:
        with self._lock:
            windows = [(rule, self._window(rule, now)) for rule in rules]
            for rule, events in windows:
                if len(events) >= rule.limit:
                    return Decision(False, self._retry_after(events, rule, now))
            for _, events in windows:
                events.append(now)
            return Decision(True)

    def blocked(self, rule: Rule, now: float) -> Decision:
        with self._lock:
            events = self._window(rule, now)
            if len(events) >= rule.limit:
                return Decision(False, self._retry_after(events, rule, now))
            return Decision(True)

    def record(self, rule: Rule, now: float) -> None:
        with self._lock:
            self._window(rule, now).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(str(os.getenv(name, "")).strip() or default))
    except ValueError:
        return default


def _enabled() -> bool:
    return str(os.getenv("RATE_LIMIT_ENABLED", "true")).strip().lower() not in {"0", "false", "no", "off"}


def _email_key(email: str) -> str:
    """Counters are kept per normalized email, stored as a hash (no addresses in memory)."""
    normalized = " ".join(str(email or "").split()).lower()
    return "login-fail:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class RateLimiter:
    """The limits Nucleus applies. Endpoints call these methods; the backend stores counts."""

    def __init__(self, backend: RateLimitBackend | None = None, clock=time.monotonic):
        self.backend: RateLimitBackend = backend or InMemoryBackend()
        self.clock = clock

    # --- sign-in -----------------------------------------------------------------

    def _login_failures(self, email: str) -> Rule:
        return Rule(_email_key(email), max(1, _env_int("RATE_LIMIT_LOGIN_FAILURES", 5)),
                    _env_int("RATE_LIMIT_LOGIN_WINDOW_SECONDS", 900) or 900)

    def check_login_source(self, source: str | None) -> Decision:
        """Before verifying a password: the flood ceiling for one source address.

        The per-email counter is deliberately NOT checked here: a correct password is
        always accepted, so knowing someone's email cannot lock them out.
        """
        if not _enabled():
            return Decision(True)
        limit = _env_int("RATE_LIMIT_LOGIN_SOURCE_LIMIT", 600)
        window = _env_int("RATE_LIMIT_LOGIN_SOURCE_WINDOW_SECONDS", 60)
        if limit and window and source:
            return self.backend.hit([Rule(f"login-src:{source}", limit, window)], self.clock())
        return Decision(True)

    def login_blocked(self, email: str) -> Decision:
        """Whether this email has reached its failure threshold (read only)."""
        if not _enabled():
            return Decision(True)
        return self.backend.blocked(self._login_failures(email), self.clock())

    def login_failed(self, email: str) -> Decision:
        """After a wrong password (or an unknown email): count it.

        Refused (429) once the email had already reached its threshold before this
        attempt; the failure is still counted. Unknown emails are counted the same way,
        so the answers never show whether an account exists.
        """
        if not _enabled():
            return Decision(True)
        rule = self._login_failures(email)
        now = self.clock()
        before = self.backend.blocked(rule, now)
        self.backend.record(rule, now)
        return before

    def login_succeeded(self, email: str) -> None:
        self.backend.reset(_email_key(email))

    # --- chat --------------------------------------------------------------------

    def check_chat(self, member_id) -> Decision:
        """One chat turn for this user, within the per-minute and per-day limits."""
        if not _enabled():
            return Decision(True)
        rules = []
        per_minute = _env_int("RATE_LIMIT_CHAT_PER_MINUTE", 20)
        per_day = _env_int("RATE_LIMIT_CHAT_PER_DAY", 400)
        if per_minute:
            rules.append(Rule(f"chat-min:{member_id}", per_minute, 60))
        if per_day:
            rules.append(Rule(f"chat-day:{member_id}", per_day, 86_400))
        return self.backend.hit(rules, self.clock()) if rules else Decision(True)


limiter = RateLimiter()
