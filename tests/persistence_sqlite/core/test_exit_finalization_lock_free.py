"""Nothing SQLite-related may take a lock during interpreter finalization.

A daemon thread frozen by finalization at its next GIL acquire keeps any lock it held forever, so a
tracked connection's C finalizer (a ResourceWarning takes the warnings lock first) or ``StoreHolder.close()``
running during finalization would hang the process. Handles are closed by ``atexit`` hooks first, and what
still runs at finalization is lock-free.
"""

import _warnings
import gc
import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from hermes_cli.sqlite_safe_read import connect_tracked

REPO_ROOT = Path(__file__).resolve().parents[3]

_HAS_WARNINGS_LOCK = hasattr(_warnings, "_acquire_lock")

_TRACKED_LEFT_FOR_FINALIZATION = r"""
import gc, sys, threading
from hermes_cli.sqlite_safe_read import connect_tracked
gc.disable()  # the cycle below stays uncollected until finalization
class Box: pass
box = Box(); box.self = box
box.conn = connect_tracked(sys.argv[1])
box.conn.execute("CREATE TABLE t (x)")
del box
_ns = {}
exec("import _warnings, threading\nheld = threading.Event()\ndef hold():\n    _warnings._acquire_lock()\n"
     "    held.set()\n    threading.Event().wait()\n", _ns)
threading.Thread(target=_ns["hold"], daemon=True).start()
assert _ns["held"].wait(5)
print("warnings lock held", flush=True)
"""

_READ_ONLY_HOLDER_LEFT_OPEN = r"""
import os, sys
from pathlib import Path
from persistence.sqlite._holder import StoreHolder
StoreHolder(Path(sys.argv[1])).close()          # create the file
_real_close = StoreHolder.close
def _close_wrapper(self, _real=_real_close, _write=os.write, _is_finalizing=sys.is_finalizing):
    _real(self)
    _write(1, f"closed finalizing={_is_finalizing()} open={self._conn is not None}\n".encode())
StoreHolder.close = _close_wrapper
holder = StoreHolder(Path(sys.argv[1]), read_only=True)
"""

_REOPENED_STORE_WITH_HELD_LOCKS = r"""
import atexit, sys
from pathlib import Path
_ns = {}
exec(
    "import _warnings, threading\n"
    "def _hold(acquire, held):\n"
    "    acquire()\n"
    "    held.set()\n"
    "    threading.Event().wait()\n"
    "def start(lock):\n"
    "    for acquire in (lock.acquire, _warnings._acquire_lock):\n"
    "        held = threading.Event()\n"
    "        threading.Thread(target=_hold, args=(acquire, held), daemon=True).start()\n"
    "        assert held.wait(5)\n",
    _ns,
)
def _late_write():
    # Registered before the stores are imported, so it runs after their exit hooks closed the store.
    db.set_meta("late", "1")  # a daemon-style write after the hooks: reopens the closed writer (#94736)
    print("reopened", db._conn is not None, flush=True)
    _ns["start"](db._lock)  # frozen daemons now hold the holder's write lock and the warnings lock
    print("locks held", flush=True)
atexit.register(_late_write)
import persistence.sqlite._registry as _registry
db = _registry.acquire(Path(sys.argv[1]))
db.set_meta("probe", "1")
"""

_REOPENED_STORE_WAL_GENERATION = r"""
import atexit, gc, os, sys, weakref
from pathlib import Path
import sqlite_support
# This host's SQLite may be the WAL-reset-vulnerable build; pin WAL so the sidecar topology matches.
sqlite_support.is_sqlite_wal_reset_vulnerable = lambda version_info=None: False
sqlite_support.resolve_journal_mode = lambda: "wal"
gc.disable()  # the holder's self-cycle below stays uncollected until finalization
_ns = {}
exec(
    "import _warnings, threading\n"
    "def _hold(acquire, held):\n"
    "    acquire()\n"
    "    held.set()\n"
    "    threading.Event().wait()\n"
    "def start(lock):\n"
    "    for acquire in (lock.acquire, _warnings._acquire_lock):\n"
    "        held = threading.Event()\n"
    "        threading.Thread(target=_hold, args=(acquire, held), daemon=True).start()\n"
    "        assert held.wait(5)\n",
    _ns,
)
def _late_write():
    # Registered before the stores are imported, so it runs after their exit hooks closed the store.
    db = _ref()  # the registry released the holder; its self-cycle is the last strong reference
    db.set_meta("late", "1")  # a daemon-style write after the hooks: reopens the closed writer (#94736)
    print("reopened", db._conn is not None, flush=True)
    recorded = dict(db._db_sidecar_identity)
    assert recorded.get("-wal"), f"the reopened holder recorded no WAL generation: {recorded!r}"
    if sys.argv[2] == "replace":
        wal = Path(sys.argv[1] + "-wal")
        os.unlink(wal)
        wal.write_bytes(b"a different generation")
    _ns["start"](db._lock)  # frozen daemons now hold the holder's write lock and the warnings lock
    print("locks held", flush=True)
atexit.register(_late_write)
import persistence.sqlite._registry as _registry
def _open_holder():
    db = _registry.acquire(Path(sys.argv[1]))
    db._test_cycle = db  # collected at finalization, where close() must stay lock-free
    db.set_meta("probe", "1")
    return weakref.ref(db)
_ref = _open_holder()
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


@pytest.mark.skipif(not _HAS_WARNINGS_LOCK, reason="no C warnings lock before Python 3.13")
def test_tracked_connection_left_for_finalization_exits_while_a_daemon_holds_the_warnings_lock(tmp_path):
    result = _run_child(_TRACKED_LEFT_FOR_FINALIZATION, tmp_path / "state.db", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "warnings lock held" in result.stdout, result.stdout


@pytest.mark.skipif(sys.version_info < (3, 13), reason="sqlite3 warns on unclosed connections from 3.13")
def test_tracked_connection_leaked_at_runtime_still_warns(tmp_path):
    conn = connect_tracked(tmp_path / "leak.db")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        del conn
        gc.collect()
    assert any(issubclass(w.category, ResourceWarning) and "unclosed database" in str(w.message) for w in caught)


def test_unclosed_read_only_holder_is_closed_by_the_exit_hook(tmp_path):
    result = _run_child(_READ_ONLY_HOLDER_LEFT_OPEN, tmp_path / "state.db", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "closed finalizing=False open=False" in result.stdout, result.stdout
    assert "finalizing=True" not in result.stdout, result.stdout


@pytest.mark.skipif(not _HAS_WARNINGS_LOCK, reason="no C warnings lock before Python 3.13")
def test_store_reopened_after_the_exit_hooks_exits_while_daemons_hold_its_locks(tmp_path):
    result = _run_child(_REOPENED_STORE_WITH_HELD_LOCKS, tmp_path / "state.db", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "reopened True" in result.stdout, result.stdout
    assert "locks held" in result.stdout, result.stdout


@pytest.mark.skipif(not _HAS_WARNINGS_LOCK, reason="no C warnings lock before Python 3.13")
def test_late_reopened_store_warns_about_a_lost_wal_generation_at_exit(tmp_path):
    db_path = tmp_path / "state.db"
    result = _run_child(_REOPENED_STORE_WAL_GENERATION, db_path, tmp_path, "replace")
    assert result.returncode == 0, result.stderr
    assert "locks held" in result.stdout, result.stdout
    assert "was lost after its last write check and is NOT captured at exit" in result.stderr, result.stderr
    assert str(db_path.resolve()) in result.stderr, result.stderr


@pytest.mark.skipif(not _HAS_WARNINGS_LOCK, reason="no C warnings lock before Python 3.13")
def test_late_reopened_store_does_not_warn_while_its_wal_generation_is_intact(tmp_path):
    db_path = tmp_path / "state.db"
    result = _run_child(_REOPENED_STORE_WAL_GENERATION, db_path, tmp_path, "keep")
    assert result.returncode == 0, result.stderr
    assert "locks held" in result.stdout, result.stdout
    assert "was lost after its last write check and is NOT captured at exit" not in result.stderr, result.stderr
