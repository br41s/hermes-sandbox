"""Collect the facts the monthly agent review reads, from every cron store. Read-only.

One JSON document on stdout: per job its schedule, model, prompt drift, runs by outcome,
errors, cost, tools used and the text of its last answers. It never writes and never calls a
model, so it can run beside the live gateway as the ``hermes`` user:

    PYTHONPATH=/opt/hermes /opt/hermes/.venv/bin/python -m agent_review.collect > review.json

Every SQLite file is opened ``mode=ro``. Text goes through ``redact`` because agents quote
what they read. The judgement is left to whoever reads the file (``ops/agent-review.md``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from agent.context_compressor import MAX_ITERATIONS_SUMMARY_REQUEST
from agent.redact import redact_sensitive_text
from hermes_cli.fork_ext.private_files import source_path
from sqlite_support import ExitSafeConnection

REPO_ROOT = Path(__file__).resolve().parent.parent
PAGE = 200  # sessions read at a time
MAX_ERROR_CHARS = 400
JOB_FIELDS = ("name", "enabled", "state", "schedule", "schedule_display", "deliver", "model",
              "provider", "enabled_toolsets", "workdir", "script", "no_agent", "prompt_source",
              "skills", "created_at", "last_run_at", "last_status", "last_error",
              "last_delivery_error", "next_run_at", "paused_reason")
_SECRETS = re.compile(
    r"(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AIza[\w-]{30,}"
    r"|EAA[A-Za-z0-9]{30,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*|\b\d{8,10}:[\w-]{30,}"
    r"|(?i:bearer)\s+[\w.~+/-]{16,})")
_KEYED = re.compile(
    r"(?i)([\w-]*(?:password|passwd|secret|token|api[_-]?key|contraseña)[\w-]*[\"']?\s*[:=]\s*[\"']?)"
    r"([^\s\"',;]{6,})")


def redact(text: str) -> str:
    """Hermes's own redactor first, then the shapes a report must never carry."""
    return _KEYED.sub(r"\1[redacted]", _SECRETS.sub("[redacted]", redact_sensitive_text(text, force=True)))


def _read_only(path: Path) -> Optional[sqlite3.Connection]:
    if not path.is_file():
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10,
                           factory=ExitSafeConnection)
    conn.row_factory = sqlite3.Row
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _parse(stamp: Any) -> Optional[datetime]:
    try:
        value = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def stores(root: Path) -> list[tuple[str, Path]]:
    """``(profile, home)`` of every cron store, the default one first."""
    found = [("default", root)]
    profiles = root / "profiles"
    if profiles.is_dir():
        found += [(p.name, p) for p in sorted(profiles.iterdir())]
    return [(name, home) for name, home in found if (home / "cron" / "jobs.json").is_file()]


def runs(home: Path, job_id: str, since: datetime) -> dict[str, Any]:
    conn = _read_only(home / "cron" / "executions.db")
    if conn is None:
        return {"total": 0}
    with_delivery = "delivery_outcome" in _columns(conn, "executions")
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM executions WHERE job_id = ? ORDER BY claimed_at", (job_id,))]
    conn.close()
    rows = [r for r in rows if (_parse(r["claimed_at"]) or since) >= since]
    seconds = []
    for row in rows:
        start, end = _parse(row["started_at"]), _parse(row["finished_at"])
        if start and end:
            seconds.append(round((end - start).total_seconds()))
    errors = Counter(redact(r["error"])[:MAX_ERROR_CHARS] for r in rows if r["error"])
    return {
        "total": len(rows),
        "status": dict(Counter(r["status"] for r in rows)),
        "delivery": dict(Counter(str(r["delivery_outcome"]) for r in rows)) if with_delivery else {},
        "seconds_max": max(seconds, default=None),
        "seconds_mean": round(sum(seconds) / len(seconds)) if seconds else None,
        "errors": [{"times": n, "error": text} for text, n in errors.most_common(8)],
    }


def job_runs(db: Path, since: datetime) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """``{job: {run: its sessions}}`` of one store, through the storage layer. A run's sessions are
    its own plus every continuation and sub-agent under it. The unified runtime names a run
    ``local-<hash>``; ``cron_run_identity`` says whose it is, from its admission."""
    if not db.is_file():
        return {}
    from persistence.conversation.messages import TranscriptRead, TranscriptView
    from persistence.conversation.sessions import SessionOrder, SessionQuery, SessionWindow
    from persistence.core.identity import SessionId
    from persistence_assembly import open_persistence_reader

    query = SessionQuery(include_children=True, include_hidden=True, include_subagents=True,
                         include_archived=True, project_compression_tips=False, order=SessionOrder.STARTED_AT)
    rows: dict[str, dict[str, Any]] = {}
    job_of: dict[str, str] = {}
    found: dict[str, dict[str, list[dict[str, Any]]]] = {}
    with open_persistence_reader(db) as store:
        offset, in_window = 0, True
        while in_window:
            page = [entry.as_list_row() for entry in
                    store.sessions.list_sessions(query, SessionWindow(limit=PAGE, offset=offset))]
            recent = [row for row in page if (row.get("started_at") or 0) >= since.timestamp()]
            rows.update((str(row["id"]), row) for row in recent)
            in_window = len(recent) == PAGE  # newest first: the first older row ends it
            offset += PAGE
        for sid, row in rows.items():
            if row.get("source") == "cron" and (run := store.sessions.cron_run_identity(SessionId(sid))):
                job_of[sid] = run.cron_job_id
        for sid, row in rows.items():
            first, seen = sid, set()
            while first not in job_of and first in rows and first not in seen:
                seen.add(first)
                first = str(rows[first].get("parent_session_id") or "")
            if first in job_of:
                transcript = store.messages.read_transcript(SessionId(sid), TranscriptRead(view=TranscriptView.ALL))
                facts = {**row, **_message_facts(message.as_wire_row() for message in transcript)}
                found.setdefault(job_of[first], {}).setdefault(first, []).append(facts)
    return found


def _message_facts(messages: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Which tools a session called, which answered with an error, and whether the cap cut it."""
    tools: Counter[str] = Counter()
    failed: Counter[str] = Counter()
    cut = False
    for message in messages:
        text = str(message.get("content") or "")[:300]
        if message.get("role") == "tool":
            # "tool_call" is only a bridge call that never reached a tool: a good one is
            # stored under the real tool's name. All its rows are errors, by construction.
            name = str(message.get("tool_name"))
            tools[name] += 1
            if re.search(r'"success":\s*false|^\{"error"|"error":\s*"[^"]', text):
                failed[name] += 1
        cut = cut or (message.get("role") == "user" and text.startswith(MAX_ITERATIONS_SUMMARY_REQUEST[:300]))
    return {"tools": tools, "failed": failed, "cut": cut}


def usage(job: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Tokens, cost and tools of one job's agent runs (``job_runs``), sub-agents included."""
    if not job:
        return {"runs": 0}
    sessions = [session for run in job.values() for session in run]
    calls = [sum(session.get("api_call_count") or 0 for session in run) for run in job.values()]
    tokens = {key: sum(session.get(key) or 0 for session in sessions)
              for key in ("input_tokens", "output_tokens", "cache_read_tokens")}
    cost = sum(session.get("actual_cost_usd") or session.get("estimated_cost_usd") or 0 for session in sessions)
    tools = sum((session["tools"] for session in sessions), Counter())
    failed = sum((session["failed"] for session in sessions), Counter())
    return {
        "runs": len(job), "cut_at_cap": sum(any(session["cut"] for session in run) for run in job.values()),
        **tokens, "cost_usd": round(cost, 4),
        "models": dict(Counter(str(session.get("model")) for session in sessions)),
        "end_reasons": dict(Counter(str(session.get("end_reason")) for first, run in job.items()
                                    for session in run if session["id"] == first)),
        "api_calls_max": max(calls), "api_calls_mean": round(sum(calls) / len(calls)),
        "tools": dict(tools.most_common(20)), "tool_errors": dict(failed.most_common(10))}


def answers(home: Path, job_id: str, since: datetime, keep: int, chars: int) -> dict[str, Any]:
    folder = home / "cron" / "output" / job_id
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    recent = [f for f in files if f.stat().st_mtime >= since.timestamp()]
    silent, texts = 0, []
    for path in recent:
        body = path.read_text(encoding="utf-8", errors="replace")
        # A failed run has no answer: its last "## Error" stands in, never the prompt above it.
        heading = next((h for h in ("## Response\n\n", "## Error\n\n") if h in body), None)
        text = body.rpartition(heading)[2].strip() if heading else ""
        silent += "[SILENT]" in text[:200]
        texts.append({"file": path.name, "chars": len(text), "text": redact(text)[:chars]})
    return {"archived": len(recent), "silent": silent, "last": texts[-keep:] if keep else []}


def prompt_state(job: dict[str, Any], repo: Path) -> dict[str, Any]:
    live = str(job.get("prompt") or "")
    state: dict[str, Any] = {
        "chars": len(live), "sha": hashlib.sha256(live.strip().encode()).hexdigest()[:12]}
    source = job.get("prompt_source")
    if source:
        path = source_path(str(source), repo)
        if not path.is_file():
            state["drift"] = "source file missing in the image"
        else:
            state["drift"] = path.read_text(encoding="utf-8").strip() != live.strip()
    return state


def collect(root: Path, repo: Path, *, days: int, keep: int, chars: int,
            now: Optional[datetime] = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    since = now - timedelta(days=days)
    report: dict[str, Any] = {"generated_at": now.isoformat(), "days": days, "jobs": [], "problems": []}
    for profile, home in stores(root):
        try:
            data = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report["problems"].append(f"{profile}: jobs.json: {exc}")
            continue
        agent_runs = None
        try:
            agent_runs = job_runs(home / "state.db", since)
        except Exception as exc:  # health: allow BLE001 -- whatever the store raises becomes a line of the report
            report["problems"].append(f"{profile}: state.db: {type(exc).__name__}: {exc}")
        for job in data.get("jobs", []) if isinstance(data, dict) else data:
            entry = {"profile": profile, "id": job.get("id")}
            for key in JOB_FIELDS:
                value = job.get(key)
                if value not in (None, "", []):
                    entry[key] = redact(value) if isinstance(value, str) else value
            try:
                entry["prompt"] = prompt_state(job, repo)
                entry["runs"] = runs(home, job["id"], since)
                entry["usage"] = usage((agent_runs or {}).get(job["id"], {}))
                entry["answers"] = answers(home, job["id"], since, keep, chars)
                if (agent_runs is not None and entry["runs"]["total"] and not entry["usage"]["runs"]
                        and not job.get("no_agent")):
                    report["problems"].append(
                        f"{profile}/{job['id']}: {entry['runs']['total']} runs but no agent session found")
            except (sqlite3.Error, OSError, KeyError) as exc:
                # A store we cannot read is a finding, not an empty month.
                report["problems"].append(f"{profile}/{job.get('id')}: {type(exc).__name__}: {exc}")
            report["jobs"].append(entry)
    return report


def digest(report: dict[str, Any]) -> str:
    """The same facts without the answers, one short block per job, to read or to compare."""
    lines = [f"{report['days']} days to {report['generated_at']}", *("PROBLEM " + p for p in report["problems"])]
    for job in report["jobs"]:
        run, use, said = job.get("runs", {}), job.get("usage", {}), job.get("answers", {})
        lines.append(f"\n## {job['profile']}/{job['id']} {job.get('name')} enabled={job.get('enabled')} "
                     f"{job.get('schedule_display')} -> {job.get('deliver')}")
        lines.append(f"model={job.get('model')} script={job.get('script')} source={job.get('prompt_source')} "
                     f"drift={job.get('prompt', {}).get('drift')} last={job.get('last_run_at')} {job.get('last_status')}")
        lines.append(f"runs={run.get('total')} {run.get('status')} delivery={run.get('delivery')} "
                     f"seconds={run.get('seconds_mean')}/{run.get('seconds_max')} "
                     f"archived={said.get('archived')} silent={said.get('silent')}")
        if use.get("runs"):
            lines.append(f"agent_runs={use['runs']} cut_at_cap={use['cut_at_cap']} cost=${use['cost_usd']} in={use['input_tokens']} "
                         f"cached={use['cache_read_tokens']} out={use['output_tokens']} "
                         f"calls={use['api_calls_mean']}/{use['api_calls_max']} ends={use['end_reasons']} "
                         f"models={use['models']}")
            lines.append(f"tools={use['tools']} errors={use['tool_errors']}")
        lines += [f"ERROR x{e['times']}: {e['error'][:300]}" for e in run.get("errors", [])]
        lines += [f"{key}: {str(job[key])[:300]}" for key in ("last_error", "last_delivery_error") if job.get(key)]
    return "\n".join(lines) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(os.environ.get("HERMES_ROOT", "/opt/data")))
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--answers", type=int, default=4, help="last answers kept per job")
    parser.add_argument("--chars", type=int, default=5000, help="characters kept of each answer")
    parser.add_argument("--digest", action="store_true", help="plain text without the answers")
    args = parser.parse_args(argv)
    report = collect(args.root, args.repo, days=args.days, keep=args.answers, chars=args.chars)
    if args.digest:
        sys.stdout.write(digest(report))
    else:
        json.dump(report, sys.stdout, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
