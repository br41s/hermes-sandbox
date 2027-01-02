"""Publishing tool for rented agents working on a bl-site-package client site.

bl-site-package (the productized website sold/rented to clients) has no
per-client git repo — every instance shares one codebase, and a client's
actual content (page text, blog posts) lives in that instance's own SQLite
DB, editable only through its JWT-protected panel API. Agents rented out
to a client (Content Gap Hunter, SEO/GEO On-Site, etc.) publish through
this tool instead of the git+PR flow the biglobster.top-native agents use.

Credentials are resolved from the *profile* the cron job runs under
(``BL_SITE_URL`` / ``BL_SITE_PANEL_PASSWORD`` in that profile's .env),
via the same per-profile env resolution every other credential in this
codebase uses (see tools/xai_http.py) — so a client's own profile only
ever holds that client's own site URL and panel password, never another
client's.
"""

import base64
import json
import os
import re
from typing import Any, Optional, cast

import urllib.error
import urllib.request
from urllib.parse import urlparse

from tools import content_mail, seo_onsite, stray_script
from tools.bl_site_client import _jwt_cache, cached_token, request_json
from tools.site_adapters import configured_platform, platform_refusal, publish_mode
from tools.site_adapters import bl_site as bl_site_adapter
from tools.site_adapters import wordpress_publish, wordpress_seo, writing_pace

# Cap on the image we'll pull from FAL before base64-ing it into the upload
# body. The bl-site endpoint re-encodes to WebP and enforces its own 10 MB
# decoded limit; this is the client-side guard so a surprise huge file doesn't
# get read fully into memory here first.
_MAX_IMAGE_BYTES = 12 * 1024 * 1024

# create_blog_post goes live on return with nobody reading it first, and every
# prompt that calls it (gap-hunter, product-articles, site-setup,
# onboarding-content) asks for 1,200+ words. Those prompts told the model to
# "count approximately" before publishing; models miscount words, so a short
# post went out as readily as a long one. This is the count.
MIN_BLOG_POST_WORDS = 1200
_WORD_RE = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")


def _visible_text(md: str) -> str:
    """What a reader sees: link and image targets and HTML tags are not text."""
    text = re.sub(r"\]\([^)]*\)", "]", md)
    return re.sub(r"<[^>]+>", " ", text)


def _markdown_word_count(md: str) -> int:
    return len(_WORD_RE.findall(_visible_text(md)))


# A percentage is the figure a model most readily states from memory, and on a
# live post nobody checks it afterwards. The prompts ask for a link to the
# primary source beside every figure; this is the one part of that rule a tool
# can check without judging the source: a post with percentages and no link
# off the client's own site cannot be citing anything. It does not look at
# prices or counts, which a product guide takes from the client's catalogue.
_PERCENT_RE = re.compile(r"\d[\d.,]*\s?%")
_LINK_TARGET_RE = re.compile(r"\]\((https?://[^)\s]+)|href=[\"'](https?://[^\"']+)", re.IGNORECASE)


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _unsourced_percentages(md: str, site_url: str) -> list[str]:
    """Percentages in a post that links to nothing outside the client's site."""
    figures = [m.strip() for m in _PERCENT_RE.findall(_visible_text(md))]
    if not figures:
        return []
    own = _host(site_url)
    # A link inside an HTML comment is not on the page, and a target with no
    # host is not a source: both fail closed.
    linked = re.sub(r"<!--.*?-->", "", md, flags=re.DOTALL)
    for target in _LINK_TARGET_RE.findall(linked):
        host = _host(target[0] or target[1])
        if host and host != own:
            return []
    return figures


def _new_post_refusal(content: str, site_url: str) -> Optional[str]:
    """Why a new post may not go live, or None. Every check runs before the POST."""
    over_pace = writing_pace.refusal()
    if over_pace:
        return over_pace
    words = _markdown_word_count(content)
    if words < MIN_BLOG_POST_WORDS:
        return (
            f"create_blog_post refused: content is {words} words, minimum "
            f"{MIN_BLOG_POST_WORDS}. Nothing was published. Deepen the weakest "
            "section with real, sourced material (never filler), or do not "
            "publish this run and report it as your prompt says."
        )
    unsourced = _unsourced_percentages(content, site_url)
    if unsourced:
        return (
            f"create_blog_post refused: the post states {', '.join(unsourced[:3])} "
            "but links to no source outside this site. Nothing was published. "
            "Link each percentage inline to the primary document it comes from "
            "(the report, the regulator, the manufacturer), or rewrite the "
            "sentence without the number. Never keep a figure you cannot link."
        )
    return None


def _download_bytes(url: str) -> bytes:
    """Get image bytes from what image_generate returned — a URL or a local path.

    FAL-backed models return a hosted URL; other providers (e.g. the
    OpenRouter image_gen plugin) download the result themselves and return
    a local file path instead (see plugins/image_gen/openrouter). Handle
    both so the cover-image flow works regardless of which image_gen
    provider a profile is configured for.

    Streams up to _MAX_IMAGE_BYTES + 1 so an oversized response is rejected
    without buffering it all. Raises RuntimeError on transport/size errors.
    """
    if url.startswith("http://") or url.startswith("https://"):
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read(_MAX_IMAGE_BYTES + 1)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"HTTP {e.code} fetching image from {url}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Could not fetch image from {url}: {e.reason}") from e
    else:
        try:
            with open(url, "rb") as f:
                data = f.read(_MAX_IMAGE_BYTES + 1)
        except OSError as e:
            raise RuntimeError(f"Could not read local image file {url}: {e}") from e
    if not data:
        raise RuntimeError(f"Image source returned no data: {url}")
    if len(data) > _MAX_IMAGE_BYTES:
        raise RuntimeError("Image exceeds the 12 MB upload limit")
    return data


def _get_site_credentials() -> tuple[Optional[str], Optional[str]]:
    from hermes_cli.config import get_env_value

    url = (get_env_value("BL_SITE_URL") or "").strip().rstrip("/")
    password = (get_env_value("BL_SITE_PANEL_PASSWORD") or "").strip()
    return url or None, password or None


def _get_automation_key() -> Optional[str]:
    """Shared secret this client's site accepts to skip Turnstile on login.

    Optional: a site with no Turnstile configured (or one this profile has
    no key for) never sends the header, and login works exactly as before.

    One fleet-wide value, so it is read from the service env and never from the
    profile's ``.env``, which a rental's terminal can read (env_pins.TENANT_EXCLUDE).
    """
    return os.environ.get("BL_SITE_AUTOMATION_KEY", "").strip() or None


def _http_json(
    method: str,
    url: str,
    body: Optional[dict] = None,
    token: Optional[str] = None,
    headers: Optional[dict] = None,
    timeout: Optional[float] = None,
) -> dict:
    # `timeout` is only forwarded when a caller asks for a longer wait (a
    # translation makes one model call per language); every other request sends
    # exactly what it always did, with the client's own 15s default.
    extra = {} if timeout is None else {"timeout": timeout}
    return request_json(method, url, token=token, body=body, headers=headers, raw_errors=True, **extra)


def _get_jwt(site_url: str, password: str) -> str:
    def login() -> str:
        headers = {}
        automation_key = _get_automation_key()
        if automation_key:
            headers["X-Automation-Key"] = automation_key
        result = _http_json(
            "POST", f"{site_url}/api/auth/login", {"password": password}, headers=headers or None
        )
        token = result.get("token")
        if not token:
            raise RuntimeError(f"Login to {site_url} did not return a token: {result}")
        return token

    return cached_token(site_url, login)


# The site translates itself now (bl-site-package >= 1.36.0): a post or a page
# text is written in the site's default language and the site produces the
# others with one model call per language, in parallel. These are the codes it
# can translate to — the same set as resolveLanguages() in bl-site-package
# src/i18n/languages.js. Anything else ("it") has no translation to write to,
# so a site listing only it is effectively single-language.
_SUPPORTED_LANGS = ("es", "de", "en", "fr")
_DEFAULT_LANG = "es"

# One model call per language, in parallel: the site's own timeout is generous,
# and a client answering before two minutes have passed gives up on a
# translation that is still going.
_TRANSLATE_TIMEOUT = 180

_TRANSLATE_UNAVAILABLE = "site has no translation endpoint (needs bl-site-package >= 1.36.0)"
_TRANSLATE_NO_KEY = "the site has no OpenRouter key, so nothing was translated"

# Only the agent that rewrites live prose re-translates. Link fixes and inline
# SVG infographics are applied to the original only: re-translating an
# infographic would risk breaking its validated SVG.
RETRANSLATE_AUTHORS = {"content-updater"}


def _live_languages(config: dict) -> list[str]:
    """The site's live languages: default first, then site_languages, deduplicated.

    Mirrors resolveLanguages() in bl-site-package src/i18n/languages.js, so the
    tool and the site agree on what "multi-language" means.
    """
    default = str(config.get("default_language") or "").strip().lower()
    languages = [default if default in _SUPPORTED_LANGS else _DEFAULT_LANG]
    for code in str(config.get("site_languages") or "").split(","):
        code = code.strip().lower()
        if code in _SUPPORTED_LANGS and code not in languages:
            languages.append(code)
    return languages


def _site_languages(site_url: str, token: str) -> Optional[list[str]]:
    """The languages the site serves, or None when its config cannot be read.

    The config endpoint is public; reading it is the only way to know whether
    this site translates at all. None is not an error — the write still goes
    through, and the agent gets a warning instead of a language list.
    """
    try:
        return _live_languages(_http_json("GET", f"{site_url}/api/site/config", token=token))
    except Exception:  # health: allow BLE001 -- an unreadable config is a warning, not a failed write
        return None


def _translate(
    site_url: str,
    token: str,
    path: str,
    body: dict,
    languages: list[str],
) -> dict:
    """Ask the site to translate what was just written, and summarise what it did.

    Never raises: the write already happened and is reported as done whatever
    the translation does. A site too old to have the endpoint, one with no
    OpenRouter key, a timeout or a per-language failure all come back as
    `failed` for the agent to read — the original is on the site either way.
    """
    try:
        result = _http_json(
            "POST",
            f"{site_url}{path}",
            body,
            token=token,
            timeout=_TRANSLATE_TIMEOUT,
        )
    except Exception as exc:  # health: allow BLE001 -- the write already happened; every failure is reported
        message = str(exc)
        if "HTTP 404" in message or "HTTP 405" in message:
            return {"languages": languages, "failed": _TRANSLATE_UNAVAILABLE}
        if "no_api_key" in message:
            return {"languages": languages, "failed": _TRANSLATE_NO_KEY}
        return {"languages": languages, "failed": message[:200]}
    # `created`/`updated` are posts, `translated` is page text; skipped entries
    # are keys with nothing to translate (a URL, a number), not failures.
    done = [
        entry.get("lang")
        for key in ("created", "updated", "translated")
        for entry in (result.get(key) or [])
        if entry.get("lang")
    ]
    failed = [
        {"lang": entry.get("lang"), "error": entry.get("error")}
        for entry in (result.get("failed") or [])
    ]
    return {"languages": languages, "done": done, "failed": failed}


def _translation_warning(summary: dict, subject: str, retry: str) -> Optional[str]:
    """One English sentence naming the languages the site does not have yet.

    Worded so the agent reports the gap instead of repeating the write: the
    original is already live and publishing it twice is worse than a missing
    translation.
    """
    failed = summary.get("failed")
    if not failed:
        return None
    origin = (summary.get("languages") or [_DEFAULT_LANG])[0]
    if isinstance(failed, str):
        detail = f"its translation failed: {failed}"
    else:
        detail = "its translation failed for " + ", ".join(
            f"{entry.get('lang')} ({entry.get('error')})" for entry in failed
        )
    return (
        f"{subject} in {origin}, but {detail}. Tell the site owner which "
        f"languages are missing; {retry}."
    )


def _add_translations(
    out: dict,
    site_url: str,
    token: str,
    langs: Optional[list[str]],
    path: Optional[str],
    body: dict,
    subject: str,
    retry: str,
) -> None:
    """Translate the write that just succeeded, and record it in `out`.

    `path` is None when the write returned nothing to translate (no new post
    id); `langs` is None when the site's config could not be read. Neither is an
    error: the content is on the site, and `out` says what is missing.
    """
    if langs is None:
        out["translation_warning"] = (
            "Could not read the site's languages, so translations were not checked."
        )
        return
    if path is None or len(langs) < 2:
        return
    summary = _translate(site_url, token, path, body, langs)
    out["translations"] = summary
    warning = _translation_warning(summary, subject, retry)
    if warning:
        out["translation_warning"] = warning


def _retranslate_edit(
    out: dict, site_url: str, token: str, post_id: Optional[str], author: Optional[str]
) -> None:
    """Refresh an edited post's translations — only for the agent that rewrites prose.

    Link fixes and inline SVG infographics are applied to the original only:
    re-translating an infographic would risk breaking its validated SVG, so every
    other author keeps today's behaviour and never reads the site's languages.
    """
    if author in RETRANSLATE_AUTHORS:
        _add_translations(
            out,
            site_url,
            token,
            _site_languages(site_url, token),
            f"/api/blog/posts/{post_id}/translate",
            {"refresh": True},
            "The post is live",
            "do not write it again",
        )


def _site_notify(site_url: str, token: str):
    """The site's own mail to its owner, for a profile BigLobster's account cannot write to."""
    def notify(subject: str, body: str) -> dict:
        try:
            result = _http_json("POST", f"{site_url}/api/site/notify",
                                {"subject": subject, "body_markdown": body}, token=token)
        except RuntimeError as exc:
            return {"sent": False, "error": str(exc)[:200]}
        return {"sent": bool(result.get("success")), "error": None}
    return notify


def _announce_draft(out: dict[str, Any], site_url: str, token: str, title: str) -> None:
    """E-mail the customer that a new post waits for them; a post published live needs none."""
    if out["status"] != "draft" or not out.get("id"):
        return
    out["customer_email"] = content_mail.draft_ready(
        site_url, title, languages=(out.get("translations") or {}).get("done"),
        fallback=_site_notify(site_url, token))


def _post_before_edit(site_url: str, token: str, post_id: str, author: Optional[str]) -> dict:
    """The post an announced edit is about to change: the customer's e-mail quotes its old text
    and links the public address the site gives (never one rebuilt from the slug)."""
    if author not in content_mail.ANNOUNCED_AUTHORS:
        return {}
    try:
        return _http_json("GET", f"{site_url}/api/blog/posts/{post_id}", token=token) or {}
    except RuntimeError:
        return {}  # the e-mail goes out without the link and the before and after


def _announce_edit(out: dict, site_url: str, token: str, author: Optional[str],
                   before: dict, row: dict) -> None:
    """E-mail the customer when an agent rewrote a live article (tools/content_mail.py)."""
    if author not in content_mail.ANNOUNCED_AUTHORS or row.get("status") != "published":
        return
    path = before.get("url")
    out["customer_email"] = content_mail.article_updated(
        site_url, row.get("title") or "", before.get("content"), row.get("content"),
        article_url=f"{site_url}{path}" if path else None,
        fallback=_site_notify(site_url, token))


def _upload_image(site_url: str, token: str, image_url: Optional[str], image_base64: Optional[str]) -> str:
    """Store an image on the client's site and get back its public URL, so it can be attached
    as a blog cover (create_blog_post image_url) or a page image (update_page_text on a
    page_*_image field).

    Preferred input is ``image_url``, the hosted URL that image_generate returns: its bytes are
    fetched and base64-encoded here (never dragging the base64 through the agent's context),
    then sent to the site's upload endpoint, which re-encodes to optimized WebP.
    ``image_base64`` is accepted for direct-byte callers.
    """
    if not image_base64:
        if not image_url:
            raise RuntimeError("upload_image requires 'image_url' (or 'image_base64').")
        image_base64 = base64.b64encode(_download_bytes(image_url)).decode("ascii")
    result = _http_json("POST", f"{site_url}/api/site/upload-image", {"image_base64": image_base64}, token=token)
    if not result.get("url"):
        raise RuntimeError(f"Upload did not return a URL: {result}")
    return json.dumps({"success": True, "url": result.get("url")})


def _update_page_text(site_url: str, token: str, field: str, value: str) -> str:
    """Save one page-text field, then have the site translate it if it has to."""
    langs = _site_languages(site_url, token)
    result = _http_json(
        "POST",
        f"{site_url}/api/site/texts",
        {field: value},
        token=token,
    )
    saved = {"success": bool(result.get("success")), "field": field}
    _add_translations(
        saved,
        site_url,
        token,
        langs,
        "/api/site/texts/translate",
        {"keys": [field]},
        "The text is saved",
        "do not save it again",
    )
    return json.dumps(saved)


def _list_posts(site_url: str, token: str, translations: bool) -> str:
    """List the site's posts, or only the translation rows it wrote itself.

    Authenticated, unlike a plain GET /api/blog/posts — returns drafts too.
    Agents never create drafts (create_blog_post only publishes); these are the
    client's own, written in the panel and not yet published. Agents still have
    to see them, or they would rewrite a topic the client already has in
    progress.
    """
    result = _http_json("GET", f"{site_url}/api/blog/posts", token=token)
    if translations:
        # The Translation Reviewer is the only agent that edits translation
        # rows; every other agent works on originals and the site writes the
        # translations. So this is the complement of list_posts' filter.
        rows = [p for p in result.get("posts", []) if p.get("translation_of") is not None]
        return json.dumps({
            "success": True,
            "translations": [
                {
                    "id": p.get("id"),
                    "title": p.get("title"),
                    "slug": p.get("slug"),
                    "status": p.get("status"),
                    "lang": p.get("lang"),
                    "translation_of": p.get("translation_of"),
                    "content_hash": p.get("content_hash"),
                    "created_at": p.get("created_at"),
                    "updated_at": p.get("updated_at"),
                }
                for p in rows
            ],
        })
    # Translation rows are the site's own output, not source material:
    # an agent that found them here would rewrite a translation and
    # leave the original behind. The site translates the originals.
    posts = [p for p in result.get("posts", []) if p.get("translation_of") is None]
    return json.dumps({
        "success": True,
        "posts": [
            {
                "id": p.get("id"),
                "title": p.get("title"),
                "slug": p.get("slug"),
                "status": p.get("status"),
                "cta_url": p.get("cta_url"),
                "image_url": p.get("image_url"),
            }
            for p in posts
        ],
    })


def _site_manifest(site_url: str, token: str) -> str:
    """What this site can do (revisions, translations, catalogue, which pages are real…),
    in the shape every platform adapter returns, plus this profile's publish mode."""
    manifest = bl_site_adapter.manifest(site_url, token, _http_json)
    return json.dumps({**manifest, "publish_mode": publish_mode()})


def _get_post(site_url: str, token: str, post_id: Optional[str]) -> str:
    """Full row for ONE post, including ``content`` — which list_posts deliberately omits
    to keep its listing small. The infographic agent needs the real body to find its
    insertion anchor and to check whether it already carries the sentinel."""
    if not post_id:
        raise RuntimeError("get_post requires 'post_id' (the id or slug of the post).")
    result = _http_json("GET", f"{site_url}/api/blog/posts/{post_id}", token=token)
    return json.dumps({
        "success": True,
        "id": result.get("id"),
        "title": result.get("title"),
        "slug": result.get("slug"),
        "status": result.get("status"),
        # A translation row names the original it came from and the
        # language it is in; the reviewer needs both to compare it
        # against the original and to rewrite it in place.
        "lang": result.get("lang"),
        "translation_of": result.get("translation_of"),
        "content": result.get("content"),
        # The fingerprint of the body you are about to read. Pass it
        # back as `base_hash` on update_blog_post or propose_edit and
        # the site refuses the write if someone else changed the post
        # in between, instead of silently discarding their work.
        "content_hash": result.get("content_hash"),
    })


# Read-only actions: (site_url, token, post_id) -> JSON. Looked up by name at call time, so
# a test that patches _list_posts or _http_json still reaches the patched function.
_READ_ACTIONS = {
    "list_posts": lambda site_url, token, _post_id: _list_posts(site_url, token, translations=False),
    "list_translations": lambda site_url, token, _post_id: _list_posts(site_url, token, translations=True),
    "site_manifest": lambda site_url, token, _post_id: _site_manifest(site_url, token),
    "get_post": lambda site_url, token, post_id: _get_post(site_url, token, post_id),
    "site_context": lambda site_url, _token, _post_id: _site_config(site_url),
}


def _site_config(site_url: str) -> str:
    """The site's PUBLIC config (``GET /api/site/config`` without a token): company, sector,
    legal and business data, every page field and the languages. Read without the panel token on
    purpose: the authenticated answer adds settings an agent has no use for. Until 2026-12-21 a
    bl-site agent had to fetch this over the shell, so the Site Launch job, which has no terminal,
    could not read the site it was filling (bl-prueba-smart, nothing published).

    ``old_site_url`` is added from the profile (``OLD_SITE_URL``), "" when the customer has none: an
    agent with no shell cannot read a variable, and Site Launch guessed another site (2027-01-02)."""
    from hermes_cli.config import get_env_value  # health: allow PLC0415 -- same lazy import as the site address above, loading the tool stays light

    config = _http_json("GET", f"{site_url}/api/site/config")
    return json.dumps({**config, "old_site_url": (get_env_value("OLD_SITE_URL") or "").strip()})


def _new_post_status() -> tuple[str, str, str]:
    """``(status, note for the agent, subject for a translation warning)`` of a new post.

    SITE_PUBLISH_MODE=draft (chosen by the customer when connecting) leaves the post for
    the owner to publish from their panel. Unset is "live", exactly what every rental has
    always done.
    """
    if publish_mode() == "draft":
        return (
            "draft",
            "Saved as a DRAFT, not live: this site's owner reviews and publishes new posts "
            "from their panel (Blog). Do not create it again, and do not link to it from "
            "other posts until it is published.",
            "The post is saved as a draft",
        )
    return "published", "Published immediately — live on the blog now.", "The post is live"


def _profile_site() -> tuple[Optional[str], Optional[str], Optional[str]]:
    """``(site_url, password, None)``, or a refusal as the third item.

    Refused when the profile's platform has no adapter (before any request) or when
    the profile has no site credentials.
    """
    unsupported = platform_refusal("bl_site_publish")
    if unsupported:
        return None, None, unsupported
    site_url, password = _get_site_credentials()
    if not site_url or not password:
        return None, None, (
            "BL_SITE_URL and/or BL_SITE_PANEL_PASSWORD are not set for this profile. "
            "This tool only works when run under a client's dedicated profile."
        )
    return site_url, password, None


def _without_panel(action: str) -> bool:
    """Whether the call never signs in to a bl-site panel: a WordPress profile, or
    ``site_focus``, which reads this profile's own files on every platform."""
    return action == "site_focus" or configured_platform() == "wordpress"


# The actions that save text a visitor or the owner reads, on every platform.
_TEXT_ACTIONS = {"create_blog_post", "update_blog_post", "propose_edit", "update_page_text", "set_meta_description"}


def _stray_script_refusal(action: str, texts: tuple[Any, ...], post_id: Optional[str]) -> Optional[str]:
    """Why this text may not be saved: letters of another alphabet in it (tools/stray_script.py).

    What the site or the post already says is allowed, so an edit never has to remove the
    customer's own words; ``badges`` may arrive as a list. The site is read only when
    something was found: a clean write makes no extra request.
    """
    text = "\n".join(t if isinstance(t, str) else json.dumps(t, ensure_ascii=False) for t in texts if t)
    if action not in _TEXT_ACTIONS or not stray_script.passages(text):
        return None
    reads = [bl_site_publish("site_context")] + ([bl_site_publish("get_post", post_id=post_id)] if post_id else [])
    known = "\n".join(json.dumps(json.loads(read), ensure_ascii=False) for read in reads)
    found = stray_script.passages(text, known)
    return f"{action} refused: {stray_script.refusal(found)}" if found else None


def _publish_wordpress(action: str, args: dict, tool_error) -> str:
    """The same call on a ``SITE_PLATFORM=wordpress`` profile (tools/site_adapters/wordpress_publish.py),
    and ``site_focus`` on any.

    The new-post checks (minimum length, a source for every percentage) are this module's
    and apply on every platform alike.
    """
    try:
        if action == "site_focus":
            return writing_pace.focus()
        if action in wordpress_seo.ACTIONS:
            return wordpress_seo.run(action, args)
        return wordpress_publish.run(action, args, new_post_refusal=_new_post_refusal, download=_download_bytes)
    except RuntimeError as e:
        return tool_error(str(e))


def bl_site_publish(
    action: str,
    title: Optional[str] = None,
    content: Optional[str] = None,
    excerpt: Optional[str] = None,
    field: Optional[str] = None,
    value: Optional[str] = None,
    cta_url: Optional[str] = None,
    cta_label: Optional[str] = None,
    image_url: Optional[str] = None,
    image_alt: Optional[str] = None,
    image_base64: Optional[str] = None,
    post_id: Optional[str] = None,
    badges: Optional[str] = None,
    base_hash: Optional[str] = None,
    reason: Optional[str] = None,
    evidence: Optional[str] = None,
    author: Optional[str] = None,
    old_url: Optional[str] = None,
    new_url: Optional[str] = None,
) -> str:
    from tools.registry import tool_error

    stray = _stray_script_refusal(
        action, (title, content, excerpt, value, cta_label, image_alt, badges, reason), post_id)
    if stray:
        return tool_error(stray)
    if _without_panel(action):
        return _publish_wordpress(action, {
            "title": title, "content": content, "excerpt": excerpt, "value": value,
            "cta_url": cta_url, "cta_label": cta_label, "image_url": image_url,
            "image_alt": image_alt, "image_base64": image_base64, "post_id": post_id,
            "badges": badges, "base_hash": base_hash, "author": author, "old_url": old_url, "new_url": new_url,
        }, tool_error)
    site_url, password, refusal = _profile_site()
    if refusal:
        return tool_error(refusal)
    site_url = cast(str, site_url)  # set whenever there is no refusal

    try:
        token = _get_jwt(site_url, password)

        if action == "upload_image":
            return _upload_image(site_url, token, image_url, image_base64)

        if action == "create_blog_post":
            if not title or not content:
                return tool_error("create_blog_post requires 'title' and 'content'.")
            refusal = _new_post_refusal(content, site_url)
            if refusal:
                return tool_error(refusal)
            status, note, subject = _new_post_status()
            payload = {"title": title, "content": content, "excerpt": excerpt or "", "status": status}
            if cta_url:
                payload["cta_url"] = cta_url
                payload["cta_label"] = cta_label or "Ver ficha original"
            if image_url:
                payload["image_url"] = image_url
                if image_alt:
                    payload["image_alt"] = image_alt
            if badges:
                payload["badges"] = badges
            # Read before the write: a multi-language site needs the new post
            # translated on the site right after it exists. Public and
            # harmless, and a single-language site sees no other difference.
            langs = _site_languages(site_url, token)
            result = _http_json(
                "POST",
                f"{site_url}/api/blog/posts",
                payload,
                token=token,
            )
            new_id = result.get("id")
            writing_pace.record(new_id, result.get("slug"), title)
            published: dict[str, Any] = {
                "success": True,
                "id": new_id,
                "slug": result.get("slug"),
                "status": status,
                "note": note,
            }
            # A translation copies its original's status, so in draft mode the
            # translations are drafts too, listed beside the original in the panel.
            _add_translations(
                published,
                site_url,
                token,
                langs,
                f"/api/blog/posts/{new_id}/translate" if new_id else None,
                {"refresh": False},
                subject,
                "do not create the post again",
            )
            _announce_draft(published, site_url, token, title)
            return json.dumps(published)

        read = _READ_ACTIONS.get(action)
        if read:
            return read(site_url, token, post_id)

        if action == "update_page_text":
            if not field or value is None:
                return tool_error("update_page_text requires 'field' and 'value'.")
            return _update_page_text(site_url, token, field, value)

        if action == "update_blog_post":
            # Edits an EXISTING post in place. `status` is never sent: the API
            # COALESCEs omitted fields, so a published post STAYS published
            # (CEO decision — an infographic must never pull a live article
            # down for re-review) and a draft stays a draft.
            if not post_id:
                return tool_error("update_blog_post requires 'post_id'.")
            payload = {}
            for key, val in (
                ("title", title), ("content", content), ("excerpt", excerpt),
                ("cta_url", cta_url), ("cta_label", cta_label),
                ("image_url", image_url), ("image_alt", image_alt),
                ("badges", badges),
            ):
                if val is not None:
                    payload[key] = val
            if not payload:
                return tool_error("update_blog_post needs at least one field to change.")
            # Optional, and only meaningful if you actually read the post this
            # run: it is the `content_hash` get_post gave you. With it, a post
            # someone else edited in the meantime comes back as a refusal you
            # can act on. Without it the write still goes through, exactly as
            # it did before this parameter existed.
            if base_hash:
                payload["base_hash"] = base_hash
            # Stamps the revision this write supersedes, so the client's
            # Blog -> Historial shows "Agente: content-updater" instead of
            # attributing the change to them. A self-declared label, never an
            # identity: every agent on a rented site logs in with the same
            # panel password and the server cannot tell them apart.
            if author:
                payload["author"] = author
            before = _post_before_edit(site_url, token, post_id, author)
            try:
                result = _http_json(
                    "PUT",
                    f"{site_url}/api/blog/posts/{post_id}",
                    payload,
                    token=token,
                )
            except RuntimeError as exc:
                if "HTTP 409" in str(exc):
                    return tool_error(
                        "This post changed after you read it — another agent or the client "
                        "edited it. Your edit was NOT applied and nothing was lost. Call "
                        "get_post again, check your findings still hold against the new body, "
                        "and rewrite the change over that version. Never re-send the same edit "
                        f"with the old base_hash. Server said: {exc}"
                    )
                raise
            updated = {
                "success": bool(result.get("success")),
                "id": result.get("id"),
                "slug": result.get("slug"),
                "status": result.get("status"),
                "fields_changed": sorted(payload.keys()),
                # The site's PUT returns the full row, so this is the
                # fingerprint of the body that landed. Record it: an agent that
                # edited a translation row can later notice the site
                # re-translated the row over its edit.
                "content_hash": result.get("content_hash"),
            }
            # Only the agent that rewrites live prose refreshes the
            # translations; the site holds its own copy of every language. The
            # languages are read after the write so a single-language site
            # keeps exactly today's request sequence.
            _retranslate_edit(updated, site_url, token, post_id, author)
            _announce_edit(updated, site_url, token, author, before, result)
            return json.dumps(updated)

        if action == "propose_edit":
            # Submit a rewrite for a human to approve instead of publishing it.
            #
            # This is the only write path on this site that does NOT reach the
            # public page on the agent's own say-so. It exists because some
            # claims are not the agent's to change unattended however good its
            # sources are — a price, a legal threshold, a guarantee period. The
            # proposal sits in the client's panel until someone applies it.
            if not post_id:
                return tool_error("propose_edit requires 'post_id'.")
            if not base_hash:
                return tool_error(
                    "propose_edit requires 'base_hash' — the 'content_hash' from the get_post "
                    "call you read this post with. A proposal waits in a queue, so it has to "
                    "record which version it was written against."
                )
            payload = {"base_hash": base_hash}
            for key, val in (("title", title), ("content", content), ("excerpt", excerpt)):
                if val is not None:
                    payload[key] = val
            if not payload.keys() - {"base_hash"}:
                return tool_error("propose_edit needs at least one of title, content or excerpt.")
            if reason:
                payload["reason"] = reason
            if evidence:
                # The site validates this is JSON and bounds its size; sending
                # it as a string keeps the agent from having to build a nested
                # object in a tool call.
                payload["evidence"] = evidence
            try:
                result = _http_json(
                    "POST",
                    f"{site_url}/api/blog/posts/{post_id}/propose",
                    payload,
                    token=token,
                )
            except RuntimeError as exc:
                if "HTTP 409" in str(exc):
                    return tool_error(
                        "This post changed after you read it, so the proposal was not saved. "
                        "Call get_post again and rewrite it against the current body. "
                        f"Server said: {exc}"
                    )
                if "HTTP 404" in str(exc):
                    return tool_error(
                        "This site does not have the proposal endpoint — it is running a "
                        "bl-site-package older than 1.8.0. Do NOT fall back to "
                        "update_blog_post for a change that needed review; report it to the "
                        f"client as text instead. Server said: {exc}"
                    )
                raise
            return json.dumps({
                "success": True,
                "edit_id": result.get("id"),
                "status": "pending",
                "note": (
                    "Saved as a proposal. It is NOT on the live site and will not appear "
                    "until the client approves it in their panel."
                ),
            })

        return tool_error(
            f"Unknown action '{action}'. Use 'create_blog_post', 'update_blog_post', "
            "'propose_edit', 'update_page_text', 'get_post', 'list_posts', "
            "'list_translations', 'upload_image', 'site_manifest', 'site_context' or 'site_focus'. "
            "('search_products' (and the SEO reads 'seo_inventory', 'get_page', 'sitemap', 'fix_link', "
            "'set_meta_description') are for WordPress sites; here read /api/products instead.)"
        )
    except RuntimeError as e:
        return tool_error(str(e))


BL_SITE_PUBLISH_SCHEMA = {
    "name": "bl_site_publish",
    "description": (
        "Publish content to the bl-site-package client site this profile is dedicated to. "
        "Use action='create_blog_post' to publish a new blog article immediately — it goes live "
        "on the client's blog right away, no draft/review step, unless this site's owner chose to "
        "review new posts first: then it is saved as a draft for them, and the result's 'status' "
        "and 'note' say so. "
        "Use action='update_page_text' to directly update one page-text field (e.g. "
        "'page_servicios_desc') — this applies immediately, no draft step, matching how the "
        "client's own built-in agent already edits page text. "
        "Use action='list_posts' to list ALL existing posts (drafts included) — use this to "
        "check what's already been created before writing new ones, so you don't duplicate "
        "a post the client hasn't published yet (a plain unauthenticated GET only returns "
        "published posts and will miss your own prior drafts). "
        "Use action='list_translations' to list the blog posts the site machine-translated "
        "into its other languages (each with lang, translation_of = the original's id, and "
        "content_hash); list_posts never shows them. "
        "Use action='get_post' with 'post_id' to read ONE post in full, including its 'content' "
        "body (list_posts omits the body). "
        "Use action='update_blog_post' with 'post_id' to edit an EXISTING post in place, passing "
        "only the fields you want to change. It never changes publication status: a published post "
        "stays published and a draft stays a draft. "
        "Use action='propose_edit' with 'post_id' and 'base_hash' to submit a rewrite of an "
        "existing post for the CLIENT to approve — it is saved as a pending proposal and does "
        "NOT appear on the live site until a human applies it in the panel. Use this instead of "
        "update_blog_post for any change a client would want to see before it goes public "
        "(prices, legal thresholds, guarantees, anything about their own business you did not "
        "read off their own site). "
        "Use action='upload_image' to store an image on the site and get back its public URL. "
        "Pass the 'image_url' that image_generate returned; this tool fetches and uploads it "
        "(the site re-encodes to optimized WebP). Attach the returned URL as a blog cover "
        "(create_blog_post 'image_url' + 'image_alt') or a page image (update_page_text on a "
        "'page_<name>_image' field, with 'page_<name>_image_alt' for its alt text). "
        "Use action='site_manifest' to read what this site can do: its live languages, which "
        "pages are real, and capabilities such as 'revisions', 'translations', 'products', "
        "'inline_svg' and 'test_mode', plus 'publish_mode' ('live' or 'draft'). Read-only. "
        "On a bl-site site, action='site_context' returns its public config: company, sector, legal "
        "and business data, every page_* field (empty = not written yet) and default_language / "
        "site_languages, plus old_site_url: the website the customer had before ('' = none). Read-only. "
        "On every site, action='site_focus' returns how many new posts this site may still get this week "
        "('pace': one limit shared by all its agents), what the customer wants to be found for ('topics') "
        "and the pages Google already shows with their searches ('google'). Call it before writing or "
        "choosing a post. Read-only. "
        "On a WordPress site (site_manifest 'platform' = 'wordpress') two more read-only actions "
        "replace the site's own API: action='site_context' returns its name, published pages, "
        "post categories and shop categories, each with its real URL; action='search_products' "
        "with 'value' = search words returns real WooCommerce products. For the shop's catalogue: "
        "action='product_facets' lists its categories (slug, count, URL); action='list_products' with "
        "'value' = a category slug returns its products in stock (id, slug, URL, photo); "
        "action='get_product' with 'post_id' = a product id or slug returns one product in full "
        "(description, attributes, photos); action='list_guides' lists the posts an agent wrote, each "
        "with its CTA product URL. There, update_page_text "
        "and propose_edit are refused, and update_blog_post rewrites only posts an agent wrote. "
        "Also on WordPress only, an agent that must not write a post to remember it keeps a "
        "ledger in its own profile: action='list_processed' with 'author' = your agent name "
        "returns the published posts not yet in it, oldest first; action='mark_processed' with "
        "'post_id' and 'author' records one there. Neither writes anything to the site. "
        "For SEO there: action='seo_inventory' lists published pages and posts with title, excerpt, "
        "URL, SEO title/description (Yoast or Rank Math) and written_by_agent ('value' = 'pages' or "
        "'posts' for one kind); action='get_page' with 'post_id' reads one page's headings and links "
        "(read-only); action='sitemap' lists the sitemap's URLs; action='fix_link' with 'post_id', "
        "'old_url', 'new_url' and 'base_hash' repoints one internal link of an agent post (the href "
        "only); action='set_meta_description' with 'post_id' and 'value' sets an agent post's meta "
        "description through Yoast or Rank Math. "
        "Only ever touches the one site configured for this profile (BL_SITE_URL) — never another client's."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "create_blog_post", "update_blog_post", "propose_edit",
                    "update_page_text", "get_post", "list_posts", "list_translations",
                    "upload_image", "site_manifest", "site_context", "site_focus", "search_products",
                    "list_processed", "mark_processed",
                    "product_facets", "list_products", "get_product", "list_guides",
                    "seo_inventory", "get_page", "sitemap", "fix_link", "set_meta_description",
                ],
                "description": "Which operation to perform.",
            },
            "post_id": {
                "type": "string",
                "description": (
                    "Id or slug of an existing post. Required for get_post, update_blog_post "
                    "and propose_edit (and, on WordPress, fix_link and set_meta_description; a page's id "
                    "for get_page). Take it from a prior list_posts call. For get_product (WordPress "
                    "shops): the product's id or slug, from list_products."
                ),
            },
            "title": {"type": "string", "description": "Blog post title. Required for create_blog_post."},
            "content": {"type": "string", "description": "Blog post body text (Markdown). Required for create_blog_post, which refuses a post over the site's weekly limit (site_focus), fewer than 1,200 words, and a post with percentages but no link to a source outside the client's site."},
            "excerpt": {"type": "string", "description": "Optional short excerpt for create_blog_post."},
            "field": {
                "type": "string",
                "description": (
                    "Config field to update for update_page_text, e.g. 'page_index_title', "
                    "'page_servicios_desc', or a page image field like 'page_servicios_image' / "
                    "'page_servicios_image_alt'. See the site's GET /api/site/config for current values."
                ),
            },
            "value": {"type": "string", "description": "New value for update_page_text; the search words for search_products; the category slug for list_products; the meta description for set_meta_description; 'pages' or 'posts' for seo_inventory."},
            "old_url": {"type": "string", "description": "For fix_link (WordPress): the link target to replace, exactly as get_post shows it in the href."},
            "new_url": {"type": "string", "description": "For fix_link (WordPress): the new target, a page of this same site that you read this run."},
            "image_url": {
                "type": "string",
                "description": (
                    "For upload_image: the source image URL to store (the URL image_generate "
                    "returned). For create_blog_post: the cover image URL, normally the '/uploads/...' "
                    "URL that a prior upload_image returned."
                ),
            },
            "image_alt": {
                "type": "string",
                "description": "Optional descriptive alt text (Spanish) for the blog cover on create_blog_post.",
            },
            "cta_url": {
                "type": "string",
                "description": (
                    "Optional for create_blog_post: URL for a CTA button rendered at the end of "
                    "the post (e.g. a product's original page on the client's old site)."
                ),
            },
            "cta_label": {
                "type": "string",
                "description": "Optional label for the CTA button. Defaults to 'Ver ficha original' if cta_url is set but this isn't.",
            },
            "base_hash": {
                "type": "string",
                "description": (
                    "The 'content_hash' that get_post returned for this post. Required for "
                    "propose_edit; optional but strongly recommended for update_blog_post. It "
                    "proves you are editing the version you actually read: if another agent or "
                    "the client changed the post in between, the write is refused instead of "
                    "silently discarding their change. Never invent or reuse an old one."
                ),
            },
            "author": {
                "type": "string",
                "description": (
                    "Who is making this edit, e.g. 'content-updater'. Recorded against the "
                    "version being replaced and shown to the client in their panel under "
                    "Blog -> Historial. Always send it when editing an existing post, and as "
                    "'onsite-seo' on every write of the SEO agent, page texts included: without "
                    "it the client's history attributes your change to them."
                ),
            },
            "reason": {
                "type": "string",
                "description": (
                    "For propose_edit: one short sentence, in the site's language, on why this "
                    "content is now wrong. The client reads this to decide whether to approve."
                ),
            },
            "evidence": {
                "type": "string",
                "description": (
                    "For propose_edit: a JSON array string of the sources behind the change, "
                    "e.g. '[{\"claim\": \"IVA reducido\", \"old\": \"10%\", "
                    "\"new\": \"4%\", \"source_url\": \"https://...\"}]'. One entry per "
                    "claim you changed. Only URLs you actually opened this run."
                ),
            },
            "badges": {
                "type": "string",
                "description": (
                    "Optional for create_blog_post/update_blog_post: 3-4 short topic tags for "
                    "the post, comma-separated (e.g. 'seo, marketing, pymes'), matching the "
                    "post's subject and the client's sector. Rendered as a badge row above the "
                    "post title. No fixed vocabulary — pick whatever tags fit this post."
                ),
            },
        },
        "required": ["action"],
    },
}

def profile_notify(subject: str, body: str) -> dict:
    """``_site_notify`` for this profile's own site; not sent where there is no bl-site panel."""
    if configured_platform() == "wordpress":
        return {"sent": False, "error": "no_recipient"}
    site_url, password, refusal = _profile_site()
    if refusal or not site_url or not password:
        return {"sent": False, "error": "no_recipient"}
    try:
        return _site_notify(site_url, _get_jwt(site_url, password))(subject, body)
    except RuntimeError as exc:
        return {"sent": False, "error": str(exc)[:200]}


_PARAMETERS: dict[str, Any] = cast(dict, BL_SITE_PUBLISH_SCHEMA["parameters"])["properties"]


def _call(args: dict) -> str:
    return bl_site_publish(action=args.get("action", ""),
                           **{name: args.get(name) for name in _PARAMETERS if name != "action"})


def register(ctx) -> None:
    """Add this tool to Hermes. Called by the bundled `bl_site` plugin (plugins/bl_site/)."""
    ctx.register_tool(
        name="bl_site_publish",
        toolset="bl_site_publish",
        schema=BL_SITE_PUBLISH_SCHEMA,
        handler=lambda args, **kw: seo_onsite.tracked(args, lambda: _call(args), bl_site_publish),
    )
