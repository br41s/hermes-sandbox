"""The strict sanitiser for an infographic's inline SVG or HTML table (fork-owned).

``render_markdown`` in ``wordpress.py`` escapes every raw tag, on purpose: an administrator's
Application Password can publish unfiltered HTML, so Hermes is the only filter between a
prompt-injected agent and a script on the customer's WordPress. The Infographic Engineer has
to put real markup on the page, so this is the other door through that boundary, and it is
as narrow as the drawing rules allow.

Nothing the agent wrote is passed through. The markup is parsed and a NEW document is written
from an allowlist: the elements the validator (``infographic/validate_infographic.py``) and
bl-site's own sanitizer allow (``svg g title desc path rect circle ellipse line polyline
polygon text tspan``), each attribute checked against a pattern for its kind, every text node
and attribute value re-escaped. So:

* no ``<script>``, ``<style>``, ``<foreignObject>``, ``<image>``, ``<use>``, ``<a>`` or any
  other element outside the list, and none of their content;
* no event handler (``on*``), no ``href`` or ``xlink:href`` at all (no allowed element needs
  one, so neither an external URL nor a ``data:`` one can be smuggled in), no ``style``
  attribute (it is where a CSS ``url()`` would live);
* paint is a literal colour, never ``url(...)`` or ``var(...)``;
* character references are decoded BEFORE any check (``&#106;avascript:`` is checked as
  ``javascript:``), and a DOCTYPE, entity declaration or CDATA section is dropped.

Everything removed is reported. The caller refuses a figure with anything removed rather than
publish a silently different drawing: an agent that wrote ``onload=`` should hear about it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from typing import Callable, Optional

SVG_NS = "http://www.w3.org/2000/svg"

# Containers keep their children; leaves are always written self-closed.
SVG_CONTAINERS = frozenset({"svg", "g", "text", "tspan", "title", "desc"})
SVG_LEAVES = frozenset({"path", "rect", "circle", "ellipse", "line", "polyline", "polygon"})
TEXT_ELEMENTS = frozenset({"text", "tspan", "title", "desc"})

TABLE_CONTAINERS = frozenset({"table", "caption", "thead", "tbody", "tfoot", "tr", "th", "td",
                              "strong", "em", "b", "i", "sup", "sub", "code"})
TABLE_LEAVES = frozenset({"br"})
# HTML void elements: a start tag that never gets an end tag, so it must not open a skip.
_HTML_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
                        "meta", "param", "source", "track", "wbr"})

# HTMLParser lower-cases attribute names; SVG needs these back in their real case.
_CAMEL = {"viewbox": "viewBox", "preserveaspectratio": "preserveAspectRatio",
          "textlength": "textLength", "lengthadjust": "lengthAdjust"}

_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_LEN = re.compile(rf"^\s*{_NUM}(?:px|em|%)?\s*$")
_NUM_LIST = re.compile(r"^[\d\s,.eE+\-]*$")
_PATH = re.compile(r"^[MmLlHhVvCcSsQqTtAaZz\d\s,.eE+\-]*$")
_TRANSFORM = re.compile(r"^(?:\s*(?:translate|scale|rotate|matrix|skewX|skewY)\([\d\s,.eE+\-]*\)\s*,?)*\s*$")
_PAINT = re.compile(r"^\s*(?:none|currentColor|transparent|#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}"
                    r"|rgba?\(\s*[\d.%\s,]+\))\s*$")
_KEYWORD = re.compile(r"^[a-zA-Z0-9\- ]{1,40}$")
_FONT_FAMILY = re.compile(r"^[A-Za-z0-9 ,'\"\-]{1,100}$")
_IDS = re.compile(r"^[A-Za-z][\w\-]{0,63}(?: [A-Za-z][\w\-]{0,63}){0,7}$")
_CLASSES = re.compile(r"^[A-Za-z0-9_\- ]{0,200}$")
_TEXT = re.compile(r"^[^<>]{0,300}$")  # decoded free text; re-escaped on output

_GEOMETRY = ("x", "y", "width", "height", "rx", "ry", "cx", "cy", "r", "x1", "y1", "x2", "y2",
             "font-size", "stroke-width", "stroke-miterlimit", "letter-spacing", "word-spacing",
             "opacity", "fill-opacity", "stroke-opacity", "textlength", "stroke-dashoffset")
_KEYWORDS = ("text-anchor", "dominant-baseline", "alignment-baseline", "font-weight", "font-style",
             "text-decoration", "stroke-linecap", "stroke-linejoin", "fill-rule", "clip-rule",
             "vector-effect", "lengthadjust", "preserveaspectratio")

_CHECKS: dict[str, Callable[[str], bool]] = {
    **{name: _LEN.match for name in _GEOMETRY},
    **{name: _KEYWORD.match for name in _KEYWORDS},
    "dx": _NUM_LIST.match, "dy": _NUM_LIST.match, "points": _NUM_LIST.match,
    "stroke-dasharray": _NUM_LIST.match, "viewbox": _NUM_LIST.match,
    "d": _PATH.match, "transform": _TRANSFORM.match,
    "fill": _PAINT.match, "stroke": _PAINT.match,
    "font-family": _FONT_FAMILY.match,
    "id": _IDS.match, "class": _CLASSES.match,
    "aria-labelledby": _IDS.match, "aria-describedby": _IDS.match, "aria-label": _TEXT.match,
    "aria-hidden": lambda v: v in ("true", "false"),
    "role": lambda v: v in ("img", "presentation", "group", "list", "listitem"),
}
_SVG_ATTRS = frozenset(_CHECKS)

_TABLE_CHECKS: dict[str, Callable[[str], bool]] = {
    "scope": lambda v: v in ("row", "col", "rowgroup", "colgroup"),
    "colspan": re.compile(r"^[1-9]\d?$").match,
    "rowspan": re.compile(r"^[1-9]\d?$").match,
}


@dataclass
class Sanitized:
    """The rebuilt markup, and what was dropped to get it (empty when nothing was)."""

    markup: str
    removed: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.removed and bool(self.markup)


@dataclass(frozen=True)
class _Grammar:
    root: str
    containers: frozenset
    leaves: frozenset
    checks: dict
    xmlns: bool


_SVG = _Grammar("svg", SVG_CONTAINERS, SVG_LEAVES, _CHECKS, True)
_TABLE = _Grammar("table", TABLE_CONTAINERS, TABLE_LEAVES, _TABLE_CHECKS, False)


class _Rebuilder(HTMLParser):
    """Writes a fresh document from the allowed part of what it is fed."""

    def __init__(self, grammar: _Grammar):
        super().__init__(convert_charrefs=True)
        self.g = grammar
        self.out: list[str] = []
        self.removed: list[str] = []
        self.open: list[str] = []
        self.skip: Optional[tuple[str, int]] = None  # (element being dropped, nesting depth)
        self.done = False  # the root element has closed

    # ── helpers ────────────────────────────────────────────────────────────

    def _drop(self, what: str) -> None:
        if what not in self.removed:
            self.removed.append(what)

    def _attrs(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> str:
        kept: list[str] = []
        for name, value in attrs:
            if name.startswith("on"):
                self._drop(f"event handler {name}= on <{tag}>")
                continue
            if name == "xmlns" and self.g.xmlns and tag == "svg" and value == SVG_NS:
                continue  # written back below, always the SVG namespace and nothing else
            check = self.g.checks.get(name)
            if check is None:
                self._drop(f"attribute {name}= on <{tag}>")
                continue
            if value is None or not check(value):
                self._drop(f"attribute {name}={(value or '')[:40]!r} on <{tag}>")
                continue
            kept.append(f' {_CAMEL.get(name, name)}="{escape(value, quote=True)}"')
        if self.g.xmlns and tag == "svg":
            kept.insert(0, f' xmlns="{SVG_NS}"')
        return "".join(kept)

    def _allowed(self, tag: str) -> bool:
        if self.done:
            return False
        if not self.open:
            return tag == self.g.root
        return tag != self.g.root and (tag in self.g.containers or tag in self.g.leaves)

    # ── parser callbacks ───────────────────────────────────────────────────

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if self.skip:
            if tag == self.skip[0]:
                self.skip = (tag, self.skip[1] + 1)
            return
        if not self._allowed(tag):
            self._drop(f"<{tag}>")
            if tag not in _HTML_VOID and tag not in self.g.leaves:
                self.skip = (tag, 1)
            return
        if tag in self.g.leaves:
            self.out.append(f"<{tag}{self._attrs(tag, attrs)}/>")
            return
        self.out.append(f"<{tag}{self._attrs(tag, attrs)}>")
        self.open.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if self.skip:
            return
        if not self._allowed(tag):
            self._drop(f"<{tag}>")
            return
        if tag in self.g.leaves:
            self.out.append(f"<{tag}{self._attrs(tag, attrs)}/>")
        else:
            self.out.append(f"<{tag}{self._attrs(tag, attrs)}></{tag}>")
            if tag == self.g.root:
                self.done = True

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            name, depth = self.skip
            if tag == name:
                self.skip = (name, depth - 1) if depth > 1 else None
            return
        if tag not in self.open:
            return  # a stray close, or the end of a leaf already written self-closed
        while self.open:
            closing = self.open.pop()
            self.out.append(f"</{closing}>")
            if closing == tag:
                break
        if not self.open:
            self.done = True

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        if not self.open:
            if data.strip():
                self._drop("text outside the root element")
            return
        if self.g.xmlns and self.open[-1] not in TEXT_ELEMENTS:
            if data.strip():
                self._drop(f"text directly inside <{self.open[-1]}>")
            return
        self.out.append(escape(data, quote=False))

    def handle_comment(self, data: str) -> None:
        pass  # dropped: harmless once nothing is passed through, and never needed

    def handle_decl(self, decl: str) -> None:
        self._drop(f"<!{decl.split()[0] if decl.split() else ''}> declaration")

    def unknown_decl(self, data: str) -> None:
        self._drop("<![...]> section")

    def handle_pi(self, data: str) -> None:
        if not data.lower().startswith("xml "):
            self._drop("processing instruction")

    def finish(self) -> str:
        self.close()
        if self.skip:
            self._drop(f"unclosed <{self.skip[0]}>")
        while self.open:
            self.out.append(f"</{self.open.pop()}>")
        return "".join(self.out)


def _sanitize(markup: str, grammar: _Grammar) -> Sanitized:
    rebuilder = _Rebuilder(grammar)
    rebuilder.feed(markup or "")
    rebuilt = rebuilder.finish()
    removed = list(rebuilder.removed)
    if not rebuilt.startswith(f"<{grammar.root}"):
        removed.append(f"no <{grammar.root}> element")
        rebuilt = ""
    return Sanitized(rebuilt, removed)


def sanitize_svg(markup: str) -> Sanitized:
    """One ``<svg>`` rebuilt from the allowlist; ``removed`` lists everything dropped."""
    return _sanitize(markup, _SVG)


def sanitize_table(markup: str) -> Sanitized:
    """One ``<table>`` rebuilt from the allowlist (cells, headers, simple inline emphasis)."""
    return _sanitize(markup, _TABLE)
