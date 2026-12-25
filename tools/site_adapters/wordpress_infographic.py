"""The Infographic Engineer on a WordPress profile: the ``site_infographic`` actions (fork-owned).

``infographic/wordpress-infographic-engineer.prompt`` has no terminal, so every step the
bl-site lane runs as a committed script (palette, palettize, plate check, compose, validate,
splice) is an action here, and the agent never writes markup to the site itself:

* ``candidates`` — the posts it may illustrate, oldest first, the site's palette, and how the
  graphic will reach the page (``delivery``);
* ``plate`` — snap a generated artwork plate onto that palette and gate it
  (``infographic/palettize.py`` and ``plate_check.py``, run by path as on bl-site);
* ``check`` — sanitise and validate a figure against a post without writing anything;
* ``insert`` — the same, then upload the artwork, splice the figure before one heading and
  save the post, verifying WordPress kept it;
* ``skip`` — record that a post was considered and does not suit a graphic.

**What reaches the page is built here, never passed through.** The SVG or table goes through
``svg_sanitize`` (an allowlist rebuild; anything dropped refuses the figure), the figure
around it is a fixed template, and the post body outside the inserted block is the exact
body WordPress returned. ``render_markdown`` is not used because this body is HTML, not
Markdown; ``svg_sanitize`` is the equally strict boundary for it.

**Delivery** follows the connected user's ``unfiltered_html``. With it, the inline SVG is kept
(selectable, translatable). Without it WordPress strips ``<svg>`` on save, so the sanitised
SVG is rasterised here (resvg-py, a core dependency, with the Inter font the validator
measures) over the composed artwork and uploaded as one image, with real alt text and the
data as a text list beside it, since a picture loses the SVG's accessible text. A table
needs neither: WordPress allows tables to every author.

**Which posts:** only those an agent wrote (``AGENT_MARKER``), as everywhere on WordPress.
Inserting into an owner's post is a product decision not taken yet, so it is off
(``ALLOW_OWNER_POSTS``) and ``candidates`` counts the posts it left alone.

**Done marker:** a ledger in the profile home (``infographic/wordpress-ledger.json``), which
also remembers the posts judged unsuitable and the last graphic's schematic and archetype.
The figure's ``article-infographic`` class is a second signal, never the only one.
"""

from __future__ import annotations

import glob
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from html import escape, unescape
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import resvg_py
from PIL import Image, ImageDraw

from hermes_cli._startup_fast import project_root_str
from hermes_constants import get_hermes_home
from infographic import compose as plate_compose
from infographic import palette as palette_lib
from infographic import validate_infographic as validator
from tools.site_adapters.svg_sanitize import sanitize_svg, sanitize_table
from tools.site_adapters.wordpress import AGENT_MARKER, WordPressSite, content_hash, site_from_profile
from tools.site_adapters.wordpress_publish import _LIST_STATUSES, Refusal, _read_post, _upload

INFOGRAPHIC_DIR = Path(project_root_str()) / "infographic"
LEDGER_FILE = Path("infographic") / "wordpress-ledger.json"
PLATES_DIR = Path("infographic") / "plates"
DONE_CLASS = "article-infographic"

# Owner-written posts are never edited today. Turning this on is Brais's call (PR notes).
ALLOW_OWNER_POSTS = False

CANVAS_WIDTH = validator.CANVAS_WIDTH
SCALE = plate_compose.SCALE
MAX_CANDIDATES = 5
MAX_PLATES = 2
VALIDATOR_STACK = "bl-site-package"  # literal hex only on WordPress, so its token list never applies
INLINE_FONT = "Inter, Arial, Helvetica, sans-serif"
PLACEHOLDER_SRC = "https://placeholder.invalid/x.webp"  # for the dry-run splice before the upload
_INTER_GLOBS = ("/usr/share/fonts/**/Inter-Regular.*", "/usr/share/fonts/**/Inter-SemiBold.*",
                "/usr/share/fonts/**/Inter-Bold.*")

# Where a theme keeps its brand colour, most specific first: block themes (theme.json
# presets), then Astra, Kadence, Elementor, GeneratePress-style ``--accent``.
_ACCENT_VARS = ("--wp--preset--color--accent", "--wp--preset--color--primary", "--accent",
                "--ast-global-color-0", "--global-palette1", "--e-global-color-primary",
                "--wp--preset--color--secondary")
_NEUTRAL_ACCENT = "#3F4A5C"
_HEADING = re.compile(r"<h([23])\b[^>]*>(.*?)</h\1\s*>", re.IGNORECASE | re.DOTALL)
_FAQ = re.compile(r"preguntas\s+frecuentes|\bfaq\b|frequently\s+asked", re.IGNORECASE)
_VIEWBOX = re.compile(r'viewBox="0 0 800 (\d+(?:\.\d+)?)"')
_PLATE_ID = re.compile(r"^[0-9a-f]{12}$")


# ── ledger ──────────────────────────────────────────────────────────────────

def _home() -> Path:
    return Path(get_hermes_home())


def load_ledger() -> dict:
    """``{"posts": {id: entry}, "history": [...], "palette": {...}}``; empty when new."""
    try:
        data = json.loads((_home() / LEDGER_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("posts", {})
    data.setdefault("history", [])
    data.setdefault("palette", None)
    return data


def save_ledger(data: dict) -> None:
    path = _home() / LEDGER_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".ledger-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ── palette ─────────────────────────────────────────────────────────────────

def _chromatic(hex_colour: str) -> bool:
    """A brand colour, not a background, text or grey: saturated, neither near white nor black."""
    r, g, b = (v / 255 for v in palette_lib.rgb(hex_colour))
    spread = max(r, g, b) - min(r, g, b)
    return spread >= 0.2 and 0.03 <= palette_lib.luminance(hex_colour) <= 0.7


def _expand(value: str) -> str:
    value = value.lstrip("#")[:6]
    return "#" + ("".join(ch * 2 for ch in value) if len(value) == 3 else value).upper()


def find_accent(html: str) -> tuple[Optional[str], Optional[str]]:
    """The theme's brand colour from the page's inline styles: ``(colour, variable)``."""
    found: dict[str, str] = {}
    for block in re.findall(r"<style[^>]*>(.*?)</style>", html or "", re.DOTALL | re.IGNORECASE):
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*(#[0-9A-Fa-f]{3,8})\b", block):
            found[name] = value  # last wins, as in the cascade
    for name in _ACCENT_VARS:
        value = found.get(name)
        if value and len(value.lstrip("#")) in (3, 6, 8) and _chromatic(_expand(value)):
            return _expand(value), name
    return None, None


def build_palette(accent: Optional[str], source: Optional[str]) -> dict:
    """The six art colours and three text roles, as ``palette.py`` derives them for a client.

    No brand colour found means a neutral slate palette, never another site's default: a
    graphic in grey is plain, one in the wrong brand colour is wrong.
    """
    colour = accent or _NEUTRAL_ACCENT
    p = dict(palette_lib.CLIENT_FALLBACK)
    p["accent"] = colour
    p["ground"] = palette_lib.mix(colour, 0.12, "#FFFFFF")
    p["deep"] = palette_lib.mix(colour, 0.82, "#000000")
    p["atext"] = palette_lib.text_variant(colour, p["ground"])
    p["on_accent"] = max((p["ink"], p["ground"]), key=lambda c: palette_lib.contrast(c, colour))
    p["accent_source"] = source or "none found: neutral palette"
    return p


def derive_palette(site: WordPressSite) -> dict:
    """Read the public home page (no credentials) and build the palette from its theme."""
    try:
        status, _headers, body = site._transport(  # the bare transport: no Authorization header
            "GET", site.site_url + "/", {"User-Agent": "hermes-infographic/1", "Accept": "text/html"}, None)
    except (OSError, ValueError):
        status, body = 599, b""  # an unreadable page reads as "no brand colour found"
    html = body.decode("utf-8", "replace") if status < 400 else ""
    return build_palette(*find_accent(html))


def _palette() -> dict:
    palette = load_ledger().get("palette")
    if not palette:
        raise Refusal("No palette yet for this site. Call action 'candidates' first.")
    return palette


# ── artwork ─────────────────────────────────────────────────────────────────

def _plates_dir() -> Path:
    path = _home() / PLATES_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def _plate_source(image_url: str, download: Callable[[str], bytes]) -> bytes:
    """What image_generate returned: an https URL, or a file it saved in this profile's home."""
    if urlparse(image_url).scheme == "https":
        return download(image_url)
    real = os.path.realpath(image_url)
    home = os.path.realpath(_home())
    if not real.startswith(home + os.sep):
        raise Refusal("image_url must be the https URL or the file path image_generate returned.")
    return download(real)


def _run_script(name: str, *argv: str) -> tuple[int, str]:
    try:
        done = subprocess.run([sys.executable, str(INFOGRAPHIC_DIR / name), *argv],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, f"{name} could not run: {error}"
    return done.returncode, (done.stdout + done.stderr).strip()


def plate(_site: WordPressSite, args: dict, download: Callable[[str], bytes]) -> str:
    """Palettize one generated plate and gate it. A failing plate is deleted, never patched."""
    if not args.get("image_url"):
        raise Refusal("plate requires 'image_url': what image_generate returned.")
    data = _plate_source(args["image_url"], download)
    plate_id = hashlib.sha256(data).hexdigest()[:12]
    folder = _plates_dir()
    raw, out, pal = folder / f"raw-{plate_id}", folder / f"{plate_id}.png", folder / f"palette-{plate_id}.json"
    raw.write_bytes(data)
    pal.write_text(json.dumps(_palette()), encoding="utf-8")
    try:
        code, log = _run_script("palettize.py", "--src", str(raw), "--dst", str(out), "--palette", str(pal))
        if code != 0:
            raise Refusal(f"The plate could not be palettized: {log[-400:]}")
        code, log = _run_script("plate_check.py", "--plate", str(out), "--palette", str(pal))
    finally:
        raw.unlink(missing_ok=True)
        pal.unlink(missing_ok=True)
    if code != 0:
        out.unlink(missing_ok=True)
        return json.dumps({"success": True, "usable": False, "finding": log[-600:],
                           "note": "Regenerate with a new seed (at most two more), never patch it."})
    return json.dumps({"success": True, "usable": True, "plate_id": plate_id, "check": log[-200:]})


def _plate_path(plate_id: str) -> Path:
    path = _home() / PLATES_DIR / f"{plate_id}.png"
    if not _PLATE_ID.match(plate_id or "") or not path.is_file():
        raise Refusal(f"Unknown plate_id {plate_id!r}: use one that action 'plate' returned as usable.")
    return path


def _slots(plates: Any, height: int) -> list[tuple[Path, tuple[int, int, int, int]]]:
    """``[{"plate_id", "rect": [x, y, w, h]}]`` checked: known plates, inside the canvas."""
    if not plates:
        return []
    if not isinstance(plates, list) or len(plates) > MAX_PLATES:
        raise Refusal(f"'plates' must be a list of at most {MAX_PLATES} {{plate_id, rect}} objects.")
    slots = []
    for slot in plates:
        rect = slot.get("rect") if isinstance(slot, dict) else None
        if not (isinstance(rect, list) and len(rect) == 4 and all(isinstance(v, int) and v >= 0 for v in rect)):
            raise Refusal("Each plate needs 'rect': [x, y, width, height] as whole numbers.")
        x, y, w, h = rect
        if w < 40 or h < 40 or x + w > CANVAS_WIDTH or y + h > height:
            raise Refusal(f"Plate rect {rect} falls outside the 800x{height} canvas.")
        slots.append((_plate_path(str(slot.get("plate_id"))), (x, y, w, h)))
    return slots


def compose_ground(palette: dict, height: int, slots: list) -> Image.Image:
    """The poster ground with its plates, at 2x, exactly as ``infographic/compose.py`` lays it."""
    canvas = Image.new("RGB", (CANVAS_WIDTH * SCALE, height * SCALE), plate_compose._rgb(palette["ground"]))
    for path, rect in slots:
        x, y, w, h = (v * SCALE for v in rect)
        with Image.open(path) as source:
            art = plate_compose.cover(source.convert("RGB"), w, h)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), 8 * SCALE, fill=255)
        canvas.paste(art, (x, y), mask)
    return canvas


def inter_fonts() -> list[str]:
    return sorted({path for pattern in _INTER_GLOBS for path in glob.glob(pattern, recursive=True)})


def rasterise(svg: str, height: int, ground: Image.Image) -> Image.Image:
    """The sanitised SVG drawn over the ground, in the Inter font the validator measured."""
    fonts = inter_fonts()
    if not fonts:
        raise Refusal("This server has no Inter font, so the graphic cannot be drawn as an image "
                      "that matches what the validator measured. Use a table instead, or report it.")
    try:
        png = resvg_py.svg_to_bytes(svg_string=svg, width=CANVAS_WIDTH * SCALE, height=height * SCALE,
                                    skip_system_fonts=True, font_files=fonts, font_family="Inter",
                                    sans_serif_family="Inter")
    except Exception as error:  # resvg raises its own error types; none may escape as a crash
        raise Refusal(f"The graphic could not be drawn as an image ({error}). Nothing was written.") from error
    with Image.open(io.BytesIO(bytes(png))) as layer:
        drawn = ground.convert("RGBA")
        drawn.alpha_composite(layer.convert("RGBA"))
    return drawn.convert("RGB")


def encode(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=88, method=6)
    return buffer.getvalue()


# ── the figure ──────────────────────────────────────────────────────────────

def delivery(site: WordPressSite) -> str:
    """``inline_svg`` when WordPress keeps an SVG for this user, else ``png``."""
    caps = site.me().get("capabilities") or {}
    return "inline_svg" if caps.get("unfiltered_html") else "png"


def _findings(fmt: str, markup: str, vocabulary: set, over_artwork: bool = False) -> tuple[str, list[str]]:
    """The sanitised markup and every reason it cannot ship (empty list = clean)."""
    if fmt == "table":
        clean = sanitize_table(markup)
        return clean.markup, [f"removed by the sanitiser: {item}" for item in clean.removed]
    clean = sanitize_svg(markup)
    problems = [f"removed by the sanitiser: {item}" for item in clean.removed]
    if clean.markup:
        problems += [str(f).strip() for f in validator.validate(clean.markup, VALIDATOR_STACK,
                                                               vocabulary=vocabulary,
                                                               over_artwork=over_artwork)]
    return clean.markup, problems


def _height(svg: str) -> int:
    found = _VIEWBOX.search(svg)
    if not found:
        raise Refusal('The <svg> needs viewBox="0 0 800 <height>".')
    return round(float(found.group(1)))


def _text(value: Any, name: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        raise Refusal(f"'{name}' is required.")
    if len(text) > limit:
        raise Refusal(f"'{name}' is longer than {limit} characters.")
    return escape(text, quote=True)


def _root_attrs(svg: str, style: str) -> str:
    """Our own presentation on the sanitised root: a font that fits Inter's measures, and layout."""
    head, rest = svg.split(">", 1)
    extra = f' style="{style}"'
    if "font-family=" not in head:
        extra = f' font-family="{INLINE_FONT}"' + extra
    return head + extra + ">" + rest


def figure_block(fmt: str, mode: str, markup: str, args: dict, height: int, src: str) -> str:
    """The exact block inserted into the post. Every attribute here is ours."""
    caption = f"<figcaption>{_text(args.get('caption'), 'caption', 300)}</figcaption>"
    if fmt == "table":
        return f'<figure class="{DONE_CLASS} {DONE_CLASS}--table">{markup}{caption}</figure>'
    if mode == "png":
        items = args.get("summary")
        if not isinstance(items, list) or len(items) < 2:
            raise Refusal("For an image graphic, 'summary' must list the data in at least 2 short lines: "
                          "the picture loses the SVG's text, so readers and search engines get it here.")
        data = "".join(f"<li>{_text(item, 'summary', 200)}</li>" for item in items[:12])
        alt = _text(args.get("alt"), "alt", 250)
        return (f'<figure class="{DONE_CLASS} {DONE_CLASS}--image"><img src="{escape(src, quote=True)}" '
                f'alt="{alt}" width="{CANVAS_WIDTH}" height="{height}" loading="lazy">'
                f'<ul class="{DONE_CLASS}__data">{data}</ul>{caption}</figure>')
    if not src:
        svg = _root_attrs(markup, "display:block;width:100%;height:auto")
        return f'<figure class="{DONE_CLASS}">{svg}{caption}</figure>'
    svg = _root_attrs(markup, "position:absolute;top:0;left:0;width:100%;height:100%")
    return (f'<figure class="{DONE_CLASS} {DONE_CLASS}--poster"><div style="position:relative;line-height:0">'
            f'<img src="{escape(src, quote=True)}" alt="" width="{CANVAS_WIDTH}" height="{height}" '
            f'loading="lazy" style="display:block;width:100%;height:auto">{svg}</div>{caption}</figure>')


def _heading_text(inner: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", inner)).split())


def anchor(raw: str, before_heading: str) -> int:
    """Where the block goes: the start of the one h2/h3 named, never after the FAQ."""
    wanted = " ".join(str(before_heading or "").split()).casefold()
    headings = [(m.start(), _heading_text(m.group(2))) for m in _HEADING.finditer(raw)]
    matches = [(pos, text) for pos, text in headings if text.casefold() == wanted]
    if len(matches) != 1:
        names = "; ".join(text for _pos, text in headings) or "none"
        raise Refusal(f"'before_heading' must name exactly one h2/h3 of the post. Its headings: {names}")
    pos = matches[0][0]
    if any(_FAQ.search(text) for start, text in headings if start < pos):
        raise Refusal("That heading comes after the FAQ. Everything under a question heading is read "
                      "as its answer: insert the graphic above the FAQ, in a normal section.")
    return pos


def splice(raw: str, pos: int, block: str) -> str:
    """The post with the block inserted and NOTHING else changed, or a refusal."""
    new = raw[:pos] + "\n" + block + "\n\n" + raw[pos:]
    if new.replace("\n" + block + "\n\n", "", 1) != raw or new.count(f'<figure class="{DONE_CLASS}') != 1:
        raise Refusal("The splice would change more than the inserted block. Nothing was written.")
    return new


# ── actions ─────────────────────────────────────────────────────────────────

def _post_rows(site: WordPressSite) -> list[dict]:
    return site.list_all("/wp/v2/posts", {"status": _LIST_STATUSES, "context": "edit", "orderby": "date",
                                          "order": "asc", "_fields": "id,slug,status,link,title,content"})


def _raw(post: dict) -> str:
    return (post.get("content") or {}).get("raw") or ""


def candidates(site: WordPressSite, _args: dict) -> str:
    """The posts to illustrate, oldest first, plus the palette and the delivery mode."""
    ledger = load_ledger()
    eligible, owner, done = [], 0, 0
    for post in _post_rows(site):
        raw = _raw(post)
        if AGENT_MARKER not in raw and not ALLOW_OWNER_POSTS:
            owner += 1
        elif str(post.get("id")) in ledger["posts"] or DONE_CLASS in raw:
            done += 1
        elif len(eligible) < MAX_CANDIDATES:
            eligible.append({"id": post.get("id"), "slug": post.get("slug"), "status": post.get("status"),
                             "title": (post.get("title") or {}).get("raw"), "url": post.get("link")})
    ledger["palette"] = derive_palette(site)
    save_ledger(ledger)
    mode = delivery(site)
    return json.dumps({
        "success": True,
        "candidates": eligible,
        "done_or_skipped": done,
        "owner_posts_left_alone": owner,
        "delivery": mode,
        "png_font_ready": bool(inter_fonts()) if mode == "png" else None,
        "palette": {k: v for k, v in ledger["palette"].items() if not k.startswith("_")},
        "previous": ledger["history"][-1] if ledger["history"] else None,
        "note": ("Only posts an agent wrote are illustrated; the owner's posts are left alone. "
                 "An empty list means every agent post is done: reply [SILENT]."),
    }, ensure_ascii=False)


def _target(site: WordPressSite, args: dict) -> tuple[dict, str]:
    if not args.get("post_id"):
        raise Refusal("This action needs 'post_id' (from action 'candidates').")
    post = _read_post(site, str(args["post_id"]))
    raw = _raw(post)
    if AGENT_MARKER not in raw and not ALLOW_OWNER_POSTS:
        raise Refusal("This post was written by the site's owner, not by an agent. Graphics are only "
                      "added to agent-written posts. Nothing was changed; pick a post from 'candidates'.")
    if DONE_CLASS in raw or str(post.get("id")) in load_ledger()["posts"]:
        raise Refusal("This post already has a graphic or was skipped. Pick another from 'candidates'.")
    return post, raw


def _prepare(site: WordPressSite, args: dict) -> dict:
    fmt = args.get("format") or ("table" if args.get("table") else "svg")
    if fmt not in ("svg", "table"):
        raise Refusal("'format' is 'svg' or 'table'.")
    post, raw = _target(site, args)
    markup, problems = _findings(fmt, args.get(fmt) or "", validator.article_vocabulary(raw),
                                 over_artwork=bool(args.get("plates")))
    pos = anchor(raw, args.get("before_heading"))
    return {"fmt": fmt, "post": post, "raw": raw, "markup": markup, "problems": problems, "pos": pos,
            "mode": delivery(site) if fmt == "svg" else "table"}


def check(site: WordPressSite, args: dict) -> str:
    """Everything insert does short of writing: sanitiser, validator, anchor, the figure itself."""
    job = _prepare(site, args)
    if not job["problems"]:
        height = 0
        if job["fmt"] == "svg":
            height = _height(job["markup"])
            _slots(args.get("plates"), height)
        figure_block(job["fmt"], job["mode"], job["markup"], args, height, PLACEHOLDER_SRC)
    return json.dumps({"success": True, "ok": not job["problems"], "findings": job["problems"],
                       "delivery": job["mode"], "content_hash": content_hash(job["raw"])}, ensure_ascii=False)


def _artwork(site: WordPressSite, job: dict, args: dict, height: int) -> str:
    """Upload the one image the figure shows, and return its URL ('' when it shows none)."""
    slots = _slots(args.get("plates"), height)
    if job["mode"] == "inline_svg" and not slots:
        return ""
    ground = compose_ground(_palette(), height, slots)
    image = rasterise(job["markup"], height, ground) if job["mode"] == "png" else ground
    media = _upload(site, encode(image))
    if job["mode"] == "png":
        site.call("POST", f"/wp/v2/media/{media['id']}", {"alt_text": unescape(_text(args.get("alt"), "alt", 250))})
    src = str(media.get("source_url") or "")
    if urlparse(src).scheme not in ("http", "https"):
        raise Refusal("WordPress returned no usable URL for the uploaded image; nothing was written.")
    return src


def _unchanged(site: WordPressSite, job: dict) -> None:
    """A fresh read still matches the body the figure was spliced into (no server-side guard here)."""
    if content_hash(_raw(_read_post(site, str(job["post"]["id"])))) != content_hash(job["raw"]):
        raise Refusal("This post changed while you worked. Nothing was written: call get_post again.")


def _save(site: WordPressSite, job: dict, new_raw: str, markers: list[str]) -> dict:
    """Write the post, then confirm WordPress kept the figure; if not, put the old body back."""
    post_id = job["post"]["id"]
    _unchanged(site, job)
    updated = site.call("POST", f"/wp/v2/posts/{post_id}", {"content": new_raw}, params={"context": "edit"})
    saved = _raw(updated)
    if not all(marker in saved for marker in markers):
        site.call("POST", f"/wp/v2/posts/{post_id}", {"content": job["raw"]})
        raise Refusal("WordPress changed the graphic when saving it (its filters stripped part of it), so "
                      "the post was put back exactly as it was. Report it; do not retry this run.")
    return updated


def insert(site: WordPressSite, args: dict, _download: Callable[[str], bytes]) -> str:
    """Sanitise, validate, splice, upload, save, verify, record. Refuses at the first problem."""
    job = _prepare(site, args)
    if args.get("base_hash") != content_hash(job["raw"]):
        raise Refusal("'base_hash' must be the content_hash get_post (or check) returned for this post.")
    if job["problems"]:
        raise Refusal("Nothing was written. Fix these and call check again:\n- " + "\n- ".join(job["problems"]))
    height = _height(job["markup"]) if job["fmt"] == "svg" else 0
    splice(job["raw"], job["pos"], figure_block(job["fmt"], job["mode"], job["markup"], args, height, PLACEHOLDER_SRC))
    _unchanged(site, job)  # before the upload too, so a conflict leaves no orphan image behind
    src = _artwork(site, job, args, height) if job["fmt"] == "svg" else ""
    block = figure_block(job["fmt"], job["mode"], job["markup"], args, height, src)
    # What must survive the save: the drawing (its root tag carries our layout attributes), the image, the table.
    markers = {"inline_svg": [job["markup"].split(">", 1)[1]], "png": [src], "table": ["<table"]}[job["mode"]]
    updated = _save(site, job, splice(job["raw"], job["pos"], block), [DONE_CLASS, *markers])
    entry = {"status": "done", "at": _now(), "format": job["fmt"], "delivery": job["mode"],
             "title": (job["post"].get("title") or {}).get("raw"),
             "schematic": args.get("schematic"), "archetype": args.get("archetype")}
    ledger = load_ledger()
    ledger["posts"][str(job["post"]["id"])] = entry
    ledger["history"] = (ledger["history"] + [{"post_id": job["post"]["id"], **entry}])[-20:]
    save_ledger(ledger)
    return json.dumps({
        "success": True, "id": updated.get("id"), "url": updated.get("link"),
        "status": "published" if updated.get("status") == "publish" else updated.get("status"),
        "delivery": job["mode"], "image": src or None,
        "content_hash": content_hash(_raw(updated)),
        "note": "WordPress keeps the previous version: the owner can restore it from the post's Revisions.",
    }, ensure_ascii=False)


def skip(site: WordPressSite, args: dict) -> str:
    """Mark a post as considered and unsuitable, so the next run moves on to the next one."""
    post, _raw_body = _target(site, args)
    reason = unescape(_text(args.get("reason"), "reason", 200))
    ledger = load_ledger()
    ledger["posts"][str(post["id"])] = {"status": "unsuitable", "reason": reason, "at": _now()}
    save_ledger(ledger)
    return json.dumps({"success": True, "id": post["id"], "skipped": True}, ensure_ascii=False)


_ACTIONS = {"candidates": candidates, "check": check, "skip": skip}


def run(action: str, args: dict, *, download: Callable[[str], bytes], site: Optional[WordPressSite] = None) -> str:
    """Answer one ``site_infographic`` call on this profile's WordPress."""
    if action not in (*_ACTIONS, "plate", "insert"):
        raise Refusal(f"Unknown action '{action}'. Use 'candidates', 'plate', 'check', 'insert' or 'skip'.")
    site = site or site_from_profile()
    if action == "plate":
        return plate(site, args, download)
    if action == "insert":
        return insert(site, args, download)
    return _ACTIONS[action](site, args)
