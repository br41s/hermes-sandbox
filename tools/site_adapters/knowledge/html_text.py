"""Text out of a site's rendered HTML: FAQ blocks and the facts it states (fork-owned).

Read from what the site publishes, never inferred. A question and answer count as FAQ only in
a block made for them:

* the core Details block (``<details><summary>question</summary>answer</details>``);
* Yoast's FAQ block (``schema-faq-question`` / ``schema-faq-answer``);
* Rank Math's FAQ block (``rank-math-question`` / ``rank-math-answer``).

``stated_facts`` reads the site's own structured data (JSON-LD ``LocalBusiness`` and its
subtypes, ``Organization``…): phone, email, address, opening hours, payment accepted. Hours or payment
terms the site does not state there are never filled in; the page text still carries whatever
the site wrote in prose.
"""

from __future__ import annotations

import json
from html.parser import HTMLParser
from typing import Any, Iterator

_Q_CLASSES = frozenset({"schema-faq-question", "rank-math-question"})
_A_CLASSES = frozenset({"schema-faq-answer", "rank-math-answer"})
_VOID = frozenset({"br", "img", "hr", "input", "meta", "link", "source", "wbr", "area", "col",
                   "embed", "param", "track"})
_MAX_FIELD = 1500
_MAX_FACTS = 12
_MAX_FACT_CHARS = 200
_DETAILS = "details"


def _squash(parts: list[str], limit: int = _MAX_FIELD) -> str:
    return " ".join("".join(parts).split())[:limit]


class _Faq(HTMLParser):
    """Question/answer pairs from FAQ blocks. Each open element is ``[tag, role, text parts]``;
    text goes to the innermost element with a role. A ``details`` collects its answer only
    once its ``summary`` (the question) has closed."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pairs: list[tuple[str, str]] = []
        self._stack: list[list[Any]] = []
        self._question: str = ""
        self._skip = 0

    def _role(self, tag: str, attrs: list[tuple[str, Any]]) -> str:
        classes = set((dict(attrs).get("class") or "").split())
        if tag == "summary" and any(entry[0] == _DETAILS for entry in self._stack):
            return "q"
        if classes & _Q_CLASSES:
            return "q"
        if classes & _A_CLASSES:
            return "a"
        return "pending" if tag == _DETAILS else ""

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
            return
        self._text(" ")
        if tag not in _VOID:
            self._stack.append([tag, self._role(tag, attrs), []])

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
            return
        depth = next((i for i in range(len(self._stack) - 1, -1, -1) if self._stack[i][0] == tag), None)
        if depth is None:
            return
        while len(self._stack) > depth:
            self._finish(self._stack.pop())
        self._text(" ")

    def _finish(self, entry: list[Any]) -> None:
        tag, role, parts = entry
        text = _squash(parts)
        if role == "q":
            self._question = text
            if tag == "summary":
                holder = next((e for e in reversed(self._stack) if e[0] == _DETAILS and e[1] == "pending"), None)
                if holder is not None:
                    holder[1], holder[2] = "a", []
        elif role == "a" and self._question and text:
            self.pairs.append((self._question, text))
            self._question = ""

    def handle_data(self, data):
        if not self._skip:
            self._text(data)

    def _text(self, text: str) -> None:
        for entry in reversed(self._stack):
            if entry[1] in ("q", "a"):
                entry[2].append(text)
                return

    def close(self) -> None:
        super().close()
        while self._stack:
            self._finish(self._stack.pop())


def faq_pairs(html: str) -> list[tuple[str, str]]:
    """``(question, answer)`` for every FAQ block in ``html``, in order."""
    parser = _Faq()
    parser.feed(html or "")
    parser.close()
    return parser.pairs


class _JsonLd(HTMLParser):
    """The text of every ``<script type="application/ld+json">``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.blocks: list[str] = []
        self._open: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and (dict(attrs).get("type") or "").strip().lower() == "application/ld+json":
            self._open = []

    def handle_endtag(self, tag):
        if tag == "script" and self._open is not None:
            self.blocks.append("".join(self._open))
            self._open = None

    def handle_data(self, data):
        if self._open is not None:
            self._open.append(data)


def _nodes(value: Any) -> Iterator[dict]:
    """Every object in a JSON-LD document, ``@graph`` included."""
    if isinstance(value, list):
        for item in value:
            yield from _nodes(item)
    elif isinstance(value, dict):
        yield value
        yield from _nodes(value.get("@graph"))


# Types whose phone or address is not the business's: an author, the site itself, a page.
# Everything else that states one of the fields is the business (LocalBusiness alone has
# hundreds of subtypes: Dentist, Restaurant, Store…, so a list of those would miss most).
_NOT_BUSINESS = frozenset({"Person", "WebSite", "WebPage", "ItemPage", "AboutPage", "ContactPage",
                           "CollectionPage", "Article", "BlogPosting", "NewsArticle", "BreadcrumbList",
                           "ListItem", "ImageObject", "Product", "Offer", "SearchAction", "FAQPage",
                           "Question", "Answer", "PostalAddress"})
_FACT_FIELDS = ("telephone", "email", "address", "openingHours", "openingHoursSpecification", "paymentAccepted")


def _is_business(node: dict) -> bool:
    kinds = node.get("@type")
    kinds = [k for k in (kinds if isinstance(kinds, list) else [kinds]) if isinstance(k, str)]
    return bool(kinds) and not set(kinds) & _NOT_BUSINESS and any(node.get(f) for f in _FACT_FIELDS)


def _texts(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return [" ".join(v.split()) for v in values if isinstance(v, str) and v.strip()]


def _address(value: Any) -> str:
    if isinstance(value, str):
        return " ".join(value.split())
    if not isinstance(value, dict):
        return ""
    locality = " ".join(_texts([value.get("postalCode"), value.get("addressLocality")]))
    parts = _texts([value.get("streetAddress")]) + ([locality] if locality else []) + _texts(
        [value.get("addressRegion")])
    return ", ".join(parts)


def _day(value: Any) -> str:
    return value.rsplit("/", 1)[-1] if isinstance(value, str) else ""


def _hours_spec(value: Any) -> list[str]:
    rows = []
    for spec in value if isinstance(value, list) else [value]:
        if not isinstance(spec, dict) or not spec.get("opens") or not spec.get("closes"):
            continue
        days = spec.get("dayOfWeek")
        days = ", ".join(filter(None, (_day(d) for d in (days if isinstance(days, list) else [days]))))
        rows.append(f"{days} {spec['opens']}-{spec['closes']}".strip())
    return rows


def _node_facts(node: dict) -> list[str]:
    facts = [f"Teléfono: {v}" for v in _texts(node.get("telephone"))]
    facts += [f"Email: {v.removeprefix('mailto:')}" for v in _texts(node.get("email"))]
    address = _address(node.get("address"))
    if address:
        facts.append(f"Dirección: {address}")
    hours = _texts(node.get("openingHours")) + _hours_spec(node.get("openingHoursSpecification"))
    if hours:
        facts.append("Horario (según la web): " + "; ".join(hours))
    facts += [f"Formas de pago (según la web): {v}" for v in _texts(node.get("paymentAccepted"))]
    return facts


def stated_facts(html: str) -> list[str]:
    """Phone, email, address, hours and payment the page states in its JSON-LD, deduplicated."""
    parser = _JsonLd()
    parser.feed(html or "")
    parser.close()
    facts: list[str] = []
    for block in parser.blocks:
        try:
            document = json.loads(block)
        except ValueError:
            continue
        for node in _nodes(document):
            for fact in _node_facts(node) if _is_business(node) else ():
                if fact[:_MAX_FACT_CHARS] not in facts:
                    facts.append(fact[:_MAX_FACT_CHARS])
    return facts[:_MAX_FACTS]
