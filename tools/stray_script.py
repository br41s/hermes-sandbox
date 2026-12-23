"""Letters of another alphabet a model slipped into its text (fork-owned).

On 2026-12-22 the Off-Site GEO Scout e-mailed «si quien公共 responde no es…» inside an otherwise
Spanish message. Multilingual models do this now and then, and a rental's text goes out with
nobody reading it first, so the tools that deliver it check here, before anything is sent or saved:
``geo_scout`` (the weekly e-mail), ``bl_site_publish`` (articles and page texts, bl-site and
WordPress) and ``bl_site_product`` (product sheets). The agent gets a refusal quoting the passage
and calls again. Nothing is deleted for it: dropping the characters can leave a broken sentence.

Not flagged: a text mostly in that alphabet (a site or forum in Russian or Japanese), anything the
customer's own material already says (``known``: a restaurant's «寿司»), addresses, and Greek,
which Spanish and English texts use for units and formulas (Ω, µ, π).
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

# Cyrillic to the last Indic and South-East Asian blocks, CJK, kana, Hangul, Arabic forms and the
# full-width forms (，). The gaps leave out Latin extensions, symbols (㎡) and emoji.
_FOREIGN = re.compile(
    "[\u0400-\u1cff\u2de0-\u2dff\u2e80-\u2fdf\u3001-\u31ff\u3400-\u4dbf\u4e00-\ua6ff\ua840-\uab2f"
    "\uabc0-\ud7ff\uf900-\ufaff\ufb1d-\ufdff\ufe70-\ufefc\uff01-\uffdc\U00020000-\U0003ffff]+"
)
_ADDRESS = re.compile(r"\]\([^)]*\)|https?://[^\s<>\"']+")
_CONTEXT = 25


def _mostly_foreign(text: str) -> bool:
    letters = sum(char.isalpha() for char in text)
    foreign = sum(char.isalpha() for run in _FOREIGN.findall(text) for char in run)
    return foreign * 2 > letters


def passages(text: Optional[str], known: str = "", *, any_share: bool = False) -> list[str]:
    """Each stray run with the words around it; empty when the text is clean.

    ``any_share`` also flags a text written wholly in another alphabet, for a field whose
    language is known to use the Latin one.
    """
    text = _ADDRESS.sub(" ", text or "")
    if not any_share and _mostly_foreign(text):
        return []
    return [" ".join(text[max(0, m.start() - _CONTEXT):m.end() + _CONTEXT].split())
            for m in _FOREIGN.finditer(text) if m.group() not in known]


def refusal(found: Iterable[str]) -> str:
    """What the agent reads: where the characters are and what to do."""
    quoted = "; ".join(f"«{passage}»" for passage in list(found)[:5])
    return (f"characters of another alphabet slipped into the text: {quoted}. Nothing was sent or "
            "saved. Rewrite those passages in the text's own language (a genuine foreign name goes in "
            "Latin letters), check the rest reads naturally, and call again.")
