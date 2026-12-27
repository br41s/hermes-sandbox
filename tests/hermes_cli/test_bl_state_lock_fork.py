"""The lock over the ``bl_*.json`` state files holds between processes, not only between handlers."""

import asyncio
import subprocess
import sys

import pytest

from hermes_cli import bl_rental_webhook as rental

fcntl = pytest.importorskip("fcntl")

_HOLDER = """
import fcntl, sys
handle = open(sys.argv[1], "w")
fcntl.flock(handle, fcntl.LOCK_EX)
print("held", flush=True)
sys.stdin.readline()
"""


@pytest.fixture
def lock(tmp_path, monkeypatch):
    monkeypatch.setattr(rental, "_hermes_home", lambda: tmp_path)
    return rental._StateLock()


@pytest.fixture
def other_process(tmp_path):
    proc = subprocess.Popen([sys.executable, "-c", _HOLDER, str(tmp_path / rental.STATE_LOCK_FILENAME)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "held"
    yield proc
    proc.kill()
    proc.wait()


async def _enter(lock):
    async with lock:
        return True


def test_it_waits_for_the_other_process_and_then_goes_on(lock, other_process):
    async def scenario():
        waiting = asyncio.create_task(_enter(lock))
        done, _ = await asyncio.wait({waiting}, timeout=0.3)
        assert not done
        other_process.stdin.write("\n")
        other_process.stdin.flush()
        assert await asyncio.wait_for(waiting, 10)

    asyncio.run(scenario())


def test_a_cancelled_wait_leaves_nothing_locked(lock, other_process):
    async def scenario():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_enter(lock), 0.2)
        other_process.kill()
        other_process.wait()
        assert await asyncio.wait_for(_enter(lock), 10)

    asyncio.run(scenario())


def test_handlers_of_one_process_still_take_turns(lock):
    inside, most = 0, 0

    async def one():
        nonlocal inside, most
        async with lock:
            inside += 1
            most = max(most, inside)
            await asyncio.sleep(0)  # let another one in, if it could
            inside -= 1

    async def scenario():
        await asyncio.gather(*(one() for _ in range(5)))

    asyncio.run(scenario())
    assert most == 1
