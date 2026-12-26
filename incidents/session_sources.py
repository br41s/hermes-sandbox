"""What the incident sweep reads from outside its own module: each store's cron runs, through
the storage layer, and the extras the production image bakes."""

from __future__ import annotations

from pathlib import Path


RUNS_PAGE = 200


def cron_runs_in(db: Path, since_epoch: float) -> list[tuple]:
    """One store's ended cron runs started after ``since_epoch``, read through the storage layer
    (``persistence_assembly``), newest first, paged until the listing reaches older runs.

    Chosen by ``source``, never by id: the unified runtime names a run ``local-<hash>``, and while
    this looked for ``cron_*`` ids it matched no run at all from 2026-10-24 to 2026-12-26 and the
    sweep called that clean. The last column is the run's job id, which that id no longer says."""
    from agent.context_compressor import MAX_ITERATIONS_SUMMARY_REQUEST
    from persistence.conversation.messages import TranscriptRead, TranscriptView
    from persistence.conversation.sessions import SessionOrder, SessionQuery, SessionWindow
    from persistence.core.identity import SessionId
    from persistence_assembly import open_persistence_reader

    query = SessionQuery(include_children=True, include_hidden=True, include_subagents=True,
                         include_archived=True, project_compression_tips=False, order=SessionOrder.STARTED_AT)
    found: list[tuple] = []
    with open_persistence_reader(db) as store:
        offset = 0
        while True:
            entries = store.sessions.list_sessions(query, SessionWindow(limit=RUNS_PAGE, offset=offset))
            for entry in entries:
                row = entry.as_list_row()
                started_at = row.get("started_at")
                if not isinstance(started_at, (int, float)) or started_at <= since_epoch:
                    return found  # started_at order, newest first: the rest are older
                session_id = str(row.get("id") or "")
                if row.get("source") != "cron" or row.get("ended_at") is None:
                    continue
                cap_hit = any(
                    wire.get("role") == "user" and isinstance(wire.get("content"), str)
                    and wire["content"].startswith(MAX_ITERATIONS_SUMMARY_REQUEST)
                    for wire in (message.as_wire_row() for message in store.messages.read_transcript(
                        SessionId(session_id), TranscriptRead(view=TranscriptView.ALL))))
                run = store.sessions.cron_run_identity(SessionId(session_id))
                found.append((session_id, started_at, row.get("api_call_count"), row.get("model"),
                              row.get("end_reason"), int(cap_hit), run.cron_job_id if run else ""))
            if len(entries) < RUNS_PAGE:
                return found
            offset += RUNS_PAGE


# The extras the Dockerfile bakes into /opt/hermes/.venv: `pm.build_env --all-extras`, every extra
# pyproject.toml declares but its opt-in ones (upstream v1.0.8). Everything else in uv.lock arrives
# through a lazy-installed extra, into /opt/data/installs/<key>/environments/<id>/venv, on first use.
# Read from pyproject with pm's own rule, so it cannot drift from the build;
# tests/test_dependency_alert_incident.py fails if the Dockerfile stops building --all-extras.
def image_extras(repo_dir: Path) -> tuple[str, ...]:
    try:
        from pm.features import declared_extras, opt_in_extras

        skipped = set(opt_in_extras(repo_dir))
        return tuple(extra for extra in declared_extras(repo_dir) if extra not in skipped)
    except (ImportError, OSError, ValueError, KeyError):
        return ("all",)
