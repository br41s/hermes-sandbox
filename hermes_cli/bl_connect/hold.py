"""Keep the dashboard up while a customer is going through the connect page (fork-owned).

The container's dashboard serves /conectar, and it retires itself (s6 restarts it) once it pins a
dependency generation the install has replaced (``web_server_generation_exit``). Its idle proof sees
turns, cron jobs, WebSockets and terminals, never a customer between two plain form posts, nor the
«Poner en marcha» setup running after the response (``routes._launch``). That setup creates the
customer's profile, whose plugin installs publish new generations, so on 2026-12-21 (Smart
Servicios, 02:52-02:58 UTC) the dashboard restarted three times during one sign-up and the
customer got 502s.

So the connect page reserves admission on upstream's retirement fence
(``hermes_cli.backend_retirement.retirement``, the hook every source of work uses): one
reservation while any sign-up saved state in the last :data:`IDLE_SECONDS`, and one per setup
running. A held reservation only delays the restart; the dashboard retires on its next poll once
both are released. Reserving fails only while the fence is closing or closed, and then the
dashboard is already on its way down.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Callable, Optional, Protocol

logger = logging.getLogger(__name__)

# A customer reads a screen, looks up a tax id or waits for an e-mail: 20 minutes without a step
# is a sign-up left for later, and a restart then costs nobody a page.
IDLE_SECONDS = 20 * 60


class Fence(Protocol):
    """What this module uses of ``hermes_cli.backend_retirement.RetirementFence``."""

    def acquire(self) -> bool: ...

    def release(self) -> None: ...


def _fence() -> Fence:
    from hermes_cli.backend_retirement import retirement

    return retirement


class SignupHold:
    """One fence reservation while sign-ups are active, released :data:`IDLE_SECONDS` after the last."""

    def __init__(self, *, idle_seconds: float = IDLE_SECONDS, fence: Optional[Callable[[], Fence]] = None,
                 now: Callable[[], float] = time.monotonic) -> None:
        self._idle = idle_seconds
        self._fence = fence or _fence
        self._now = now
        self._lock = threading.Lock()
        self._held = False
        self._last = 0.0
        self._timer: Optional[threading.Timer] = None

    @property
    def held(self) -> bool:
        with self._lock:
            return self._held

    def touch(self) -> None:
        """A sign-up just saved a step: hold (or keep holding) for another :data:`IDLE_SECONDS`."""
        with self._lock:
            self._last = self._now()
            if not self._held:
                try:
                    self._held = bool(self._fence().acquire())
                except Exception:  # health: allow BLE001 -- a broken fence must never fail a customer's form
                    logger.debug("connect: could not reserve the dashboard", exc_info=True)
                    return
                if not self._held:
                    return  # the dashboard is already retiring
            if self._timer is None:
                self._arm(self._idle)

    def _arm(self, delay: float) -> None:
        timer = threading.Timer(max(delay, 0.0), self._expire)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _expire(self) -> None:
        with self._lock:
            self._timer = None
            if not self._held:
                return
            left = self._last + self._idle - self._now()
            if left > 0:
                self._arm(left)  # touched since the timer started
                return
            # Released under the same lock as ``_held``, so no touch() can see the flag and the
            # fence disagree (RetirementFence.release takes only its own lock).
            self._held = False
            self._release()

    def release_now(self) -> None:
        """Drop the hold at once (tests, shutdown)."""
        with self._lock:
            timer, self._timer = self._timer, None
            if self._held:
                self._held = False
                self._release()
        if timer is not None:
            timer.cancel()

    def _release(self) -> None:
        try:
            self._fence().release()
        except Exception:  # health: allow BLE001
            logger.debug("connect: could not release the dashboard", exc_info=True)

    @asynccontextmanager
    async def during(self) -> AsyncGenerator[bool, None]:
        """Hold for the whole of one setup run, however long it takes."""
        try:
            admitted = bool(self._fence().acquire())
        except Exception:  # health: allow BLE001
            logger.debug("connect: could not reserve the dashboard", exc_info=True)
            admitted = False
        try:
            yield admitted
        finally:
            if admitted:
                self._release()
            self.touch()  # the customer reads the result next


signups = SignupHold()
