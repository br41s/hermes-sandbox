"""The connect page keeps the dashboard from retiring mid sign-up (hermes_cli/bl_connect/hold.py)."""

import asyncio

from hermes_cli.backend_retirement import RetirementFence
from hermes_cli.bl_connect.hold import SignupHold


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _hold(fence, clock, idle=60.0):
    return SignupHold(idle_seconds=idle, fence=lambda: fence, now=clock)


def test_a_sign_up_step_holds_one_reservation_however_many_steps():
    fence, clock = RetirementFence(), Clock()
    hold = _hold(fence, clock)
    try:
        hold.touch()
        hold.touch()
        assert fence.active_count() == 1
        assert fence.prepare() == {"ok": False, "idle": False}  # the dashboard cannot retire
    finally:
        hold.release_now()
    assert fence.active_count() == 0


def test_the_hold_ends_once_no_step_came_for_the_idle_time():
    fence, clock = RetirementFence(), Clock()
    hold = _hold(fence, clock)
    hold.touch()
    clock.t = 30.0
    hold.touch()
    clock.t = 70.0
    hold._expire()  # the first timer fires: touched 40 s ago, so it waits again
    assert fence.active_count() == 1
    clock.t = 91.0
    hold._expire()
    assert fence.active_count() == 0 and not hold.held
    hold.release_now()


def test_a_setup_run_holds_for_its_whole_length():
    fence, clock = RetirementFence(), Clock()
    hold = _hold(fence, clock)

    async def run():
        async with hold.during() as admitted:
            assert admitted
            assert fence.active_count() == 2  # the sign-up's reservation and the run's own
    try:
        hold.touch()
        asyncio.run(run())
        assert fence.active_count() == 1  # the run released; the sign-up hold remains
    finally:
        hold.release_now()


def test_a_retiring_dashboard_is_not_held_and_the_form_still_works():
    fence, clock = RetirementFence(), Clock()
    fence._committed = True  # retirement committed: admission is closed for good
    fence._token = "t"
    hold = _hold(fence, clock)
    hold.touch()
    assert not hold.held and fence.active_count() == 0


def test_a_broken_fence_never_fails_the_form():
    clock = Clock()

    def broken():
        raise RuntimeError("no fence")
    hold = SignupHold(idle_seconds=60, fence=broken, now=clock)
    hold.touch()

    async def run():
        async with hold.during() as admitted:
            assert not admitted
    asyncio.run(run())


def test_a_touch_while_the_hold_expires_keeps_exactly_one_reservation():
    """The release happens under the hold's own lock: a touch racing the expiry either keeps the
    old reservation or takes a new one, never ends with the flag and the fence apart."""
    import threading

    fence, clock = RetirementFence(), Clock()
    hold = _hold(fence, clock)
    for _ in range(200):
        hold.touch()
        clock.t += 61.0
        racer = threading.Thread(target=hold.touch)
        racer.start()
        hold._expire()
        racer.join()
        assert fence.active_count() == (1 if hold.held else 0)
        hold.release_now()
        assert fence.active_count() == 0
