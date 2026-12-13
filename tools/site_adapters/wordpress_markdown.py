"""The Markdown behind an agent-written WordPress post, recovered from its HTML (fork-owned).

On bl-site a post is stored as the Markdown the agent wrote, so an agent that edits it reads
Markdown and writes Markdown. On WordPress the adapter stores the HTML that
``wordpress.render_markdown`` made from it, and the Markdown is gone. An agent that edits a
post there (the Content Updater) would have to convert the whole body back by hand, and every
sentence it got wrong would go live as a change nobody asked for. If it sent the HTML back
instead, the renderer would escape it and the page would show the tags.

``markdown_source`` gives it the Markdown instead, only when that is exact: it converts the
fixed tag set the renderer emits and then renders the result again, and returns None unless
the HTML comes out the same. A body the owner touched in the block editor, or anything else
the converter does not know (block comments, footnotes, a figure, an SVG), therefore gets no
Markdown, and the agent reports instead of rewriting.

``touched_ratio`` measures how much of a body an edit changes, word by word, for the tool's
own ceiling on how much an update may rewrite.
"""

from __future__ import annotations

import difflib
import re
from html.parser import HTMLParser
from typing import Optional

from tools.site_adapters.wordpress import render_markdown

_VOID = {"br", "hr", "img"}
_BLOCKS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "hr",
           "pre", "table", "thead", "tbody", "tr", "th", "td"}
_INLINE = {"em", "strong", "code", "a", "img", "br"}
_ALLOWED_ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "title"}, "th": {"style"}, "td": {"style"}}
_MD_SPECIALS = re.compile(r"([\\`*_\[\]])")
_LINE_START = re.compile(r"^(\s*)(#|>|[-+*](?=\s))")


class Unsupported(ValueError):
    """The HTML holds something the renderer never emits: no exact Markdown exists."""


class _Node:
    __slots__ = ("attrs", "children", "tag")

    def __init__(self, tag: str, attrs: dict):
        self.tag = tag
        self.attrs = attrs
        self.children: list[_Node | str] = []


class _TreeBuilder(HTMLParser):
    """A strict tree of the renderer's tag set; anything else raises Unsupported."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        if tag not in _BLOCKS | _INLINE:
            raise Unsupported(tag)
        attrs = {k: v or "" for k, v in attrs}
        if set(attrs) - _ALLOWED_ATTRS.get(tag, set()):
            raise Unsupported(f"{tag} attributes")
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.stack.pop()

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if len(self.stack) < 2 or self.stack[-1].tag != tag:
            raise Unsupported(f"unbalanced {tag}")
        self.stack.pop()

    def handle_data(self, data):
        self.stack[-1].children.append(data)

    def handle_comment(self, data):
        raise Unsupported("comment")

    def handle_decl(self, decl):
        raise Unsupported("declaration")

    def handle_pi(self, data):
        raise Unsupported("processing instruction")


def _parse(html: str) -> _Node:
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    if len(builder.stack) != 1:
        raise Unsupported("unclosed element")
    return builder.root


def _text(node: _Node | str) -> str:
    if isinstance(node, str):
        return node
    return "".join(_text(child) for child in node.children)


# ── inline ──────────────────────────────────────────────────────────────────

def _link_target(url: str, title: str) -> str:
    if any(c in url for c in " ()<>"):
        raise Unsupported("link target")
    return f'{url} "{title}"' if title else url


def _code_span(text: str) -> str:
    fence = "``" if "`" in text else "`"
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _inline_node(node: _Node) -> str:
    tag = node.tag
    if tag == "em":
        return f"*{_inline(node.children)}*"
    if tag == "strong":
        return f"**{_inline(node.children)}**"
    if tag == "code":
        return _code_span(_text(node))
    if tag == "a":
        return f"[{_inline(node.children)}]({_link_target(node.attrs.get('href', ''), node.attrs.get('title', ''))})"
    if tag == "img":
        alt = _MD_SPECIALS.sub(r"\\\1", node.attrs.get("alt", ""))
        return f"![{alt}]({_link_target(node.attrs.get('src', ''), node.attrs.get('title', ''))})"
    if tag == "br":
        return "  \n"
    raise Unsupported(f"{tag} inside text")


def _inline(children: list) -> str:
    out = "".join(_MD_SPECIALS.sub(r"\\\1", c) if isinstance(c, str) else _inline_node(c) for c in children)
    return out.replace("  \n\n", "  \n")


def _escape_line_starts(text: str) -> str:
    """A paragraph line that would read as a heading, list or quote gets its marker escaped."""
    return "\n".join(_LINE_START.sub(r"\1\\\2", line) for line in text.split("\n"))


def _paragraph(children: list) -> str:
    text = _escape_line_starts(_inline(children).strip("\n"))
    if re.search(r"^\s*\d+[.)]\s", text, re.MULTILINE) or re.search(r"^\s*(=+|-+)\s*$", text, re.MULTILINE):
        raise Unsupported("paragraph line that reads as markup")
    return text


# ── blocks ──────────────────────────────────────────────────────────────────

def _indent(text: str, prefix: str) -> str:
    return "\n".join(prefix + line if line else line for line in text.split("\n"))


def _list(node: _Node) -> str:
    items = []
    number = 1
    for child in node.children:
        if isinstance(child, str):
            if child.strip():
                raise Unsupported("text between list items")
            continue
        if child.tag != "li":
            raise Unsupported(f"{child.tag} in a list")
        marker = f"{number}. " if node.tag == "ol" else "- "
        number += 1
        if any(isinstance(c, _Node) and c.tag == "p" for c in child.children):
            raise Unsupported("loose list")
        inline = [c for c in child.children if isinstance(c, str) or c.tag in _INLINE]
        nested = [c for c in child.children if isinstance(c, _Node) and c.tag in ("ul", "ol")]
        if len(inline) + len(nested) != len(child.children):
            raise Unsupported("block inside a list item")
        body = _paragraph(inline).strip()
        for sub in nested:
            body += "\n" + _indent(_list(sub), "    ")
        items.append(marker + body)
    return "\n".join(items)


def _alignment(cell: _Node) -> Optional[str]:
    style = cell.attrs.get("style", "")
    if not style:
        return None
    match = re.fullmatch(r"text-align: (left|right|center);", style)
    if not match:
        raise Unsupported("cell style")
    return match.group(1)


def _rows(section: _Node) -> list[list[_Node]]:
    rows = []
    for row in section.children:
        if isinstance(row, str):
            continue
        if row.tag != "tr":
            raise Unsupported(f"{row.tag} in a table section")
        rows.append([c for c in row.children if isinstance(c, _Node)])
    return rows


def _cell(cell: _Node) -> str:
    return _inline(cell.children).replace("|", "\\|").replace("\n", " ").strip()


def _table(node: _Node) -> str:
    sections = {c.tag: c for c in node.children if isinstance(c, _Node)}
    if set(sections) - {"thead", "tbody"} or "thead" not in sections:
        raise Unsupported("table shape")
    (head,) = _rows(sections["thead"]) or [[]]
    body = _rows(sections["tbody"]) if "tbody" in sections else []
    rule = {None: "---", "left": ":--", "right": "--:", "center": ":-:"}
    lines = ["| " + " | ".join(_cell(c) for c in head) + " |",
             "| " + " | ".join(rule[_alignment(c)] for c in head) + " |"]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in body]
    return "\n".join(lines)


def _pre(node: _Node) -> str:
    children = [c for c in node.children if not (isinstance(c, str) and not c.strip())]
    if len(children) != 1 or not isinstance(children[0], _Node) or children[0].tag != "code":
        raise Unsupported("pre without code")
    code = _text(children[0])
    fence = "~~~" if "```" in code else "```"
    return f"{fence}\n{code.rstrip(chr(10))}\n{fence}"


def _block(node: _Node) -> str:
    tag = node.tag
    if tag == "p":
        return _paragraph(node.children)
    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return "#" * int(tag[1]) + " " + _inline(node.children).strip()
    if tag in ("ul", "ol"):
        return _list(node)
    if tag == "blockquote":
        return _indent(_blocks(node.children), "> ").replace("\n\n", "\n>\n")
    if tag == "hr":
        return "---"
    if tag == "table":
        return _table(node)
    if tag == "pre":
        return _pre(node)
    raise Unsupported(f"{tag} at block level")


def _blocks(children: list) -> str:
    parts = []
    for child in children:
        if isinstance(child, str):
            if child.strip():
                raise Unsupported("loose text at block level")
            continue
        parts.append(_block(child))
    return "\n\n".join(parts)


def _normal(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r">\s+<", "><", html)).strip()


def markdown_source(html: str) -> Optional[str]:
    """The Markdown that renders exactly to ``html``, or None when there is no such text."""
    try:
        text = _blocks(_parse(html).children)
    except (Unsupported, RecursionError):
        return None
    return text if _normal(render_markdown(text)) == _normal(html) else None


# ── how much an edit changes ────────────────────────────────────────────────

class _Words(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data):
        self.parts.append(data)


def words(html: str) -> list[str]:
    """The visible words of an HTML body."""
    parser = _Words()
    parser.feed(html or "")
    parser.close()
    return " ".join(parser.parts).split()


def touched_ratio(old_html: str, new_html: str) -> float:
    """The share of the old body's words an edit replaced, removed or added to (0.0 = none)."""
    old, new = words(old_html), words(new_html)
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    touched = sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in matcher.get_opcodes() if op != "equal")
    return touched / max(len(old), 1)
