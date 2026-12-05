"""A connection kept beyond its function must not hang interpreter exit.

CPython 3.13+ finalizes an unclosed ``sqlite3.Connection`` with a ``ResourceWarning``, which takes
the warnings lock first; a daemon thread frozen by finalization while holding that lock hangs the
process forever. ``sqlite_support.ExitSafeConnection`` (the base of every long-lived opener's
factory) returns from its finalizer during finalization and leaves the handle to process exit.
"""

import _warnings
import gc
import os
import sqlite3
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from hermes_cli.sqlite_safe_read import TrackedConnection
from sqlite_support import ExitSafeConnection, ExitSafeMixin

REPO_ROOT = Path(__file__).resolve().parents[3]

_HAS_WARNINGS_LOCK = hasattr(_warnings, "_acquire_lock")

_WARNINGS_LOCK = (
    "_ns = {}\n"
    "exec(\"import _warnings, threading\\nheld = threading.Event()\\ndef hold():\\n"
    "    _warnings._acquire_lock()\\n    held.set()\\n    threading.Event().wait()\\n\", _ns)\n"
    "threading.Thread(target=_ns[\"hold\"], daemon=True).start()\n"
    "assert _ns[\"held\"].wait(5)\n"
    "print(\"warnings lock held\", flush=True)\n"
)

_OPEN_DB_LEFT_FOR_FINALIZATION = (
    "import gc, sys, threading\n"
    "import sqlite_support\n"
    "gc.disable()  # the cycle below stays uncollected until finalization\n"
    "class Box: pass\n"
    "box = Box(); box.self = box\n"
    "box.conn = sqlite_support.open_db(sys.argv[1], db_label=\"x\")\n"
    "box.conn.execute(\"CREATE TABLE t (x)\")\n"
    "del box\n"
) + _WARNINGS_LOCK

_EXIT_SAFE_CONNECTION_LEFT_FOR_FINALIZATION = (
    "import gc, sqlite3, sys, threading\n"
    "from sqlite_support import ExitSafeConnection\n"
    "gc.disable()\n"
    "class Box: pass\n"
    "box = Box(); box.self = box\n"
    "box.conn = sqlite3.connect(sys.argv[1], factory=ExitSafeConnection)\n"
    "box.conn.execute(\"CREATE TABLE t (x)\")\n"
    "del box\n"
) + _WARNINGS_LOCK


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


@pytest.mark.skipif(not _HAS_WARNINGS_LOCK, reason="no C warnings lock before Python 3.13")
def test_open_db_left_for_finalization_exits_while_a_daemon_holds_the_warnings_lock(tmp_path):
    result = _run_child(_OPEN_DB_LEFT_FOR_FINALIZATION, tmp_path / "x.db", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "warnings lock held" in result.stdout, result.stdout


@pytest.mark.skipif(not _HAS_WARNINGS_LOCK, reason="no C warnings lock before Python 3.13")
def test_exit_safe_connection_left_for_finalization_exits_while_a_daemon_holds_the_warnings_lock(tmp_path):
    result = _run_child(_EXIT_SAFE_CONNECTION_LEFT_FOR_FINALIZATION, tmp_path / "x.db", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "warnings lock held" in result.stdout, result.stdout


@pytest.mark.skipif(sys.version_info < (3, 13), reason="sqlite3 warns on unclosed connections from 3.13")
def test_exit_safe_connection_leaked_at_runtime_still_warns(tmp_path):
    conn = sqlite3.connect(tmp_path / "leak.db", factory=ExitSafeConnection)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        del conn
        gc.collect()
    assert any(issubclass(w.category, ResourceWarning) and "unclosed database" in str(w.message) for w in caught)


def _open_support(tmp_path: Path) -> sqlite3.Connection:
    import sqlite_support

    return sqlite_support.open_db(tmp_path / "support.db", db_label="x")


def _open_util(tmp_path: Path) -> sqlite3.Connection:
    from hermes_cli.sqlite_util import open_db

    return open_db(tmp_path / "util.db", db_label="x")


def _open_crm(tmp_path: Path) -> sqlite3.Connection:
    from plugins.crm import crm_db

    return crm_db.connect(tmp_path / "crm.db")


def _open_recovery(tmp_path: Path) -> sqlite3.Connection:
    from persistence.sqlite.admin._recovery import _connect

    return _connect(tmp_path / "recovery.db")


def _open_response_store(tmp_path: Path):
    from gateway.platforms.api_server_response_store import ResponseStore

    return ResponseStore(db_path=str(tmp_path / "response_store.db"))


def _open_run_idempotency(tmp_path: Path):
    from gateway.platforms.api_server_run_idempotency import RunIdempotencyStore

    return RunIdempotencyStore(db_path=str(tmp_path / "runs_idempotency.db"))


@pytest.mark.parametrize("opener", [
    _open_support, _open_util, _open_crm, _open_recovery, _open_response_store, _open_run_idempotency,
], ids=["sqlite_support.open_db", "sqlite_util.open_db", "crm_db.connect", "_recovery._connect",
        "ResponseStore", "RunIdempotencyStore"])
def test_converted_openers_return_an_exit_safe_connection(tmp_path, opener):
    opened = opener(tmp_path)
    conn = opened if isinstance(opened, sqlite3.Connection) else opened._conn
    try:
        assert isinstance(conn, ExitSafeConnection), type(conn)
    finally:
        opened.close()


def test_tracked_connection_is_exit_safe():
    assert issubclass(TrackedConnection, ExitSafeMixin)
