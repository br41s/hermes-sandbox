"""``bl_site_publish`` on a WordPress profile (fork-owned).

The agent calls the same tool with the same actions as on bl-site; this module answers
them through ``tools/site_adapters/wordpress.py`` in the same result shape, so a prompt
written for both platforms reads one set of fields. Where WordPress has no equivalent (a
proposal queue, the site's own translations, page text fields) the action is refused with a
message saying what to do instead, never silently mapped onto something riskier.

Every function here returns the tool's JSON result or raises RuntimeError (WordPressError
is one), which ``bl_site_publish`` turns into a tool error.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from html import escape
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from tools import content_mail
from tools.site_adapters import ledger, writing_pace
from tools.site_adapters import wordpress_products
from tools.site_adapters.base import publish_mode
from tools.site_adapters.wordpress import (
    AGENT_MARKER,
    WordPressError,
    WordPressSite,
    content_hash,
    manifest,
    render_markdown,
    site_from_profile,
    site_hosts,
)
from tools.site_adapters.wordpress_markdown import markdown_source, touched_ratio

# The statuses an agent must see to avoid writing a topic twice: the owner's drafts and
# scheduled posts included, as list_posts does on bl-site.
_LIST_STATUSES = "publish,future,draft,pending,private"
_POST_FIELDS = "id,slug,status,link,title,modified_gmt"
_IMAGE_TYPES = (
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (b"\xff\xd8\xff", "jpg", "image/jpeg"),
    (b"GIF8", "gif", "image/gif"),
)


class Refusal(RuntimeError):
    """An action this platform does not do, with what the agent should do instead."""


def _status_name(wp_status: Optional[str]) -> Optional[str]:
    """WordPress's ``publish`` is bl-site's ``published``; the prompts check for the latter."""
    return "published" if wp_status == "publish" else wp_status


def _title(post: dict) -> Optional[str]:
    title = post.get("title") or {}
    return title.get("raw") if title.get("raw") is not None else title.get("rendered")


def _post_id(site: WordPressSite, post_id: str) -> int:
    """A post's numeric id, from the id itself or its slug."""
    if str(post_id).isdigit():
        return int(post_id)
    found = site.call("GET", "/wp/v2/posts", params={
        "slug": post_id, "status": _LIST_STATUSES, "context": "edit", "_fields": "id"})
    if not found:
        raise Refusal(f"No post with id or slug '{post_id}' on this site. Call list_posts for the real ones.")
    return int(found[0]["id"])


def _read_post(site: WordPressSite, post_id: str) -> dict:
    site.index()
    return site.call("GET", f"/wp/v2/posts/{_post_id(site, post_id)}", params={"context": "edit"})


# ── media ───────────────────────────────────────────────────────────────────

def _image_type(data: bytes) -> tuple[str, str]:
    for magic, ext, mime in _IMAGE_TYPES:
        if data.startswith(magic):
            return ext, mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    raise Refusal("That file is not a PNG, JPEG, GIF or WebP image; nothing was uploaded.")


def _upload(site: WordPressSite, data: bytes) -> dict:
    """Store an image in the media library under a name derived from its bytes."""
    ext, mime = _image_type(data)
    name = f"bl-{hashlib.sha256(data).hexdigest()[:12]}"
    site.index()
    media, _headers = site.raw("POST", "/wp/v2/media", body=data, headers={
        "Content-Type": mime, "Content-Disposition": f'attachment; filename="{name}.{ext}"'})
    return media


def _media_for(site: WordPressSite, image_url: str, download: Callable[[str], bytes]) -> Optional[int]:
    """The media id of a cover image: found in the library when it is this site's, else uploaded."""
    if urlparse(image_url).hostname != urlparse(site.site_url).hostname:
        return int(_upload(site, download(image_url))["id"])
    stem = urlparse(image_url).path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    for media in site.call("GET", "/wp/v2/media", params={"search": stem, "_fields": "id,source_url"}):
        if media.get("source_url") == image_url:
            return int(media["id"])
    return None


def upload_image(site: WordPressSite, args: dict, download: Callable[[str], bytes]) -> str:
    if args.get("image_base64"):
        try:
            data = base64.b64decode(args["image_base64"], validate=True)
        except (binascii.Error, ValueError) as error:
            raise Refusal(f"image_base64 is not valid base64: {error}") from error
    elif args.get("image_url"):
        data = download(args["image_url"])
    else:
        raise Refusal("upload_image requires 'image_url' (or 'image_base64').")
    media = _upload(site, data)
    return json.dumps({"success": True, "url": media.get("source_url"), "media_id": media.get("id")})


# ── posts ───────────────────────────────────────────────────────────────────

def _cta_html(url: Optional[str], label: Optional[str]) -> str:
    """The closing button bl-site draws from cta_url, as a core Button block's markup."""
    if not url:
        return ""
    if urlparse(url).scheme not in ("http", "https"):
        raise Refusal("cta_url must be an absolute https:// URL on this site.")
    return (
        '\n<div class="wp-block-buttons"><div class="wp-block-button">'
        f'<a class="wp-block-button__link wp-element-button" href="{escape(url, quote=True)}">'
        f"{escape(label or 'Saber más')}</a></div></div>\n"
    )


def _tag_ids(site: WordPressSite, badges: Optional[str]) -> tuple[list[int], list[str]]:
    """Tag ids for the badges, creating missing tags when the user may; and those skipped."""
    ids, skipped = [], []
    for name in [b.strip() for b in (badges or "").split(",") if b.strip()]:
        found = site.call("GET", "/wp/v2/tags", params={"search": name, "_fields": "id,name"})
        match = next((t for t in found if str(t.get("name", "")).lower() == name.lower()), None)
        try:
            ids.append(int(match["id"]) if match else int(site.call("POST", "/wp/v2/tags", {"name": name})["id"]))
        except WordPressError:
            skipped.append(name)  # an Author may not create tags; the post goes out without it
    return ids, skipped


def _cover(site: WordPressSite, args: dict, download: Callable[[str], bytes]) -> Optional[int]:
    if not args.get("image_url"):
        return None
    media_id = _media_for(site, args["image_url"], download)
    if media_id and args.get("image_alt"):
        site.call("POST", f"/wp/v2/media/{media_id}", {"alt_text": args["image_alt"]})
    return media_id


def _create(site: WordPressSite, payload: dict) -> tuple[dict, Optional[str]]:
    """POST the post; a user who may not publish gets it saved for review instead."""
    try:
        return site.call("POST", "/wp/v2/posts", payload), None
    except WordPressError as error:
        if error.code != "rest_cannot_publish" or payload["status"] != "publish":
            raise
    created = site.call("POST", "/wp/v2/posts", {**payload, "status": "pending"})
    return created, (
        "Saved PENDING REVIEW, not live: the WordPress user this site connected with may not "
        "publish. The owner publishes it from WordPress (Entradas). Do not create it again."
    )


def _admin_url(site: WordPressSite) -> str:
    return (site.index().get("url") or site.site_url).rstrip("/") + "/wp-admin"


def _edit_url(site: WordPressSite, post_id: Any) -> str:
    return f"{_admin_url(site)}/post.php?post={post_id}&action=edit"


def create_blog_post(site: WordPressSite, args: dict, new_post_refusal: Callable[[str, str], Optional[str]],
                     download: Callable[[str], bytes]) -> str:
    if not args.get("title") or not args.get("content"):
        raise Refusal("create_blog_post requires 'title' and 'content'.")
    refusal = new_post_refusal(args["content"], site.site_url)
    if refusal:
        raise Refusal(refusal)
    draft = publish_mode() == "draft"
    site.index()
    tags, skipped = _tag_ids(site, args.get("badges"))
    payload: dict[str, Any] = {
        "title": args["title"],
        "content": AGENT_MARKER + "\n" + render_markdown(args["content"], site_hosts(site.site_url))
                   + _cta_html(args.get("cta_url"), args.get("cta_label")),
        "excerpt": args.get("excerpt") or "",
        "status": "draft" if draft else "publish",
    }
    if tags:
        payload["tags"] = tags
    media_id = _cover(site, args, download)
    if media_id:
        payload["featured_media"] = media_id
    created, note = _create(site, payload)
    writing_pace.record(created.get("id"), created.get("slug"), args["title"])
    if note is None:
        note = ("Saved as a DRAFT, not live: this site's owner reviews and publishes new posts from "
                "WordPress (Entradas). Do not create it again, and do not link to it until it is "
                "published.") if draft else "Published immediately — live on the blog now."
    result = {
        "success": True,
        "id": created.get("id"),
        "slug": created.get("slug"),
        "status": _status_name(created.get("status")),
        "url": created.get("link"),
        "note": note,
        "cover": "attached" if media_id else ("not found in the media library" if args.get("image_url") else "none"),
    }
    if skipped:
        result["tags_skipped"] = skipped
    if created.get("id") and result["status"] in ("draft", "pending"):
        result["customer_email"] = content_mail.draft_ready(
            site.site_url, args["title"], edit_url=_edit_url(site, created["id"]))
    return json.dumps(result)


def list_posts(site: WordPressSite, _args: dict) -> str:
    rows = site.list_all("/wp/v2/posts", {"status": _LIST_STATUSES, "context": "edit", "_fields": _POST_FIELDS})
    return json.dumps({
        "success": True,
        "posts": [
            {"id": p.get("id"), "title": _title(p), "slug": p.get("slug"),
             "status": _status_name(p.get("status")), "url": p.get("link")}
            for p in rows
        ],
    })


def get_post(site: WordPressSite, args: dict) -> str:
    if not args.get("post_id"):
        raise Refusal("get_post requires 'post_id' (the id or slug of the post).")
    post = _read_post(site, args["post_id"])
    raw = (post.get("content") or {}).get("raw")
    return json.dumps({
        "success": True,
        "id": post.get("id"),
        "title": _title(post),
        "slug": post.get("slug"),
        "status": _status_name(post.get("status")),
        "url": post.get("link"),
        "lang": None,
        "translation_of": None,
        "content": raw,
        "content_hash": content_hash(raw),
        "written_by_agent": AGENT_MARKER in (raw or ""),
        "content_markdown": agent_markdown(raw),
        "revisions": revision_state(site, post),
    })


def _update_payload(site: WordPressSite, args: dict, current: dict, download: Callable[[str], bytes]) -> dict:
    payload: dict[str, Any] = {}
    if args.get("title") is not None:
        payload["title"] = args["title"]
    if args.get("excerpt") is not None:
        payload["excerpt"] = args["excerpt"]
    if args.get("content") is not None:
        payload["content"] = (AGENT_MARKER + "\n" + render_markdown(args["content"], site_hosts(site.site_url))
                              + split_cta((current.get("content") or {}).get("raw") or "")[1])
    if args.get("badges") is not None:
        payload["tags"] = _tag_ids(site, args["badges"])[0]
    media_id = _cover(site, args, download)
    if media_id:
        payload["featured_media"] = media_id
    return payload


def update_blog_post(site: WordPressSite, args: dict, download: Callable[[str], bytes]) -> str:
    """Edit a post in place, never its status. WordPress keeps the previous version itself."""
    if not args.get("post_id"):
        raise Refusal("update_blog_post requires 'post_id'.")
    if args.get("cta_url") is not None or args.get("cta_label") is not None:
        raise Refusal("On WordPress the CTA button is part of the post body; it cannot be changed alone.")
    current = _read_post(site, args["post_id"])
    if AGENT_MARKER not in ((current.get("content") or {}).get("raw") or ""):
        # The whole post, not only its body: its title, excerpt, tags and cover are the
        # owner's words too, and a body may be built with blocks or a page builder that a
        # Markdown body would flatten.
        raise Refusal(
            "This post was written by the site's owner in WordPress, not by an agent, so it is "
            "not edited: not its body, title, excerpt, tags or cover. Nothing was changed. "
            "Report the change to the client as text.")
    if args.get("base_hash") and args["base_hash"] != content_hash((current.get("content") or {}).get("raw")):
        raise Refusal(
            "This post changed after you read it — another agent or the client edited it. Your "
            "edit was NOT applied and nothing was lost. Call get_post again and rewrite the change "
            "over that version. Never re-send the same edit with the old base_hash.")
    before = None
    if args.get("author") in UNDO_REQUIRED_AUTHORS:
        before = check_undoable_edit(site, args, current)
    payload = _update_payload(site, args, current, download)
    if not payload:
        raise Refusal("update_blog_post needs at least one field to change.")
    updated = site.call("POST", f"/wp/v2/posts/{current['id']}", payload, params={"context": "edit"})
    result = {
        "success": True,
        "id": updated.get("id"),
        "slug": updated.get("slug"),
        "status": _status_name(updated.get("status")),
        "fields_changed": sorted(payload.keys()),
        "content_hash": content_hash((updated.get("content") or {}).get("raw")),
        "note": "WordPress keeps the previous version: the owner can restore it from the post's Revisions.",
    }
    if before is not None:
        left = _revision_left(site, updated, before)
        result.update(left)
        result["customer_email"] = content_mail.article_updated(
            site.site_url, _title(updated) or "", split_cta((current.get("content") or {}).get("raw") or "")[0],
            split_cta((updated.get("content") or {}).get("raw") or "")[0], article_url=updated.get("link"),
            edit_url=left["revision_url"] or _edit_url(site, current["id"]))
    return json.dumps(result)


# ── edits that must be undoable (the Content Updater) ───────────────────────

# Authors whose edits of live prose go out only when the owner can restore the version they
# replace: update_blog_post refuses them otherwise. bl-site's equivalent is the site's own
# revision history, which the bl-site prompt checks through content_hash; on WordPress
# content_hash is computed here, so it proves nothing about the site and the tool checks
# the revisions themselves.
UNDO_REQUIRED_AUTHORS = ("content-updater",)
# The tool's own ceiling on how much of a body one update may change. The prompt stops at
# ~25%; the margin is for the word count being an estimate on both sides.
MAX_TOUCHED_RATIO = 0.30
_CTA_TAIL = re.compile(r'\n?<div class="wp-block-buttons">.*</div></div>\n?\s*$', re.DOTALL)
_HTML_TAG = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>|<!--")


def split_cta(raw: str) -> tuple[str, str]:
    """``(body, cta)``: the closing button create_blog_post appends, apart from the text."""
    match = _CTA_TAIL.search(raw or "")
    return ((raw[:match.start()], raw[match.start():]) if match else (raw or "", ""))


def agent_markdown(raw: Optional[str]) -> Optional[str]:
    """The exact Markdown of an agent-written body, or None (the owner's, or not exact)."""
    if not raw or not raw.startswith(AGENT_MARKER):
        return None
    return markdown_source(split_cta(raw[len(AGENT_MARKER):].lstrip("\n"))[0])


def _same_text(a: Optional[str], b: Optional[str]) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


def revision_state(site: WordPressSite, post: dict) -> dict:
    """Whether the version on the site now is one the owner can restore after an edit.

    ``current_saved`` is the guarantee: a revision holds exactly the body there is now, so a
    write leaves it in Entradas → Revisiones. WordPress saves one on every update, unless the
    site turned revisions off (``WP_POST_REVISIONS``), but none when a post is created
    (``wp_save_post_revision_on_insert`` returns for a new post): every agent post that was
    never edited has none yet. ``check_undoable_edit`` seeds that first one.
    """
    raw = (post.get("content") or {}).get("raw")
    try:
        found = site.call("GET", f"/wp/v2/posts/{post['id']}/revisions",
                          params={"context": "edit", "per_page": 10, "_fields": "id,content"})
    except WordPressError as error:
        return {"current_saved": False, "count": 0, "latest_id": None, "error": error.code}
    found = found if isinstance(found, list) else []
    history = ((post.get("_links") or {}).get("version-history") or [{}])[0]
    return {
        "current_saved": any(_same_text((r.get("content") or {}).get("raw"), raw) for r in found),
        "count": int(history.get("count") or len(found)),
        "latest_id": found[0].get("id") if found else None,
    }


def check_undoable_edit(site: WordPressSite, args: dict, current: dict) -> dict:
    """Refuse an edit the owner could not undo or that is not the agent's to make.

    Returns the revision state before the write, to confirm afterwards that one was saved.
    """
    raw = (current.get("content") or {}).get("raw") or ""
    if AGENT_MARKER not in raw:
        raise Refusal(
            "This post was written by the site's owner, not by an agent: on WordPress the Content "
            "Updater changes nothing in it, not even the title. Nothing was changed. Put the "
            "proposed change (current text, new text, why, source) in your report for the owner.")
    if current.get("status") != "publish":
        raise Refusal("This post is not published (it is a draft or awaits review). Nothing was changed.")
    if publish_mode() == "draft":
        raise Refusal(
            "This site's owner chose to review agent writing before it goes live, and WordPress has "
            "no queue for a pending edit of a published post. Nothing was changed. Put the proposed "
            "change in your report for the owner to apply.")
    if args.get("content") is not None:
        if _HTML_TAG.search(args["content"]):
            raise Refusal(
                "'content' must be Markdown, as get_post gives it in content_markdown: HTML here "
                "would be published as visible text. Nothing was changed.")
        if agent_markdown(raw) is None:
            raise Refusal(
                "This post's body is not plain agent Markdown any more (someone edited it in the "
                "block editor, or it holds blocks the agents do not write), so it is not rewritten. "
                "Nothing was changed. Report the proposed change instead.")
        ratio = touched_ratio(split_cta(raw)[0], render_markdown(args["content"]))
        if ratio > MAX_TOUCHED_RATIO:
            raise Refusal(
                f"This edit changes {ratio:.0%} of the body's words: that is a rewrite, not an "
                "update. Nothing was changed. Report that the post needs a rewrite.")
    return _saved_revision(site, current)


def _saved_revision(site: WordPressSite, current: dict) -> dict:
    """The revision state, once WordPress holds the current text; refuses when it cannot.

    A post never edited since it was created has no revision. An update that sends no field
    makes WordPress save one of the text as it is (with no earlier revision it saves without
    comparing), and changes nothing on the page. Revisions turned off save nothing, and the
    edit is refused.
    """
    state = revision_state(site, current)
    if not state["current_saved"] and "error" not in state:
        site.call("POST", f"/wp/v2/posts/{current['id']}", {}, params={"context": "edit"})
        fresh = _read_post(site, str(current["id"]))
        if (fresh.get("content") or {}).get("raw") != (current.get("content") or {}).get("raw"):
            raise Refusal(
                "This post changed while its revision was being saved — the client or another agent "
                "edited it. Your edit was NOT applied. Call get_post again and rewrite the change "
                "over that version.")
        state = revision_state(site, fresh)
    if not state["current_saved"]:
        raise Refusal(
            "WordPress holds no saved revision of this post's current text and did not save one "
            "(revisions are off on this site), so the owner could not undo the edit. Nothing was "
            "changed. Report the proposed change instead.")
    return state


def _revision_left(site: WordPressSite, updated: dict, before: dict) -> dict:
    """The revision this write saved, with the WordPress screen that compares and restores it."""
    after = revision_state(site, updated)
    latest = after.get("latest_id")
    saved = bool(latest) and latest != before.get("latest_id")
    return {
        "revision_saved": saved,
        "previous_revision_id": before.get("latest_id"),
        "revision_url": f"{_admin_url(site)}/revision.php?revision={latest}" if saved else None,
        "note": (
            "Published. WordPress saved this change as a revision: the owner sees the before and "
            "after at revision_url and restores the previous version from Entradas → the post → "
            "Revisiones." if saved else
            "Published, but WordPress reported no new revision for this change. The previous "
            "version is still saved (previous_revision_id): say so in the report."),
    }


# ── what WordPress has instead ──────────────────────────────────────────────

def site_context(site: WordPressSite, _args: dict) -> str:
    """What bl-site prompts read from /api/site/config and /api/products/facets.

    The site's name and tagline, its published pages (the only internal URLs besides posts
    an agent may link), its post categories, and with WooCommerce the shop's categories from
    the public Store API, each with its real URL.
    """
    index = site.index()
    pages = site.list_all("/wp/v2/pages", {"status": "publish", "_fields": "id,slug,title,link"}, max_pages=2)
    categories = site.list_all("/wp/v2/categories", {"hide_empty": "true", "_fields": "name,slug,count,link"},
                               max_pages=1)
    context: dict[str, Any] = {
        "success": True,
        "platform": "wordpress",
        "name": index.get("name"),
        "description": index.get("description"),
        "site_url": (index.get("home") or site.site_url).rstrip("/"),
        "pages": [{"title": (p.get("title") or {}).get("rendered"), "url": p.get("link")} for p in pages],
        "post_categories": [{"name": c.get("name"), "count": c.get("count"), "url": c.get("link")}
                            for c in categories],
        "shop": None,
    }
    if "wc/store/v1" in site.namespaces():
        shop = site.call("GET", "/wc/store/v1/products/categories", params={"per_page": 100})
        context["shop"] = {"categories": [{"name": c.get("name"), "count": c.get("count"), "url": c.get("permalink")}
                                          for c in shop if c.get("count")]}
    return json.dumps(context)


def search_products(site: WordPressSite, args: dict) -> str:
    """Real WooCommerce products for a query (``value``), from the public Store API."""
    query = (args.get("value") or "").strip()
    if not query:
        raise Refusal("search_products requires 'value': the words to search the shop for.")
    if "wc/store/v1" not in site.namespaces():
        return json.dumps({"success": True, "products": [], "note": "This site has no WooCommerce shop."})
    found = site.call("GET", "/wc/store/v1/products", params={"search": query, "per_page": 10})
    products = []
    for product in found:
        prices = product.get("prices") or {}
        minor = int(prices.get("currency_minor_unit") or 2)
        price = int(prices["price"]) / 10 ** minor if str(prices.get("price") or "").isdigit() else None
        products.append({
            "name": product.get("name"),
            "url": product.get("permalink"),
            "price": price,
            "currency": prices.get("currency_code"),
            "in_stock": product.get("is_in_stock"),
            "categories": [c.get("name") for c in product.get("categories") or []],
        })
    return json.dumps({"success": True, "products": products})


def site_manifest(site: WordPressSite, _args: dict) -> str:
    return json.dumps({**manifest(site), "publish_mode": publish_mode()})


def list_translations(_site: WordPressSite, _args: dict) -> str:
    return json.dumps({"success": True, "translations": [],
                       "note": "WordPress site: the agents write no translations here."})


# ── the agent's own ledger (the site is never written) ──────────────────────

# How many unhandled posts list_processed returns, and how far it pages to find them.
_LEDGER_BATCH = 10
_LEDGER_MAX_PAGES = 30


def _ledger_agent(args: dict, action: str) -> str:
    agent = (args.get("author") or "").strip()
    if not ledger.valid_agent(agent):
        raise Refusal(f"{action} requires 'author': your agent name, e.g. 'shorts'.")
    return agent


def list_processed(site: WordPressSite, args: dict) -> str:
    """The published posts not yet in this agent's ledger, oldest first, and how many are.

    Pages through the blog oldest first until it has a batch, so a blog of thousands of
    posts still finds the next one once the oldest are all handled.
    """
    agent = _ledger_agent(args, "list_processed")
    done = ledger.load(agent)
    pending: list[dict] = []
    site.index()
    for page in range(1, _LEDGER_MAX_PAGES + 1):
        rows, headers = site.raw("GET", "/wp/v2/posts", params={
            "status": "publish", "orderby": "date", "order": "asc", "per_page": 100,
            "page": page, "_fields": "id,slug,title,link"})
        for post in rows if isinstance(rows, list) else []:
            if str(post.get("id")) not in done and len(pending) < _LEDGER_BATCH:
                pending.append({"id": post.get("id"), "title": (post.get("title") or {}).get("rendered"),
                                "slug": post.get("slug"), "url": post.get("link")})
        if len(pending) >= _LEDGER_BATCH or page >= int(headers.get("x-wp-totalpages") or 1):
            break
    return json.dumps({
        "success": True,
        "ledger": agent,
        "processed_count": len(done),
        "unprocessed": pending,
        "note": "Published posts only, oldest first. An empty list means every one is done.",
    }, ensure_ascii=False)


def mark_processed(site: WordPressSite, args: dict) -> str:
    """Record a post as handled by this agent, in the profile home. Writes nothing to the site."""
    agent = _ledger_agent(args, "mark_processed")
    if not args.get("post_id"):
        raise Refusal("mark_processed requires 'post_id'.")
    post = _read_post(site, args["post_id"])
    count = ledger.record(agent, int(post["id"]), post.get("slug"), _title(post))
    return json.dumps({
        "success": True,
        "id": post.get("id"),
        "slug": post.get("slug"),
        "ledger": agent,
        "processed_count": count,
        "note": "Recorded in this profile's ledger. Nothing was written to the site.",
    }, ensure_ascii=False)


# Actions that read the site and write only to the profile home.
_LEDGER_ACTIONS: dict[str, Callable[[WordPressSite, dict], str]] = {
    "list_processed": list_processed,
    "mark_processed": mark_processed,
}


_REFUSALS = {
    "propose_edit": (
        "This WordPress site has no proposal queue, so a change that needs the client's approval "
        "cannot be saved for review. Do NOT fall back to update_blog_post; report the proposed "
        "change to the client as text instead."
    ),
    "update_page_text": (
        "On WordPress the pages belong to the site's theme or page builder, and the agents do not "
        "edit them. Nothing was changed. Report the suggested text to the client instead."
    ),
}

_READS: dict[str, Callable[[WordPressSite, dict], str]] = {
    "list_posts": list_posts,
    "list_translations": list_translations,
    "get_post": get_post,
    "site_manifest": site_manifest,
    "site_context": site_context,
    "search_products": search_products,
    **wordpress_products.READS,
}


def run(action: str, args: dict, *, new_post_refusal: Callable[[str, str], Optional[str]],
        download: Callable[[str], bytes], site: Optional[WordPressSite] = None) -> str:
    """Answer one ``bl_site_publish`` call on this profile's WordPress."""
    if action in _REFUSALS:
        raise Refusal(_REFUSALS[action])
    site = site or site_from_profile()
    if action in _READS:
        return _READS[action](site, args)
    if action in _LEDGER_ACTIONS:
        return _LEDGER_ACTIONS[action](site, args)
    if action == "create_blog_post":
        return create_blog_post(site, args, new_post_refusal, download)
    if action == "update_blog_post":
        return update_blog_post(site, args, download)
    if action == "upload_image":
        return upload_image(site, args, download)
    raise Refusal(
        f"Unknown action '{action}'. On WordPress use 'create_blog_post', 'update_blog_post', "
        "'get_post', 'list_posts', 'upload_image', 'site_context', 'site_focus', 'search_products' or 'site_manifest'."
    )
