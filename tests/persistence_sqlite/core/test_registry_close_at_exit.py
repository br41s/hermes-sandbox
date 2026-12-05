"""The registry's ``atexit`` hook must close every shared holder before finalization.

At finalization an unclosed ``sqlite3.Connection`` emits a ResourceWarning from its finalizer, which
takes CPython's warnings lock first; a daemon thread frozen while holding that lock then hangs the
process forever. ``atexit`` runs before finalization, so the hook's normal ``close()`` is safe.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

_WARNINGS_LOCK_HOLDER = r"""
import sys, threading
from pathlib import Path
import persistence.sqlite._registry as _registry
db = _registry.acquire(Path(sys.argv[1]))
db.set_meta("probe", "1")
del db  # only the registry holds the holder now
# The lock holder's globals must not be __main__'s: a frozen frame keeps its globals alive, which would keep the
# holder reachable and hide the hang.
_ns = {}
exec(
    "import _warnings, threading\n"
    "held = threading.Event()\n"
    "def hold():\n"
    "    _warnings._acquire_lock()\n"
    "    held.set()\n"
    "    threading.Event().wait()\n",
    _ns,
)
threading.Thread(target=_ns["hold"], daemon=True).start()
assert _ns["held"].wait(5)
print("warnings lock held", flush=True)
"""

_EXIT_CHECKPOINT = r"""
import logging, sqlite3, sys
from pathlib import Path
logging.basicConfig(stream=sys.stdout, level=logging.WARNING, format="LOG %(message)s")
import persistence.sqlite._registry as _registry
db = _registry.acquire(Path(sys.argv[1]))
db.set_meta("probe", "1")
db._conn.set_trace_callback(lambda sql: print("SQL", sql, flush=True))
if sys.argv[2] == "1":
    try:
        db._halt_db_corrupt(sqlite3.DatabaseError("database disk image is malformed"))
    except Exception as exc:
        print("quarantined", type(exc).__name__, flush=True)
print("exiting", flush=True)
"""


def _run_child(script: str, db_path: Path, tmp_path: Path, *extra: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "HERMES_HOME": str(tmp_path)}
    return subprocess.run(
        [sys.executable, "-c", script, str(db_path), *extra],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_unclosed_shared_holder_exits_while_a_daemon_holds_the_warnings_lock(tmp_path):
    result = _run_child(_WARNINGS_LOCK_HOLDER, tmp_path / "state.db", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "warnings lock held" in result.stdout


@pytest.mark.parametrize("quarantined", [False, True], ids=["healthy", "quarantined"])
def test_exit_hook_skips_the_checkpoint_of_a_quarantined_holder(tmp_path, quarantined):
    result = _run_child(
        _EXIT_CHECKPOINT, tmp_path / "state.db", tmp_path, "1" if quarantined else "0"
    )
    assert result.returncode == 0, result.stderr
    assert "exiting" in result.stdout
    checkpoints = [
        line
        for line in result.stdout.splitlines()
        if line.startswith("SQL") and "wal_checkpoint" in line
    ]
    if quarantined:
        assert "quarantined StateDbCorruptError" in result.stdout
        assert not checkpoints
        assert "Skipping the close-time WAL checkpoint" in result.stdout
    else:
        assert checkpoints
