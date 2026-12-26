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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from agent.redact import redact_sensitive_text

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
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _parse(stamp: Any) -> Optional[datetime]:
    try:
        value = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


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


def usage(databases: list[Path], job_id: str, since: datetime) -> dict[str, Any]:
    """Tokens, cost and tools of the job's agent sessions (``cron_<job_id>_<stamp>``)."""
    total: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    failed: Counter[str] = Counter()
    models: Counter[str] = Counter()
    ends: Counter[str] = Counter()
    calls = []
    for path in databases:
        conn = _read_only(path)
        if conn is None:
            continue
        low, high = f"cron_{job_id}_", f"cron_{job_id}`"  # "`" sorts right after "_"
        for row in conn.execute(
                "SELECT * FROM sessions WHERE id >= ? AND id < ? AND started_at >= ?",
                (low, high, since.timestamp())):
            total["sessions"] += 1
            models[str(row["model"])] += 1
            ends[str(row["end_reason"])] += 1
            calls.append(row["api_call_count"] or 0)
            for key in ("input_tokens", "output_tokens", "cache_read_tokens", "tool_call_count"):
                total[key] += row[key] or 0
            total["cost_microusd"] += round(
                1e6 * (row["actual_cost_usd"] or row["estimated_cost_usd"] or 0))
            for message in conn.execute(
                    "SELECT tool_name, substr(content, 1, 300) AS head FROM messages "
                    "WHERE session_id = ? AND role = 'tool'", (row["id"],)):
                name = str(message["tool_name"])
                tools[name] += 1
                if re.search(r'"success":\s*false|^\{"error"|"error":\s*"[^"]', str(message["head"])):
                    failed[name] += 1
        conn.close()
    if not total["sessions"]:
        return {"sessions": 0}
    micro = total.pop("cost_microusd")
    return {**total, "cost_usd": round(micro / 1e6, 4), "models": dict(models),
            "end_reasons": dict(ends), "api_calls_max": max(calls),
            "tools": dict(tools.most_common(20)), "tool_errors": dict(failed.most_common(10))}


def answers(home: Path, job_id: str, since: datetime, keep: int, chars: int) -> dict[str, Any]:
    folder = home / "cron" / "output" / job_id
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    recent = [f for f in files if f.stat().st_mtime >= since.timestamp()]
    silent, texts = 0, []
    for path in recent:
        body = path.read_text(encoding="utf-8", errors="replace")
        text = body.rpartition("## Response\n\n")[2].strip()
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
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    report: dict[str, Any] = {"generated_at": now.isoformat(), "days": days, "jobs": [], "problems": []}
    for profile, home in stores(root):
        try:
            data = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report["problems"].append(f"{profile}: jobs.json: {exc}")
            continue
        databases = list(dict.fromkeys([home / "state.db", root / "state.db"]))
        for job in data.get("jobs", []) if isinstance(data, dict) else data:
            entry = {"profile": profile, "id": job.get("id")}
            for key in JOB_FIELDS:
                value = job.get(key)
                if value not in (None, "", []):
                    entry[key] = redact(value) if isinstance(value, str) else value
            try:
                entry["prompt"] = prompt_state(job, repo)
                entry["runs"] = runs(home, job["id"], since)
                entry["usage"] = usage(databases, job["id"], since)
                entry["answers"] = answers(home, job["id"], since, keep, chars)
            except (sqlite3.Error, OSError, KeyError) as exc:
                # A store we cannot read is a finding, not an empty month.
                report["problems"].append(f"{profile}/{job.get('id')}: {type(exc).__name__}: {exc}")
            report["jobs"].append(entry)
    return report


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(os.environ.get("HERMES_ROOT", "/opt/data")))
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--answers", type=int, default=4, help="last answers kept per job")
    parser.add_argument("--chars", type=int, default=5000, help="characters kept of each answer")
    args = parser.parse_args(argv)
    json.dump(collect(args.root, args.repo, days=args.days, keep=args.answers, chars=args.chars),
              sys.stdout, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
