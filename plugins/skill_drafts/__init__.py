"""Check a skill draft when it is saved, not weeks later when a person approves it.

With ``skills.write_approval`` on, every ``skill_manage`` call is staged unchecked under
``<HERMES_HOME>/pending/skills`` and validated only on approval. In the December 2026 reviews
95 of 157 drafts could not be installed (description over the index limit, text to replace not in
the file, skill that does not exist), and many repeated a draft that was already waiting,
because the background reviewer is never told what waits.

Two plugin seams, so no upstream file is patched:

- the ``tool_execution`` middleware runs the draft's operations in memory (``draft_check``) and
  answers for the tool when approval would refuse them or they repeat a waiting draft, with the
  reason, while the agent can still fix it. Not ``pre_tool_call``: a cron run whose every tool
  call a hook blocked counts as failed, and that hook refuses the call when it times out.
- ``transform_tool_result`` lists the waiting drafts in what the background reviewer reads
  (``skills_list``, ``skill_view``), and in the answer to a draft that was just saved. Only the
  reviewer sees their text: a working agent that loads a skill must not get unapproved
  instructions with it.

Neither acts with the approval gate off. Approving replays the draft without going through them, so nothing here can stop an approval. A failure of the checker lets the draft be saved
as before.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

TOOL = "skill_manage"
REVIEWER_READS = ("skills_list", "skill_view")
MAX_LISTED = 12
PREVIEW_CHARS = 240
NOTE = ("Drafts already saved and waiting for a person's approval. They are NOT in force: do not "
        "follow them, and do not save the same lesson again.")


def _gate_on() -> bool:
    from approval import write_approval as wa

    return wa.write_approval_enabled(wa.SKILLS)


def _refusal(args: dict[str, Any]) -> Optional[str]:
    """The tool result that turns a draft down, or None to let it be saved."""
    try:
        if not _gate_on():
            return None
        from approval import write_approval as wa
        from . import draft_check

        problem = draft_check.check(args, wa.list_pending(wa.SKILLS))
    except Exception:
        logger.exception("skill draft check failed; the draft is saved unchecked")
        return None
    if problem is None:
        return None
    logger.info("skill draft refused: %s", problem)
    return json.dumps({"success": False, "error": f"Draft not saved. {problem}"}, ensure_ascii=False)


def skill_draft_middleware(tool_name: str = "", args: Optional[dict] = None,
                           next_call: Optional[Callable] = None, **_: Any) -> Any:
    if tool_name == TOOL and isinstance(args, dict) and (refusal := _refusal(args)):
        return refusal
    return next_call() if next_call is not None else None


def waiting_drafts(names: Optional[set[str]], *, with_text: bool, skip_id: str = "") -> list[dict[str, str]]:
    """The newest waiting drafts that touch ``names`` (every skill when None), newest first."""
    from approval import write_approval as wa
    from . import draft_check

    listed = []
    for record in reversed(wa.list_pending(wa.SKILLS)):
        operations = draft_check.operations_of(record.get("payload"))
        skills = {draft_check.bare_name(op["name"]) for op in operations}
        if record["id"] == skip_id or (names is not None and not skills & names):
            continue
        entry = {"id": record["id"], "skills": ", ".join(sorted(skills)), "summary": str(record.get("summary", ""))}
        if with_text:
            text = " ".join(" ".join(draft_check.new_text(op) for op in operations).split())
            entry["text"] = text[:PREVIEW_CHARS] + ("…" if len(text) > PREVIEW_CHARS else "")
        listed.append(entry)
        if len(listed) == MAX_LISTED:
            break
    return listed


def _on_transform_tool_result(tool_name: str = "", args: Optional[dict] = None, result: Any = None,
                              **_: Any) -> Optional[str]:
    if tool_name != TOOL and tool_name not in REVIEWER_READS:
        return None
    if not isinstance(result, str):
        return None
    from tools.skill_provenance import is_background_review

    reviewing = is_background_review()
    if (tool_name in REVIEWER_READS and not reviewing) or not _gate_on():
        return None
    try:
        data = json.loads(result)
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get("success"):
        return None
    from . import draft_check

    args = args if isinstance(args, dict) else {}
    if tool_name == TOOL:
        if not data.get("staged"):
            return None
        names: Optional[set[str]] = {draft_check.bare_name(op["name"]) for op in draft_check.operations_of(args)}
    elif tool_name == "skill_view":
        names = {draft_check.bare_name(str(args.get("name") or ""))}
    else:
        names = None
    drafts = waiting_drafts(names, with_text=reviewing, skip_id=str(data.get("pending_id") or ""))
    if not drafts:
        return None
    # First, so a long skill_view cannot push it past where a big result is cut.
    return json.dumps({"waiting_drafts": {"note": NOTE, "drafts": drafts}, **data}, ensure_ascii=False)


def register(ctx) -> None:
    ctx.register_middleware("tool_execution", skill_draft_middleware)
    ctx.register_hook("transform_tool_result", _on_transform_tool_result)
