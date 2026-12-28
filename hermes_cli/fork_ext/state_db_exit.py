"""fork: state.db handles at interpreter exit, kept out of ``persistence/sqlite/_holder.py``.

Three fixes (``fix(state)``: do not hang interpreter exit on an unclosed shared holder, take no lock while the
interpreter finalizes, warn at exit about an uncaptured lost WAL generation). ``_holder.py`` keeps one-line
seams: :func:`track` when a holder finishes opening, :func:`close_while_finalizing` as ``close()``'s first
branch during finalization. The v1.1.2 merge moved them here to keep that upstream file under its size cap.

Imported at the top of ``_holder.py`` on purpose: during finalization nothing here may import, log or lock.
"""

from __future__ import annotations

import atexit
import logging
import os
import threading
import weakref
from pathlib import Path
from typing import Any

from persistence.sqlite._state import lockguard as _lockguard
from persistence.sqlite._state.common import stat_db_file_identity as _stat_db_file_identity

logger = logging.getLogger("hermes_state")

# Every StoreHolder that finished opening, so the exit hook can close the private ones before finalization.
# Weak: tracking never keeps an abandoned handle alive. The lock guards add() against the hook's snapshot.
_open_holders: "weakref.WeakSet[Any]" = weakref.WeakSet()
_open_holders_lock = threading.Lock()

_UNCAPTURED_GENERATION_AT_EXIT_MSG = (
    "hermes: the WAL generation of {db} was lost after its last write check and is NOT captured at "
    "exit; {size} bytes of committed frames in the unlinked WAL die with this process. Run "
    "`hermes sessions recover --source {db} --inspect-only` before restarting.\n")


def track(holder: Any) -> None:
    """A holder finished opening: the exit hook closes it if it is still open then."""
    with _open_holders_lock:
        _open_holders.add(holder)


def close_while_finalizing(holder: Any) -> None:
    """``StoreHolder.close()`` during interpreter finalization: no lock, no import.

    Every lock ``close()`` takes may be held forever by a daemon thread frozen mid-write, and the shared
    branch's import by one frozen mid-import. Handles still open here were closed by the exit hooks first;
    one opened after them is left to process exit (see ExitSafeMixin.__del__). A lost WAL generation is
    detected by stat only and reported, never captured (an import, a log or a lock here could hang); its
    frames die with this process."""
    conn = holder.__dict__.get("_conn")
    if conn is None or holder.read_only:
        return
    recorded = holder.__dict__.get("_db_sidecar_identity") or {}
    if not holder._db_wal_generation_lost and recorded:
        base = os.fspath(holder.db_path)
        if any(_stat_db_file_identity(Path(base + s)) != ident for s, ident in recorded.items()):
            holder._db_wal_generation_lost = True
    if holder._db_wal_generation_lost:
        if holder._retire_connection is not None:
            holder._pin_connection(conn)
        if holder.__dict__.get("_retired_generation_capture") is None:
            _warn_uncaptured_generation_at_exit(holder.db_path, recorded)


def _warn_uncaptured_generation_at_exit(db_path, recorded) -> None:
    """One lock-free stderr line for a WAL generation lost after the exit hooks ran.

    Runs during interpreter finalization, where an import, a log or a lock can hang: the WAL size is
    read from this process's own descriptors (``own_descriptors``) and the line goes straight to
    fd 2. It reports only; capturing the frames there is unsafe."""
    try:
        wal_ident = tuple(recorded.get("-wal") or ())
        size = "unknown"
        if wal_ident:
            for fd, ident in _lockguard.own_descriptors() or ():
                if ident == wal_ident:
                    try:
                        size = os.fstat(fd).st_size
                    except OSError:
                        pass
                    break
        os.write(2, _UNCAPTURED_GENERATION_AT_EXIT_MSG.format(db=db_path, size=size).encode())
    except Exception:  # health: allow BLE001 S110 -- finalization must never raise and nothing can log here
        pass


def _close_private_holders_at_exit() -> None:
    """``atexit`` hook: close every private holder still open, before finalization.

    Registry-shared holders are the registry's (its own exit hook runs ``close_all()``). ``close()`` runs in
    full here, so the quarantine, lost-WAL-generation and checkpoint rules apply as on any explicit close."""
    with _open_holders_lock:
        holders = list(_open_holders)
    for holder in holders:
        if holder._shared_registry_owned or holder.__dict__.get("_conn") is None:
            continue
        try:
            holder.close()
        except Exception:  # health: allow BLE001 -- an exit hook must never raise; the failure is logged
            logger.warning("Closing a state.db holder at exit failed (%s)", holder.db_path, exc_info=True)


atexit.register(_close_private_holders_at_exit)
