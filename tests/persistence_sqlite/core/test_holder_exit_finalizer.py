"""An unclosed holder must not deadlock interpreter exit.

A registry-shared ``StoreHolder`` releases its refcount by importing
``persistence.sqlite._registry``. At interpreter exit that import cannot succeed (``sys.meta_path``
is already None) and, while a frozen daemon thread holds the import lock, it blocks forever, so the
process never exits. Private holders are closed at exit by the holder module's atexit hook, before finalization.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

_SHARED_DEADLOCK = r"""
import _imp
import atexit
import sys
import threading
from pathlib import Path

go, held = threading.Event(), threading.Event()


def _at_exit():
    # The registry's own atexit hook (registered later, so it ran first) closed the holder: acquire again, as a
    # daemon thread touching the store after that hook would, so finalization still meets an unclosed holder.
    _registry.acquire(Path(sys.argv[1]))
    go.set()
    if held.wait(10):
        print("import lock held", flush=True)


atexit.register(_at_exit)  # registered first so it runs last

import persistence.sqlite._registry as _registry

_registry.acquire(Path(sys.argv[1]))


def _hold_import_lock():
    go.wait()
    _imp.acquire_lock()
    held.set()
    threading.Event().wait()


threading.Thread(target=_hold_import_lock, daemon=True).start()
"""

_PRIVATE_CLOSE = r"""
import os
import sys
from pathlib import Path

from persistence.sqlite._holder import StoreHolder

_real_close = StoreHolder.close


def _close_wrapper(self, _real=_real_close, _write=os.write, _is_finalizing=sys.is_finalizing):
    _real(self)
    _write(1, f"closed finalizing={_is_finalizing()} open={self._conn is not None}\n".encode())


StoreHolder.close = _close_wrapper

holder = StoreHolder(Path(sys.argv[1]))
"""


def _run_child(script: str, db_path: Path, tmp_path: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "HERMES_HOME": str(tmp_path)}
    return subprocess.run(
        [sys.executable, "-c", script, str(db_path)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_unclosed_shared_holder_does_not_deadlock_exit(tmp_path):
    result = _run_child(_SHARED_DEADLOCK, tmp_path / "state.db", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "import lock held" in result.stdout


def test_unclosed_private_holder_still_closes_at_exit(tmp_path):
    result = _run_child(_PRIVATE_CLOSE, tmp_path / "state.db", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "closed finalizing=False open=False" in result.stdout, result.stdout
    assert "finalizing=True" not in result.stdout, result.stdout
