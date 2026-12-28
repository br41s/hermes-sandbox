"""fork (#211): "write smaller" retries for a tool call whose arguments were cut off mid-JSON.

Upstream refuses a truncated call on the first occurrence and ends the turn. That left no
recovery at all: a cron agent that wrote one oversized file simply died (BigLobster gap-hunter,
four runs lost to a single ~65K-token call). The ``finish_reason == "length"`` path retries with
a bigger output budget, but here the router has rewritten finish_reason (OpenRouter reports
"tool_calls"/"error"), so the cap is usually the model's own ceiling and there is no larger
budget to ask for. The only real recovery is a SMALLER write, so ask for one, twice, before
upstream's refusal runs.

Called from ``agent/turn_tool_validation.py`` (``_recover_invalid_json_args`` and the clean-turn
reset); lived inline there until the v1.1.2 merge, when upstream moved that block into a helper.
"""

from __future__ import annotations

from typing import Any

_MAX_RETRIES = 2

TRUNCATED_TOOL_ARGS_NUDGE = (
    "[System: Your previous tool call was cut off mid-argument because it hit "
    "the maximum output length, so it was discarded and never executed. Do "
    "NOT retry it with the same large payload — it will be cut off again. "
    "Write the content in several smaller tool calls instead (create the file "
    "with the first chunk, then append the rest), keeping each call's "
    "arguments under ~8K tokens.]"
)


def _retries(agent: Any) -> int:
    try:
        return agent._truncated_tool_args_retries
    except AttributeError:  # no truncation in this agent's life yet
        return 0


def reset(agent: Any) -> None:
    """A clean turn: a later oversized write gets its own full retry budget."""
    agent._truncated_tool_args_retries = 0


def ask_for_smaller_writes(agent: Any, messages: list[dict[str, Any]], tool_names: list[str]) -> bool:
    """True when a retry was queued (the caller re-issues the API call). False once the retries
    are spent: the counter is reset and the synthetic nudges are dropped, so upstream's refusal
    closes a transcript that reads tool -> assistant."""
    from agent.message_metadata import append_message

    retries = _retries(agent)
    if retries < _MAX_RETRIES:
        agent._truncated_tool_args_retries = retries + 1
        agent._invalid_json_retries = 0
        agent._buffer_vprint(
            f"⚠️  Tool call ({', '.join(sorted(set(tool_names)))}) truncated at the output "
            f"limit — asking for smaller writes ({agent._truncated_tool_args_retries}/{_MAX_RETRIES})..."
        )
        # Deliberately NOT the broken assistant message: its arguments ARE the
        # oversized payload, and would re-send (and re-prime) it on every call.
        append_message(messages, {"role": "user", "content": TRUNCATED_TOOL_ARGS_NUDGE})
        return True
    reset(agent)
    # Role-alternation repair may merge the nudges into one user turn; drop them all.
    while (
        messages
        and messages[-1].get("role") == "user"
        and isinstance(messages[-1].get("content"), str)
        and TRUNCATED_TOOL_ARGS_NUDGE in messages[-1]["content"]
        and not messages[-1]["content"].replace(TRUNCATED_TOOL_ARGS_NUDGE, "").strip()
    ):
        messages.pop()
    return False
