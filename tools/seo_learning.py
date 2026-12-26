"""Did an on-site SEO change work? Decided by code, never by the agent that made it (fork-owned).

Until 2026-12-26 BigLobster's SEO agent graded itself: it compared one page's figure before and
after with a ±5 % threshold, no comparison group and no minimum of data. Of 315 changes it called
17 successful, and all 17 had a "before" of zero or none, mostly posts that had just been
published. Nothing it concluded ever changed what it did next.

The rules here:

* a change is judged once, when ``WINDOW_DAYS`` whole days have passed on each side of it;
* the page is compared with the **rest of the same site** over the same days, so a Google update,
  Christmas or a site-wide fall is not credited to (or blamed on) the change;
* too few impressions is an answer of its own (``SIN_DATOS``), and it teaches nothing;
* the difference has to be bigger than chance (``Z_MIN``) and big enough to matter
  (``MIN_EFFECT``). With a handful of impressions neither can happen.

It is still an observation, not an experiment: pages are not picked at random. That is why one
result never decides anything and :func:`paused` asks for several of the same kind.

Used by ``onsite-seo/seo_brief.py`` (biglobster.top) and ``maintenance/search_console_watch.py``
(rentals). Importing it registers no tool.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from math import sqrt

WINDOW_DAYS = 28
LAG_DAYS = 3  # Search Console has not finished counting the last three days
MIN_BEFORE = 10  # a page Google hardly showed has no "before" to improve on
MIN_PAGE = 30  # impressions of the page, both windows together
MIN_REST = 30  # impressions of the rest of the site, in each window
Z_MIN = 2.0
MIN_EFFECT = 0.2

MEJORA, EMPEORA, NEUTRAL, SIN_DATOS = "mejora", "empeora", "neutral", "sin_datos"

# A kind of change stops being proposed after this many measured results, when it hurt at least
# twice and more often than it helped.
PAUSE_AFTER = 4
PAUSE_HARM = 2

Series = Mapping[date, int]


def ready(changed: date, today: date) -> bool:
    """Whether the days after ``changed`` are all counted, so it can be judged for good."""
    return changed + timedelta(days=WINDOW_DAYS) <= today - timedelta(days=LAG_DAYS)


def _windows(series: Series, changed: date) -> tuple[int, int]:
    """Impressions in the ``WINDOW_DAYS`` before and after ``changed``; that day is in neither."""
    before = sum(series.get(changed - timedelta(days=n), 0) for n in range(1, WINDOW_DAYS + 1))
    after = sum(series.get(changed + timedelta(days=n), 0) for n in range(1, WINDOW_DAYS + 1))
    return before, after


def judge(page: Series, site: Series, changed: date) -> dict:
    """The verdict on one page's change. ``site`` is the whole site, the page included."""
    before, after = _windows(page, changed)
    site_before, site_after = _windows(site, changed)
    rest_before, rest_after = max(0, site_before - before), max(0, site_after - after)
    found = {"antes": before, "despues": after, "resto_antes": rest_before, "resto_despues": rest_after}
    if before < MIN_BEFORE or before + after < MIN_PAGE or min(rest_before, rest_after) < MIN_REST:
        return {**found, "resultado": SIN_DATOS}
    # If the change did nothing, the page keeps its share: its impressions split between the two
    # windows as the rest of the site's do.
    share = rest_after / (rest_before + rest_after)
    total = before + after
    z = (after - total * share) / sqrt(total * share * (1 - share))
    effect = (after / before) / (rest_after / rest_before) - 1
    found["efecto"] = round(effect, 2)
    if abs(z) < Z_MIN or abs(effect) < MIN_EFFECT:
        return {**found, "resultado": NEUTRAL}
    return {**found, "resultado": MEJORA if effect > 0 else EMPEORA}


def tally(changes: Iterable[Mapping]) -> dict[str, dict[str, int]]:
    """``{kind: {resultado: how many}}`` of the changes already judged."""
    out: dict[str, dict[str, int]] = {}
    for change in changes:
        result = change.get("resultado")
        if result:
            counts = out.setdefault(str(change.get("tipo")), {MEJORA: 0, EMPEORA: 0, NEUTRAL: 0, SIN_DATOS: 0})
            counts[result] = counts.get(result, 0) + 1
    return out


def paused(counts: Mapping[str, int]) -> bool:
    """Whether this kind of change has hurt often enough to stop proposing it."""
    measured = sum(counts.get(name, 0) for name in (MEJORA, EMPEORA, NEUTRAL))
    return (measured >= PAUSE_AFTER and counts.get(EMPEORA, 0) >= PAUSE_HARM
            and counts.get(EMPEORA, 0) > counts.get(MEJORA, 0))
