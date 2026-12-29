"""What our cookie-free visit counter gives for one day, whichever site counted it (fork-owned).

biglobster.top reports it (``visits.py``) and a customer's site is asked for it (``sources.visits``):

    {"visits": 3, "pageviews": 8, "sources": {"google": 2, "direct": 1}, "devices": {"mobile": 3}, "pages": {"/": 5}}

Everything is a sum of the whole day: none of it says what one visitor did. The last three came later
(2026-12-29), so a day without them is a day nobody counted that, never a 0.
"""

from __future__ import annotations

from typing import Any, NamedTuple

TOTALS = ("visits", "pageviews")
SOURCES = ("google", "search", "ai", "social", "mail", "web", "direct")
DEVICES = ("mobile", "desktop")
MAX_PAGES = 1000
MAX_PATH = 300


class Day(NamedTuple):
    series: dict[str, int]
    pages: dict[str, list[int]]


def _count(value: Any) -> int:
    if type(value) is not int or not 0 <= value < 10**7:
        raise ValueError("count")
    return value


def read_day(counts: Any) -> Day:
    """``ValueError``, ``KeyError`` or ``TypeError`` when any of it is not what the counter sends."""
    series = {name: _count(counts[name]) for name in TOTALS}
    for key, prefix, names in (("sources", "from", SOURCES), ("devices", "device", DEVICES)):
        if (given := counts.get(key)) is not None:
            series |= {f"{prefix}_{name}": _count(given.get(name, 0)) for name in names}
    pages = counts.get("pages") or {}
    if len(pages) > MAX_PAGES or any(not path.startswith("/") or len(path) > MAX_PATH for path in pages):
        raise ValueError("pages")
    return Day(series, {path: [_count(times)] for path, times in pages.items()})
