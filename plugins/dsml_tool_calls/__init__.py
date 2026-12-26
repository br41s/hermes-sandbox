"""Give a tool call that DeepSeek wrote as text back to the agent as a tool call.

DeepSeek serializes its calls as DSML (``<｜DSML｜ calls><｜DSML｜ invoke name="…">…``) and the
provider parses that into ``tool_calls``. When the JSON inside is broken (a missing ``]``, a call
with no name: all 7 leaks saved between 2026-10-27 and 2026-12-26) the provider gives up and
returns the markup as the answer. Hermes took it for the end of the turn, so the article was never
published or the correction never written, and the run was lost with its cost.

This ``llm_execution`` middleware reads the markup, whose tags were complete in every case, and
puts the calls in the response. It repairs nothing: a value that is not JSON stays the string the
model wrote, so the tool answers with its own error and the model, still in its turn, writes the
call again. Nothing runs that the model could not have called itself, through the same checks.

It only acts when the answer has no tool call, was not cut short, ends with the closing tag and
names tools of that request. Anything else is left as it was, and cron still marks the run as
failed (``cron/scheduler.py`` ``_DSML_LEAK_RE``).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from types import SimpleNamespace
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# "calls", "tool_calls" and "function_calls" have all been seen as the outer tag.
_BLOCK = re.compile(r"<｜DSML｜\s*(\w*calls)\s*>(.*)</｜DSML｜\s*\1\s*>\s*\Z", re.DOTALL)
_INVOKE = re.compile(
    r"""\s*<｜DSML｜\s*invoke\s+name\s*=\s*"([^"]+)"\s*>(.*?)</｜DSML｜\s*invoke\s*>\s*""", re.DOTALL)
_PARAMETER = re.compile(
    r"""\s*<｜DSML｜\s*parameter\s+name\s*=\s*"([^"]+)"(?:\s+string\s*=\s*"(true|false)")?\s*>"""
    r"""(.*?)</｜DSML｜\s*parameter\s*>\s*""", re.DOTALL)


def _read_all(pattern: re.Pattern[str], text: str) -> Optional[list[re.Match[str]]]:
    """Consecutive matches that cover ``text`` to its end, or None."""
    found, position = [], 0
    while position < len(text):
        match = pattern.match(text, position)
        if match is None:
            return None
        found.append(match)
        position = match.end()
    return found


def _value(raw: str, is_string: Optional[str]) -> Any:
    if is_string == "true":
        return raw
    try:
        return json.loads(raw, strict=False)
    except ValueError:
        return raw


def parse(text: str, tool_names: set[str]) -> Optional[tuple[str, list[tuple[str, dict[str, Any]]]]]:
    """``(text before the markup, [(tool, arguments), …])``, or None when it is not a leaked call."""
    block = _BLOCK.search(text)
    if block is None:
        return None
    calls = []
    for invoke in _read_all(_INVOKE, block.group(2).strip()) or []:
        parameters = _read_all(_PARAMETER, invoke.group(2).strip())
        if parameters is None or invoke.group(1) not in tool_names:
            return None
        calls.append((invoke.group(1), {p.group(1): _value(p.group(3), p.group(2)) for p in parameters}))
    return (text[:block.start()].rstrip(), calls) if calls else None


def _tool_names(request: Any) -> set[str]:
    tools = request.get("tools") if isinstance(request, dict) else None
    functions = [tool.get("function") for tool in tools or [] if isinstance(tool, dict)]
    return {str(f.get("name")) for f in functions if isinstance(f, dict)}


def recover(response: Any, request: Any) -> bool:
    """Put leaked calls in ``response`` (a chat completion). True when it did."""
    choices = getattr(response, "choices", None)
    choice = choices[0] if isinstance(choices, (list, tuple)) and choices else None
    message = getattr(choice, "message", None)
    content = getattr(message, "content", None)
    if (not isinstance(content, str) or "<｜DSML｜" not in content
            or getattr(message, "tool_calls", None)
            or getattr(choice, "finish_reason", None) not in ("stop", "tool_calls")):
        return False
    parsed = parse(content, _tool_names(request))
    if parsed is None:
        logger.warning("The model wrote a tool call as text and it could not be read back")
        return False
    before, calls = parsed
    message.tool_calls = [SimpleNamespace(
        id=f"call_{uuid.uuid4().hex[:24]}", type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(arguments, ensure_ascii=False)))
        for name, arguments in calls]
    message.content = before or None
    choice.finish_reason = "tool_calls"
    logger.warning("The model wrote %d tool call(s) as text; handed back to the agent as calls: %s",
                   len(calls), ", ".join(name for name, _arguments in calls))
    return True


def dsml_tool_calls_middleware(request: Any = None, next_call: Optional[Callable[..., Any]] = None,
                               **_context: Any) -> Any:
    response = next_call()
    try:
        recover(response, request)
    except Exception:  # the provider already answered: never lose that answer
        logger.exception("Could not read a tool call written as text")
    return response


def register(ctx) -> None:
    ctx.register_middleware("llm_execution", dsml_tool_calls_middleware)
