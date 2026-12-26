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
from typing import Any, Optional

from agent.context_compressor import MAX_ITERATIONS_SUMMARY_REQUEST
from agent.redact import redact_sensitive_text
from sqlite_support import ExitSafeConnection

REPO_ROOT = Path(__file__).resolve().parent.parent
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


# A run's sessions: its own, plus every continuation and sub-agent under it. The unified runtime
# names a run ``local-<hash>``; only its admission (``cron:<job>:<execution>``) says whose it is.
_RUN_SESSIONS = """
WITH RECURSIVE run(id, first) AS (
    SELECT s.id, s.id FROM sessions s WHERE s.started_at >= :since AND (
        (s.id >= :legacy AND s.id < :legacy_end)
        OR s.id IN (SELECT target_session_id FROM session_admissions WHERE principal_id = 'cron-owner'
                    AND request_id >= :request AND request_id < :request_end))
    UNION SELECT c.id, run.first FROM sessions c JOIN run ON c.parent_session_id = run.id
)
SELECT s.*, run.first AS run_id FROM run JOIN sessions s ON s.id = run.id"""


def usage(path: Path, job_id: str, since: datetime) -> dict[str, Any]:
    """Tokens, cost and tools of the job's agent runs, sub-agents included."""
    conn = _read_only(path)
    if conn is None:
        return {"runs": 0}
    total: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    failed: Counter[str] = Counter()
    models: Counter[str] = Counter()
    ends: Counter[str] = Counter()
    per_run: Counter[str] = Counter()
    cut: set[str] = set()
    rows = conn.execute(_RUN_SESSIONS, {
        "since": since.timestamp(), "legacy": f"cron_{job_id}_", "legacy_end": f"cron_{job_id}`",
        "request": f"cron:{job_id}:", "request_end": f"cron:{job_id};"}).fetchall()
    for row in rows:
        if row["id"] == row["run_id"]:
            ends[str(row["end_reason"])] += 1
        models[str(row["model"])] += 1
        per_run[row["run_id"]] += row["api_call_count"] or 0
        for key in ("input_tokens", "output_tokens", "cache_read_tokens"):
            total[key] += row[key] or 0
        total["cost_microusd"] += round(1e6 * (row["actual_cost_usd"] or row["estimated_cost_usd"] or 0))
        for message in conn.execute(
                "SELECT tool_name, substr(content, 1, 300) AS head FROM messages "
                "WHERE session_id = ? AND role = 'tool'", (row["id"],)):
            # "tool_call" is only a bridge call that never reached a tool: a good one is
            # stored under the real tool's name. All its rows are errors, by construction.
            name = str(message["tool_name"])
            tools[name] += 1
            if re.search(r'"success":\s*false|^\{"error"|"error":\s*"[^"]', str(message["head"])):
                failed[name] += 1
        if conn.execute("SELECT 1 FROM messages WHERE session_id = ? AND role = 'user' "
                        "AND substr(content, 1, ?) = ? LIMIT 1",
                        (row["id"], len(MAX_ITERATIONS_SUMMARY_REQUEST), MAX_ITERATIONS_SUMMARY_REQUEST)).fetchone():
            cut.add(row["run_id"])
    conn.close()
    if not rows:
        return {"runs": 0}
    micro = total.pop("cost_microusd")
    return {"runs": len(per_run), "cut_at_cap": len(cut), **total, "cost_usd": round(micro / 1e6, 4), "models": dict(models),
            "end_reasons": dict(ends), "api_calls_max": max(per_run.values()),
            "api_calls_mean": round(sum(per_run.values()) / len(per_run)),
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
        path = repo / str(source)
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
        for job in data.get("jobs", []) if isinstance(data, dict) else data:
            entry = {"profile": profile, "id": job.get("id")}
            for key in JOB_FIELDS:
                value = job.get(key)
                if value not in (None, "", []):
                    entry[key] = redact(value) if isinstance(value, str) else value
            try:
                entry["prompt"] = prompt_state(job, repo)
                entry["runs"] = runs(home, job["id"], since)
                entry["usage"] = usage(home / "state.db", job["id"], since)
                entry["answers"] = answers(home, job["id"], since, keep, chars)
                if entry["runs"]["total"] and not entry["usage"]["runs"] and not job.get("no_agent"):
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
