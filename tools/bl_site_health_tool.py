"""Deterministic health check for a bl-site-package client site.

The Website Maintenance rental is a recurring, fixed-price product, so the
*checking* half of it may not be "the model pokes around the site and reports
what it feels like reporting" — two runs a week apart have to check the same
things, in the same order, with the same thresholds. This module is that half:
every measurement below is code, and the model that consumes the result only
decides which of a fixed list of mechanical fixes to apply and how to word the
monthly report.

It is read-only with respect to the client's *content*: everything it finds is
written back through ``bl_site_publish`` (page fields, post bodies) by the
agent, so there is exactly one write path to a client's site and it is already
audited. The single exception is the daily test suite: once per local day, and
only on instances that advertise ``test_mode`` in ``/api/site/status``, it posts
one authenticated test message to ``POST /api/contact`` and, if the client
sells, one test order to ``POST /api/reservations``. The site validates and
writes each in a rolled-back transaction, keeps nothing, sends nothing to the
"customer", and e-mails the owner a "TEST: … funciona" receipt. It touches no
config, no page and no post, and the run is stamped in history before the
first POST so a retried run can never submit twice.

Credentials resolve from the *profile* the cron job runs under, via
``bl_site_publish_tool``'s own helpers — imported rather than copied so a
client's site URL/password can never be resolved two different ways.

Run history lives in the profile's own Hermes home
(``$HERMES_HOME/bl_site_health_history.json``), which is what makes "uptime
over the last 30 days" and "the monthly report is due" answerable at all: a
single cron run only ever sees one moment. Nothing in bl-site-package is
required for it.
"""

from __future__ import annotations

import base64
import difflib
import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, UTC
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from hermes_cli import config as hermes_config
from hermes_cli.bl_package_version import read_package_json
from hermes_constants import get_hermes_home
from tools import bl_site_backup, maintenance_mail, maintenance_report
from tools.bl_site_publish_tool import _get_jwt, _get_site_credentials, _http_json, _live_languages
from tools.site_adapters import configured_platform, platform_refusal
from tools.site_adapters import wordpress as wp_adapter
from tools.site_adapters import wordpress_critical, wordpress_health

# The five-page structure is fixed by the product, plus the catalog, the three
# legal pages and the two crawler files Eleventy generates. A client cannot add
# a sixth page, so this list is exhaustive by construction — that is precisely
# why a broken-link sweep here needs no judgment about what "should" exist.
# The slugs are the default language's: a site in German serves /kontakt, and its
# Spanish pages live under /es/. Mirrors PAGE_SLUGS in bl-site-package
# src/i18n/languages.js. The catalogue and sales terms keep one path in every language.
CORE_ROUTES = {
    "es": ("/", "/quienes-somos", "/servicios", "/contacto", "/blog"),
    "de": ("/", "/ueber-uns", "/leistungen", "/kontakt", "/blog"),
    "en": ("/", "/about-us", "/services", "/contact", "/blog"),
    "fr": ("/", "/qui-sommes-nous", "/services", "/contact", "/blog"),
}
CATALOG_ROUTES = ("/productos",)
LEGAL_ROUTES = {
    "es": ("/privacidad", "/condiciones", "/uso-de-ia"),
    "de": ("/datenschutz", "/condiciones", "/ki-nutzung"),
    "en": ("/privacy", "/condiciones", "/ai-use"),
    "fr": ("/confidentialite", "/condiciones", "/usage-ia"),
}
CRAWLER_ROUTES = ("/robots.txt", "/sitemap.xml")

# Headers src/server.js sets unconditionally, plus HSTS which it sets only when
# NODE_ENV=production. A missing HSTS is the single most common instance
# misconfiguration and is invisible from the panel, so it is worth naming.
EXPECTED_HEADERS = (
    "content-security-policy",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
    "permissions-policy",
    "strict-transport-security",
)

# Page-level budgets. Fixed numbers, not a judgment call: a page over these is
# reported, and the agent's fix list for it is equally fixed.
SLOW_PAGE_MS = 2500
HEAVY_PAGE_BYTES = 1_500_000
TLS_WARN_DAYS = 21

# Legal/identity fields the LocalBusiness JSON-LD and the legal pages read. The
# agent may never invent these — it only reports which are empty.
LEGAL_FIELDS = ("legal_name", "legal_id", "legal_address", "legal_email")
BIZ_FIELDS = ("biz_city", "biz_phone", "biz_street", "biz_postal_code")
PAGE_TEXT_FIELDS = (
    "page_index_title", "page_index_subtitle", "page_index_desc",
    "page_quienes_title", "page_quienes_desc",
    "page_servicios_title", "page_servicios_desc",
    "page_contacto_title", "page_contacto_desc",
    "page_blog_title",
)

HISTORY_FILE = "bl_site_health_history.json"
HISTORY_KEEP = 120  # ~4 months of daily runs; enough for a 30-day rollup.
LINK_CHECK_CAP = 120  # Bound the sweep so one link-happy blog can't run forever.
REQUEST_TIMEOUT = 20

# --- Social / contact reachability -----------------------------------------
# The client's social and contact endpoints are config fields, not free text,
# so "is this a well-formed WhatsApp number / e-mail / profile URL" is a format
# question with one answer. bl-site-package exposes exactly these two social
# fields (PUBLIC_CONFIG_KEYS in src/db/database.js); they feed the
# LocalBusiness `sameAs` array, so a dead one degrades structured data
# silently — which is why this is its own finding category and not a line item
# inside the generic outbound-link sweep.
SOCIAL_CONFIG_FIELDS = ("biz_facebook", "biz_instagram")
SOCIAL_CHECK_CAP = 10
# Only these three statuses count as "this profile is gone". Facebook,
# Instagram and LinkedIn routinely answer 403/429/999 to a datacenter IP that
# is not a browser; treating those as dead would hand the client a monthly
# false positive on a profile that works fine for humans.
DEAD_SOCIAL_STATUSES = (0, 404, 410)
# E.164: 8 digits is the shortest plausible national number, 15 the hard
# maximum. Anything outside cannot dial and cannot be a valid `wa.me` target.
PHONE_MIN_DIGITS = 8
PHONE_MAX_DIGITS = 15

# --- Duplicate / thin content ----------------------------------------------
# String similarity, not meaning. Two titles at >=0.90 character similarity are
# duplicates by any reading; below that the tool says nothing rather than
# guessing. Reported only — rewriting a client's copy is not this product.
DUPLICATE_RATIO = 0.90
THIN_META_MIN_CHARS = 50

# --- Structured data --------------------------------------------------------
# Required properties per schema.org type, from what bl-site-package's own
# builders emit (src/content/structured-data.js). A block missing one of these
# is invalid to Google's Rich Results test — a mechanical fact, not taste.
JSONLD_REQUIRED = {
    "BlogPosting": ("headline", "author", "datePublished"),
    "Article": ("headline", "author", "datePublished"),
    "FAQPage": ("mainEntity",),
    "Product": ("name",),
    "WebPage": ("name",),
}
# LocalBusiness has ~80 schema.org subtypes and the site sanitizes @type into
# any of them, so unknown types fall back to the one property they all require.
JSONLD_DEFAULT_REQUIRED = ("name",)
# Types whose `url` must be the page it is embedded in. LocalBusiness is
# excluded on purpose: it carries the site root URL on every page by design.
JSONLD_SELF_URL_TYPES = ("BlogPosting", "Article")

# --- Old-site redirect sweep -----------------------------------------------
# Only runs when the profile carries OLD_SITE_URL (same optional flag the
# onboarding-content agent uses). Bounded: the old URL
# list comes from the old sitemap, or failing that one level of homepage links.
OLD_SITE_PATH_CAP = 40
# Paths worth sweeping. Assets are excluded — a missing old .jpg is not a lost
# page and would drown the finding that matters.
SWEEPABLE_SUFFIXES = ("", ".html", ".htm", ".php", ".asp", ".aspx", ".shtml")

# --- Release drift ----------------------------------------------------------
# Every client runs the same bl-site-package code; main's package.json is the
# single statement of what "current" is. The deployed side comes from the
# instance's own GET /api/site/status (bl-site-package PR #32). Any mismatch
# counts as outdated — a version *ahead* of main was deployed outside the
# release flow, which is exactly as much BigLobster's problem as a stale one.
RELEASED_PACKAGE_JSON_URL = (
    "https://raw.githubusercontent.com/br41s/bl-site-package/main/package.json"
)

# --- Daily live tests -------------------------------------------------------
# Once per local day the check exercises the paths a real visitor uses, and the
# client's own site e-mails the owner a "TEST: … funciona" receipt for each. The
# per-day gate plus the stamp written *before* the first POST is the idempotency
# key: a crash mid-run costs that day's tests, never a second e-mail.
FORM_TEST_EMAIL = "no-reply@biglobster.top"
DAILY_CHECKS = ("uptime", "links", "form", "order")
DEFAULT_TZ = "Europe/Madrid"
MAX_EXTRA_URLS = 10

_HREF_RE = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_INFOGRAPHIC_FIGURE_RE = re.compile(
    r"""<figure\b[^>]*\bclass\s*=\s*["'][^"']*\barticle-infographic\b[^"']*["'][^>]*>.*?</figure>""",
    re.IGNORECASE | re.DOTALL)
_IMG_SRC_RE = re.compile(r"""\bsrc\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_IMG_ALT_RE = re.compile(r"""\balt\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_META_DESC_RE = re.compile(
    r"""<meta\b[^>]*\bname\s*=\s*["']description["'][^>]*>""", re.IGNORECASE
)
_META_CONTENT_RE = re.compile(r"""\bcontent\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
_LOC_RE = re.compile(r"<loc>", re.IGNORECASE)
_LOC_VALUE_RE = re.compile(r"<loc>\s*([^<]+?)\s*</loc>", re.IGNORECASE)
_JSONLD_RE = re.compile(
    r"""<script\b[^>]*\btype\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>""",
    re.IGNORECASE | re.DOTALL,
)
# Deliberately permissive: this catches "no @", "no dot in the domain" and
# whitespace — the failure modes a config field actually has — without trying
# to out-parse RFC 5322.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$")
_WA_LINK_RE = re.compile(
    r"""^https?://(?:api\.whatsapp\.com/send\?[^"']*?phone=|wa\.me/)(\+?[\d\s\-().]+)""",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# HTTP primitives
# ---------------------------------------------------------------------------

def _site_access_header(url: str) -> Optional[str]:
    """Return a Basic Auth header for the client's own gated site, or None.

    Credentials come from the profile scope (get_env_value), never os.environ,
    so a profile job cannot leak another profile's default. The header is only
    produced for the configured site URL's own scheme+host — never for
    lookalikes, other hosts, or redirects that leave the site.
    """
    user = (hermes_config.get_env_value("BL_SITE_ACCESS_USER") or "").strip()
    password = (hermes_config.get_env_value("BL_SITE_ACCESS_PASSWORD") or "").strip()
    if not user or not password:
        return None

    site_url, _ = _get_site_credentials()
    if not site_url:
        return None

    target = urllib.parse.urlsplit(url)
    own = urllib.parse.urlsplit(site_url)
    if (target.scheme.lower(), target.netloc.lower()) != (own.scheme.lower(), own.netloc.lower()):
        return None

    token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def _fetch(url: str, method: str = "GET") -> dict:
    """Fetch one URL and return a status/timing record. Never raises.

    A transport failure (DNS, refused, TLS, timeout) is recorded as status 0
    with a reason, because for an availability check "the host did not answer"
    and "the host answered 500" are both outages and both have to survive into
    the report.
    """
    started = time.monotonic()
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "hermes-bl-maintenance/1"})
    header = _site_access_header(url)
    if header:
        req.add_header("Authorization", header)

        class _AuthDropRedirectHandler(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
                if new_req is None:
                    return None
                original = urllib.parse.urlsplit(url)
                target = urllib.parse.urlsplit(new_req.full_url)
                if (target.scheme.lower(), target.netloc.lower()) != (original.scheme.lower(), original.netloc.lower()):
                    new_req.headers.pop("Authorization", None)
                    new_req.unredirected_hdrs.pop("Authorization", None)
                return new_req

        opener = urllib.request.build_opener(_AuthDropRedirectHandler())
        open_url = opener.open
    else:
        open_url = urllib.request.urlopen

    try:
        with open_url(req, timeout=REQUEST_TIMEOUT) as resp:
            body = resp.read(4 * 1024 * 1024)
            return {
                "url": url,
                "status": resp.status,
                "ms": int((time.monotonic() - started) * 1000),
                "bytes": len(body),
                "headers": {k.lower(): v for k, v in resp.headers.items()},
                "body": body.decode("utf-8", errors="replace"),
            }
    except urllib.error.HTTPError as exc:
        return {
            "url": url,
            "status": exc.code,
            "ms": int((time.monotonic() - started) * 1000),
            "bytes": 0,
            "headers": {},
            "body": "",
        }
    except (TimeoutError, urllib.error.URLError, ssl.SSLError, OSError) as exc:
        return {
            "url": url,
            "status": 0,
            "ms": int((time.monotonic() - started) * 1000),
            "bytes": 0,
            "headers": {},
            "body": "",
            "error": str(getattr(exc, "reason", exc)),
        }


def _tls_days_remaining(site_url: str) -> Optional[dict]:
    """Days left on the TLS certificate, or None for a non-HTTPS/unreachable host."""
    parsed = urllib.parse.urlparse(site_url)
    if parsed.scheme != "https":
        return None
    host = parsed.hostname
    port = parsed.port or 443
    if not host:
        return None
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=REQUEST_TIMEOUT) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
    except (OSError, ssl.SSLError) as exc:
        return {"host": host, "error": str(exc)}
    not_after = cert.get("notAfter")
    if not not_after:
        return {"host": host, "error": "certificate carried no notAfter"}
    expires = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    days = (expires - datetime.now(UTC)).days
    return {"host": host, "expires": expires.date().isoformat(), "days_remaining": days}


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def _links_in(html: str) -> list[str]:
    return [h.strip() for h in _HREF_RE.findall(html)]


def _images_in(html: str) -> list[dict]:
    """Every ``<img>``. ``decorative`` marks the poster of one of our infographics: its ``alt=""``
    is required (``infographic/validate_infographic.py``, the ``<svg>`` over it carries the
    description), so it is never a missing alt. Reporting it made Website Maintenance write a text
    that the Infographic Engineer then removed as a defect, day after day (2026-12-25)."""
    figures = [match.span() for match in _INFOGRAPHIC_FIGURE_RE.finditer(html)]
    out = []
    for match in _IMG_RE.finditer(html):
        tag = match.group(0)
        src = _IMG_SRC_RE.search(tag)
        alt = _IMG_ALT_RE.search(tag)
        out.append({
            "src": src.group(1) if src else "",
            "alt": alt.group(1).strip() if alt else None,
            "decorative": any(start <= match.start() < end for start, end in figures),
        })
    return out


def _meta_description(html: str) -> str:
    tag = _META_DESC_RE.search(html)
    if not tag:
        return ""
    content = _META_CONTENT_RE.search(tag.group(0))
    return content.group(1).strip() if content else ""


def _has_meta_description(html: str) -> bool:
    return bool(_meta_description(html))


def _title_text(html: str) -> str:
    match = _TITLE_RE.search(html)
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""


def _digits(value: Optional[str]) -> str:
    return re.sub(r"\D", "", value or "")


def _normalized(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def _is_internal(target: str, site_url: str) -> bool:
    """True when ``target`` is on the client's own host. By host, never by prefix:
    ``https://cliente.example.evil.test/x`` starts with ``https://cliente.example``."""
    return urllib.parse.urlsplit(target).netloc.lower() == urllib.parse.urlsplit(site_url).netloc.lower()


def _normalize(href: str, site_url: str) -> Optional[str]:
    """Absolute URL for a checkable link, or None for one we deliberately skip."""
    href = href.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:", "whatsapp:")):
        return None
    # WhatsApp click-to-chat links are format-checked by _check_social_contact, and each
    # page pre-fills its own text, so every one is a unique URL: on Shoroban 74 of the 120
    # probes went to wa.me and the staging-host CTAs behind them were never reached.
    if urllib.parse.urlsplit(href).netloc.lower() in ("wa.me", "api.whatsapp.com"):
        return None
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return site_url + href
    if href.startswith(("http://", "https://")):
        return href
    return None


# ---------------------------------------------------------------------------
# Social and contact endpoints
# ---------------------------------------------------------------------------

def _bad_phone(raw: str) -> Optional[str]:
    """Reason this string cannot be dialled, or None. Pure format arithmetic."""
    digits = _digits(raw)
    if not digits:
        return "no digits"
    if len(digits) < PHONE_MIN_DIGITS:
        return f"only {len(digits)} digits"
    if len(digits) > PHONE_MAX_DIGITS:
        return f"{len(digits)} digits, E.164 allows at most {PHONE_MAX_DIGITS}"
    return None


def _check_social_contact(config: dict, site_url: str, page_html: dict[str, str]) -> list[dict]:
    """Format-check every contact endpoint, and fetch the social profiles.

    Split out from ``broken_links`` on purpose: a dead Instagram profile and a
    dead link inside a blog post are the same HTTP fact but a different problem
    for the client, and "2 dead social links" has to be readable as such in the
    monthly report. `mailto:`/`tel:`/WhatsApp hrefs are skipped by
    ``_normalize`` — nothing checked them until now.
    """
    issues: list[dict] = []

    wa = (config.get("whatsapp_number") or "").strip()
    if wa:
        reason = _bad_phone(wa)
        if reason:
            issues.append({
                "kind": "whatsapp", "source": "config:whatsapp_number",
                "value": wa, "issue": "invalid_format", "detail": reason,
            })

    phone = (config.get("biz_phone") or "").strip()
    if phone:
        reason = _bad_phone(phone)
        if reason:
            issues.append({
                "kind": "phone", "source": "config:biz_phone",
                "value": phone, "issue": "invalid_format", "detail": reason,
            })

    email = (config.get("legal_email") or "").strip()
    if email and not _EMAIL_RE.match(email):
        issues.append({
            "kind": "email", "source": "config:legal_email",
            "value": email, "issue": "invalid_format",
            "detail": "not a syntactically valid address",
        })

    # Endpoints as they are actually rendered, which can drift from config if a
    # page body carries a hand-written mailto:/tel:/wa.me link.
    seen: set[tuple[str, str]] = set()
    for path, html in page_html.items():
        for href in _links_in(html):
            low = href.lower()
            if low.startswith("mailto:"):
                addr = href[7:].split("?", 1)[0].strip()
                if addr and not _EMAIL_RE.match(addr) and ("email", addr) not in seen:
                    seen.add(("email", addr))
                    issues.append({
                        "kind": "email", "source": path, "value": addr,
                        "issue": "invalid_format",
                        "detail": "not a syntactically valid address",
                    })
            elif low.startswith("tel:"):
                num = href[4:].strip()
                reason = _bad_phone(num)
                if reason and ("phone", num) not in seen:
                    seen.add(("phone", num))
                    issues.append({
                        "kind": "phone", "source": path, "value": num,
                        "issue": "invalid_format", "detail": reason,
                    })
            else:
                match = _WA_LINK_RE.match(href)
                if match:
                    num = match.group(1).strip()
                    reason = _bad_phone(num)
                    if reason and ("whatsapp", num) not in seen:
                        seen.add(("whatsapp", num))
                        issues.append({
                            "kind": "whatsapp", "source": path, "value": num,
                            "issue": "invalid_format", "detail": reason,
                        })

    checked = 0
    for field in SOCIAL_CONFIG_FIELDS:
        value = (config.get(field) or "").strip()
        if not value:
            continue
        if not value.startswith(("http://", "https://")):
            issues.append({
                "kind": "social", "source": f"config:{field}", "value": value,
                "issue": "invalid_url",
                "detail": "must be a full https:// profile URL; it is emitted "
                          "into the LocalBusiness sameAs array as-is",
            })
            continue
        if checked >= SOCIAL_CHECK_CAP:
            continue
        checked += 1
        res = _fetch(value, method="HEAD")
        if res["status"] in (405, 501, 0):
            res = _fetch(value)
        if res["status"] in DEAD_SOCIAL_STATUSES:
            issues.append({
                "kind": "social", "source": f"config:{field}", "value": value,
                "issue": "dead_profile", "status": res["status"],
                "detail": res.get("error") or "profile did not resolve",
            })
    return issues


# ---------------------------------------------------------------------------
# Duplicate / thin content
# ---------------------------------------------------------------------------

def _duplicate_pairs(values: dict[str, str]) -> list[dict]:
    """Every pair of pages whose text is >= DUPLICATE_RATIO similar.

    ``difflib`` on normalized strings — a character-level ratio against a fixed
    threshold, so the same two pages are flagged on every run or on none. It is
    not a semantic judgment and is never auto-fixed.
    """
    items = [(path, text) for path, text in sorted(values.items()) if text]
    out: list[dict] = []
    for i, (path_a, text_a) in enumerate(items):
        for path_b, text_b in items[i + 1:]:
            ratio = difflib.SequenceMatcher(None, text_a, text_b).ratio()
            if ratio >= DUPLICATE_RATIO:
                out.append({
                    "pages": [path_a, path_b],
                    "ratio": round(ratio, 2),
                    "value": text_a[:140],
                })
    return out


# ---------------------------------------------------------------------------
# Generic / boilerplate meta descriptions (advisory, probabilistic)
# ---------------------------------------------------------------------------
# `_duplicate_pairs` above compares pages to each other, which is O(N^2) in the
# page count — and N here is 9 fixed routes plus every published post, growing
# by roughly two a day on a client running gap-hunter and product-articles. A
# per-pair judgment was therefore never affordable. This asks a per-page
# question instead: not "do these two match" but "is this description generic
# boilerplate", at one call per page rather than one per pair.
#
# Know what this does NOT cover. Measured against jev-latest, 2026-09-19: a
# generic blurb scores 0.93 and a description templated across every blog post
# 0.97, against 0.23 for a specific one — genericness is caught cleanly. But
# two pages carrying *paraphrases* of each other, each individually specific,
# score 0.05 and 0.06: a per-page question structurally cannot see that two
# pages say the same thing. That case — which `difflib` also misses, since
# paraphrases sit near 0.4 character similarity — remains uncovered, and
# closing it needs a pairwise or embedding pass whose cost is the O(N^2)
# problem above. An empty `generic` list does not mean "no duplicate meta
# descriptions".
#
# It is ADVISORY and kept apart from the deterministic findings on purpose.
# Website Maintenance is sold as a deterministic daily check; a probabilistic
# signal folded in with the mechanical ones would quietly change what that
# means. Two things keep a daily run stable: only a decisive result is
# reported (measured spread at the extremes is 0.000, while the ~0.05 sampling
# noise sits in the undecided middle, which stays silent), and nothing here is
# ever auto-fixed.
BOILERPLATE_CHECK_CAP = 40
BOILERPLATE_REPORT_ABOVE = 0.75

_TYPESAFE_URL = "https://api.typesafe.ai/v1/systemone"
_TYPESAFE_MODEL = "jev-latest"
_TYPESAFE_TIMEOUT = 20

_BOILERPLATE_INSTRUCTIONS = (
    "Is `meta_description` generic boilerplate — text that could sit unchanged "
    "on almost any page of this site — rather than describing what is specific "
    "to this one page? Use `page_path` and `page_title` for what the page "
    "covers."
)
_BOILERPLATE_CRITERIA = {
    "true": ("Generic: it names no topic, product or service particular to this "
             "page, and would fit other pages of the same site unchanged."),
    "false": ("Specific: it describes this page's own subject in terms that "
              "would not fit the site's other pages."),
}


def _boilerplate_probability(path: str, title: str, description: str, api_key: str) -> float:
    """Probability that ``description`` is generic boilerplate. Raises on failure."""
    body = json.dumps({
        "state": {
            "page_path": path,
            "page_title": title,
            "meta_description": description,
        },
        "model": _TYPESAFE_MODEL,
        "questions": {
            "is_boilerplate": {
                "type": "noul",
                "instructions": _BOILERPLATE_INSTRUCTIONS,
                "criteria": _BOILERPLATE_CRITERIA,
            }
        },
    }).encode("utf-8")
    request = urllib.request.Request(
        _TYPESAFE_URL,
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=_TYPESAFE_TIMEOUT) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return float(payload["answers"]["is_boilerplate"]["noul"])


def _check_boilerplate_descriptions(titles: dict[str, str], descriptions: dict[str, str]) -> dict:
    """Flag meta descriptions that read as generic boilerplate.

    Always reports whether it ran. An empty ``generic`` list has to mean "looked
    and found nothing" — if it could also mean "never ran", the check would be
    another green that proves nothing.
    """
    # BigLobster's own key, for every rental: read from the service env on purpose, never
    # from the profile's .env, which a rental's terminal can read (env_pins.TENANT_EXCLUDE).
    api_key = os.environ.get("TYPESAFE_API_KEY", "").strip()
    if not api_key:
        return {"status": "skipped", "reason": "TYPESAFE_API_KEY is not set",
                "checked": 0, "generic": []}

    # Thin and missing descriptions are already reported deterministically;
    # asking whether a 12-character string is boilerplate adds nothing.
    candidates = [
        (path, text) for path, text in descriptions.items()
        if len(text.strip()) >= THIN_META_MIN_CHARS
    ]
    total = len(candidates)
    truncated = total > BOILERPLATE_CHECK_CAP
    candidates = candidates[:BOILERPLATE_CHECK_CAP]

    generic: list[dict] = []
    for path, text in candidates:
        try:
            probability = _boilerplate_probability(path, titles.get(path, ""), text, api_key)
        except Exception as exc:
            return {
                "status": "skipped",
                "reason": f"{type(exc).__name__}: {exc}",
                "checked": len(generic),
                "generic": [],
            }
        if probability >= BOILERPLATE_REPORT_ABOVE:
            generic.append({
                "page": path,
                "probability": round(probability, 2),
                "value": text[:140],
            })

    return {
        "status": "ok",
        "checked": len(candidates),
        "eligible": total,
        # True when the cap bit: the pages past it were NOT examined, so this
        # run says nothing about them.
        "truncated": truncated,
        "report_above": BOILERPLATE_REPORT_ABOVE,
        "generic": generic,
    }


def _check_duplicate_content(titles: dict[str, str], descriptions: dict[str, str]) -> dict:
    thin = [
        {"page": path, "chars": len(text)}
        for path, text in sorted(descriptions.items())
        if len(text) < THIN_META_MIN_CHARS
    ]
    return {
        "duplicate_titles": _duplicate_pairs({p: _normalized(t) for p, t in titles.items()}),
        "duplicate_descriptions": _duplicate_pairs(
            {p: _normalized(d) for p, d in descriptions.items()}
        ),
        "missing_titles": sorted(p for p, t in titles.items() if not t.strip()),
        "thin_descriptions": thin,
        "similarity_threshold": DUPLICATE_RATIO,
        "thin_below_chars": THIN_META_MIN_CHARS,
    }


# ---------------------------------------------------------------------------
# Structured data (JSON-LD)
# ---------------------------------------------------------------------------

def _validate_jsonld_block(block: dict, page: str, index: int, page_url: str) -> list[dict]:
    def issue(kind: str, **extra) -> dict:
        return {"page": page, "block": index, "issue": kind, **extra}

    out: list[dict] = []
    context = block.get("@context")
    if not (isinstance(context, str) and "schema.org" in context):
        out.append(issue("missing_context", value=str(context)[:60]))

    # schema.org allows @type to be a list ("this is both a Store and a
    # Plumber"). bl-site-package never emits one, but reporting a legal
    # construct as missing would be a lie, so take the first named type.
    ld_type = block.get("@type")
    if isinstance(ld_type, list):
        ld_type = next((t for t in ld_type if isinstance(t, str) and t.strip()), None)
    if not isinstance(ld_type, str) or not ld_type.strip():
        out.append(issue("missing_type"))
        return out
    ld_type = ld_type.strip()

    required = JSONLD_REQUIRED.get(ld_type, JSONLD_DEFAULT_REQUIRED)
    for field in required:
        value = block.get(field)
        if value is None or (isinstance(value, (str, list, dict)) and not value):
            out.append(issue("missing_required_field", type=ld_type, field=field))

    # Type shape. Only the properties whose *type* is unambiguous in
    # schema.org and which bl-site-package actually emits.
    if "address" in block and not isinstance(block["address"], dict):
        out.append(issue("wrong_type", type=ld_type, field="address", expected="object"))
    if "geo" in block:
        geo = block["geo"]
        if not isinstance(geo, dict):
            out.append(issue("wrong_type", type=ld_type, field="geo", expected="object"))
        else:
            for coord in ("latitude", "longitude"):
                if coord in geo and not isinstance(geo[coord], (int, float)):
                    out.append(issue(
                        "wrong_type", type=ld_type, field=f"geo.{coord}", expected="number",
                    ))
    for field in ("openingHours", "sameAs"):
        if field in block and not isinstance(block[field], list):
            out.append(issue("wrong_type", type=ld_type, field=field, expected="array"))

    if ld_type == "FAQPage":
        entities = block.get("mainEntity")
        if entities is not None and not isinstance(entities, list):
            out.append(issue("wrong_type", type=ld_type, field="mainEntity", expected="array"))
        elif isinstance(entities, list):
            for n, item in enumerate(entities):
                if not isinstance(item, dict) or item.get("@type") != "Question":
                    out.append(issue("faq_item_not_question", type=ld_type, item=n))
                    continue
                if not str(item.get("name") or "").strip():
                    out.append(issue("faq_question_empty", type=ld_type, item=n))
                answer = item.get("acceptedAnswer")
                if not isinstance(answer, dict) or not str(answer.get("text") or "").strip():
                    out.append(issue("faq_answer_empty", type=ld_type, item=n))

    # The drift that has bitten BigLobster's own site: structured data pointing
    # somewhere other than the page carrying it, which is what a blank or stale
    # `site_url` config key produces.
    if ld_type in JSONLD_SELF_URL_TYPES:
        raw_url = block.get("url")
        declared = raw_url.strip() if isinstance(raw_url, str) else ""
        if declared and declared.rstrip("/") != page_url.rstrip("/"):
            out.append(issue(
                "url_mismatch", type=ld_type, field="url",
                declared=declared, expected=page_url,
            ))
    return out


def _check_structured_data(page_html: dict[str, str], site_url: str) -> dict:
    issues: list[dict] = []
    without: list[str] = []
    blocks_checked = 0

    for path, html in sorted(page_html.items()):
        raw_blocks = _JSONLD_RE.findall(html)
        if not raw_blocks:
            without.append(path)
            continue
        page_url = site_url + ("" if path == "/" else path)
        for index, raw in enumerate(raw_blocks):
            blocks_checked += 1
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                issues.append({
                    "page": path, "block": index, "issue": "invalid_json",
                    "detail": str(exc)[:120],
                })
                continue
            # A @graph or a bare array is legal JSON-LD; validate each member.
            if isinstance(parsed, dict) and isinstance(parsed.get("@graph"), list):
                members = parsed["@graph"]
            elif isinstance(parsed, list):
                members = parsed
            else:
                members = [parsed]
            for member in members:
                if not isinstance(member, dict):
                    issues.append({
                        "page": path, "block": index, "issue": "not_an_object",
                    })
                    continue
                issues.extend(_validate_jsonld_block(member, path, index, page_url))

    return {
        "blocks_checked": blocks_checked,
        "pages_without_jsonld": without,
        "issues": issues,
    }


# ---------------------------------------------------------------------------
# Old-site redirect sweep
# ---------------------------------------------------------------------------

def _sweepable(path: str) -> bool:
    tail = path.rsplit("/", 1)[-1]
    if "." not in tail:
        return True
    return ("." + tail.rsplit(".", 1)[-1]).lower() in SWEEPABLE_SUFFIXES


def _old_site_paths(old_site_url: str) -> tuple[list[str], str]:
    """Paths the old site publishes, and where the list came from.

    Sitemap first because it is the site's own statement of what it publishes;
    homepage links are the fallback when there is no sitemap. Both are exact
    reads of what the old host serves — no crawling heuristics, no depth
    beyond one level, and hard-capped.
    """
    sitemap = _fetch(old_site_url + "/sitemap.xml")
    paths: list[str] = []
    source = "sitemap"
    if sitemap["status"] == 200 and _LOC_RE.search(sitemap["body"]):
        for loc in _LOC_VALUE_RE.findall(sitemap["body"]):
            parsed = urllib.parse.urlparse(loc)
            if parsed.path:
                paths.append(parsed.path)
    else:
        source = "homepage_links"
        home = _fetch(old_site_url + "/")
        if home["status"] == 200:
            for href in _links_in(home["body"]):
                target = _normalize(href, old_site_url)
                if target and target.startswith(old_site_url):
                    parsed = urllib.parse.urlparse(target)
                    if parsed.path:
                        paths.append(parsed.path)

    unique = sorted({p for p in paths if p not in ("", "/") and _sweepable(p)})
    return unique[:OLD_SITE_PATH_CAP], source


def _old_site_sweep(old_site_url: str, site_url: str) -> dict:
    """Which of the old site's paths still resolve on the new one.

    urllib follows redirects, so a 200 means "the visitor gets a page" whether
    that came from a redirect or from the path existing outright — which is the
    only question a client cares about. Reported, never fixed: a redirect is
    web-server configuration, not something the panel API can write.
    """
    paths, source = _old_site_paths(old_site_url)
    dead_ends: list[dict] = []
    resolved = 0
    for path in paths:
        res = _fetch(site_url + path)
        if res["status"] == 200:
            resolved += 1
        else:
            dead_ends.append({
                "old_url": old_site_url + path,
                "new_url": site_url + path,
                "status": res["status"],
            })
    return {
        "old_site_url": old_site_url,
        "path_source": source,
        "paths_checked": len(paths),
        "path_cap": OLD_SITE_PATH_CAP,
        "list_capped": len(paths) >= OLD_SITE_PATH_CAP,
        "resolved": resolved,
        "dead_ends": dead_ends,
    }


# ---------------------------------------------------------------------------
# Release drift
# ---------------------------------------------------------------------------

def _instance_status(site_url: str, token: str) -> Optional[dict]:
    """The instance's own ``GET /api/site/status``, or None when it can't answer.

    The endpoint exists since bl-site-package PR #32, so a 404 here usually
    *is* the finding: an instance old enough to lack it is outdated by
    definition, and it surfaces as ``release.deployed = null`` rather than as
    a crashed check.
    """
    try:
        status = _http_json("GET", f"{site_url}/api/site/status", token=token)
    except (RuntimeError, OSError, ValueError):
        return None
    return status if isinstance(status, dict) else None


def _latest_released_version() -> Optional[str]:
    """bl-site-package's version on main, or None when GitHub can't be read.

    Neither read raises, so a GitHub outage degrades
    the release check to "latest unknown" instead of failing the whole run.
    """
    package = read_package_json()
    if package is None:  # no token that can read it: works while the repo is public
        res = _fetch(RELEASED_PACKAGE_JSON_URL)
        if res["status"] != 200:
            return None
        try:
            package = json.loads(res["body"])
        except json.JSONDecodeError:
            return None
    version = package.get("version") if isinstance(package, dict) else None
    return version.strip() if isinstance(version, str) and version.strip() else None


def _release_drift(site_status: Optional[dict]) -> dict:
    """Deployed vs released version. ``outdated`` is null when either side is
    unknown — the agent reports "could not compare", it never guesses."""
    deployed = None
    if site_status:
        raw = site_status.get("version")
        if isinstance(raw, str) and raw.strip():
            deployed = raw.strip()
    latest = _latest_released_version()
    return {
        "deployed": deployed,
        "latest": latest,
        # Direction-agnostic on purpose — see RELEASED_PACKAGE_JSON_URL.
        "outdated": (deployed != latest) if deployed and latest else None,
    }


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------

def _history_path() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / HISTORY_FILE


def _load_history() -> dict:
    path = _history_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {"runs": [], "reports": [], "daily_tests": []}
    if not isinstance(data, dict):
        return {"runs": [], "reports": [], "daily_tests": []}
    data.setdefault("runs", [])
    data.setdefault("reports", [])
    data.setdefault("daily_tests", [])
    # Older history files still carry the monthly probe's legacy key from before
    # this change; it is simply ignored, not rewritten.
    return data


def _save_history(history: dict) -> None:
    history["runs"] = history["runs"][-HISTORY_KEEP:]
    history["reports"] = history["reports"][-24:]
    history["daily_tests"] = history.setdefault("daily_tests", [])[-60:]
    if "daily_critical" in history:
        history["daily_critical"] = history["daily_critical"][-60:]
    path = _history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(history, indent=2), encoding="utf-8")


def _rollup(history: dict, window: int = 30) -> dict:
    runs = history["runs"][-window:]
    if not runs:
        return {"runs_recorded": 0, "uptime_pct": None, "last_incident": None}
    ok = sum(1 for r in runs if r.get("all_up"))
    incidents = [r for r in runs if not r.get("all_up")]
    return {
        "runs_recorded": len(runs),
        "uptime_pct": round(100.0 * ok / len(runs), 1),
        "last_incident": incidents[-1]["at"] if incidents else None,
        "incidents_in_window": len(incidents),
    }


def _report_due(history: dict, period: str) -> bool:
    """True when no monthly report has been recorded for `period` (YYYY-MM).

    The model never decides whether the report is due — a date comparison is
    exactly the kind of thing that should not depend on which day a model
    thinks it is, and this also makes the report idempotent if a run is retried.
    """
    return not any(r.get("period") == period for r in history["reports"])


def _local_now(tz: ZoneInfo) -> datetime:
    """Wall-clock time in the client's zone. Its own function so a test can pin
    the day without patching ``datetime`` itself."""
    return datetime.now(tz)


def _daily_test_config() -> dict:
    """Per-client daily-test knobs from the profile's .env. Never raises.

    All three are optional: an unset profile gets Madrid, all four checks and no
    extra URLs, which is what every client starts with. A bad value is reported
    as an operator notice and replaced with the default rather than failing the
    check — a typo in one env var must never cost the whole day's run.
    """
    from hermes_cli.config import get_env_value

    notices: list[str] = []

    raw_tz = (get_env_value("MAINT_TZ") or "").strip()
    tz = ZoneInfo(DEFAULT_TZ)
    tz_name = DEFAULT_TZ
    if raw_tz:
        try:
            tz = ZoneInfo(raw_tz)
            tz_name = raw_tz
        except (KeyError, ValueError):
            notices.append(
                f"MAINT_TZ '{raw_tz}' is not a valid IANA zone; using {DEFAULT_TZ}"
            )

    raw_checks = (get_env_value("MAINT_CHECKS") or "").strip()
    if raw_checks:
        checks: set[str] = set()
        for name in raw_checks.split(","):
            name = name.strip().lower()
            if not name:
                continue
            if name in DAILY_CHECKS:
                checks.add(name)
            else:
                notices.append(f"MAINT_CHECKS names unknown check '{name}'; ignored")
    else:
        checks = set(DAILY_CHECKS)

    extra_urls: list[str] = []
    raw_urls = (get_env_value("MAINT_EXTRA_URLS") or "").strip()
    if raw_urls:
        for url in raw_urls.split(","):
            url = url.strip()
            if not url:
                continue
            if not url.startswith(("http://", "https://")):
                notices.append(
                    f"MAINT_EXTRA_URLS entry '{url}' is not an absolute http(s) URL; ignored"
                )
                continue
            if len(extra_urls) >= MAX_EXTRA_URLS:
                notices.append(
                    f"MAINT_EXTRA_URLS has more than {MAX_EXTRA_URLS} URLs; the rest are ignored"
                )
                break
            extra_urls.append(url)

    return {
        "tz": tz,
        "tz_name": tz_name,
        "checks": checks,
        "extra_urls": extra_urls,
        "notices": notices,
    }


# Spanish names and advice the client reads in a "TEST FALLIDO" alert; they live with the
# other customer e-mail texts in tools/maintenance_report.py.
_FAILURE_NAMES = maintenance_report.FAILURE_NAMES
_FAILURE_ADVICE = maintenance_report.FAILURE_ADVICE
_failure_detail_es = maintenance_report.failure_detail_es
_failure_body = maintenance_report.failure_body


def _same_number(configured: str, found: str) -> bool:
    """True when two spellings are the same phone number.

    Config may carry the number bare ("600000000") while the link carries the
    country code ("+34600000000"), so one has to end with the other's digits.
    Below PHONE_MIN_DIGITS any overlap is coincidence, not a match.
    """
    a, b = _digits(configured), _digits(found)
    if len(a) < PHONE_MIN_DIGITS or len(b) < PHONE_MIN_DIGITS:
        return False
    longer, shorter = (a, b) if len(a) >= len(b) else (b, a)
    return longer.endswith(shorter)


def _pages_linking(html: dict[str, str], kind: str, value: str) -> list[str]:
    """Paths/URLs whose HTML carries a link to ``value`` as ``kind``."""
    found: list[str] = []
    for path, body in html.items():
        for href in _links_in(body):
            if kind == "whatsapp":
                match = _WA_LINK_RE.match(href)
                if match and _same_number(value, match.group(1)):
                    found.append(path)
                    break
            elif href.lower().startswith("tel:") and _same_number(value, href[4:].strip()):
                found.append(path)
                break
    return found


def _daily_uptime(down: list[dict]) -> dict:
    if not down:
        return {"status": "pass", "detail": "every fixed route answered"}
    return {
        "status": "fail",
        "detail": ", ".join(f"{d['path']} ({d['status']})" for d in down),
    }


def _daily_extra_urls(urls: list[str]) -> tuple[dict, dict[str, str]]:
    """Fetch the operator's extra URLs; return the check and their HTML."""
    html: dict[str, str] = {}
    answered: list[str] = []
    broken: list[str] = []
    for url in urls:
        res = _fetch(url)
        if res["status"] == 200:
            answered.append(url)
            html[url] = res["body"]
        else:
            broken.append(f"{url} ({res['status']})")
    if broken:
        return {"status": "fail", "detail": ", ".join(broken), "urls": answered}, html
    return {
        "status": "pass",
        "detail": f"{len(answered)} extra page(s) answered",
        "urls": answered,
    }, html


def _daily_links(config: dict, html: dict[str, str]) -> dict:
    numbers: list[dict] = []
    failures: list[str] = []

    for kind, field in (("whatsapp", "whatsapp_number"), ("phone", "biz_phone")):
        value = (config.get(field) or "").strip()
        if not value:
            continue
        reason = _bad_phone(value)
        if reason:
            numbers.append({"kind": kind, "value": value, "found_on": []})
            failures.append(f"the {kind} number {value} cannot be dialled ({reason})")
            continue
        found_on = _pages_linking(html, kind, value)
        numbers.append({"kind": kind, "value": value, "found_on": found_on})
        if not found_on:
            failures.append(
                f"the configured {kind} number {value} does not appear as a link "
                "on any checked page"
            )

    if not numbers and not failures:
        return {"status": "skipped", "detail": "no WhatsApp or phone configured", "numbers": []}
    if failures:
        return {
            "status": "fail",
            "detail": "; ".join(dict.fromkeys(failures)),
            "numbers": numbers,
        }
    return {
        "status": "pass",
        "detail": "the configured contact links appear on the checked pages",
        "numbers": numbers,
    }


# nodemailer's codes for "never reached the server", as opposed to a rejection by it.
_MAIL_UNREACHABLE = frozenset({"ESOCKET", "ECONNECTION", "ETIMEDOUT", "EDNS"})


def _owner_delivery(payload: dict, not_persisted_detail: str) -> dict:
    """Shared pass/fail rule for the test form and the test order."""
    payload = payload if isinstance(payload, dict) else {}
    if payload.get("persisted") is not True:
        return {"status": "fail", "detail": not_persisted_detail}
    owner = payload.get("owner_email") or {}
    if owner.get("sent") is True:
        return {"status": "pass", "detail": "the site stored the test and e-mailed the owner"}
    error = owner.get("error")
    if error == "smtp_not_configured":
        return {"status": "fail", "detail": "the site's e-mail sending is not configured"}
    if error in _MAIL_UNREACHABLE:
        return {
            "status": "fail",
            "detail": f"the site could not connect to its mail server ({error})",
        }
    if error:
        return {
            "status": "fail",
            "detail": f"the site's mail server refused the notification ({error})",
        }
    return {"status": "fail", "detail": "the site did not confirm the owner e-mail was sent"}


def _no_test_mode(notices: list[str]) -> dict:
    detail = "instance has no test mode yet — redeploy bl-site-package"
    notices.append(detail)
    return {"status": "not_available", "detail": detail}


def _daily_form(site_url: str, token: str, test_mode: bool,
                notices: list[str], date: str) -> dict:
    if not test_mode:
        return _no_test_mode(notices)
    body = {
        "name": "BigLobster TEST",
        "email": FORM_TEST_EMAIL,
        "message": (
            "TEST — prueba automática diaria del mantenimiento web de BigLobster. "
            f"No requiere respuesta. [BL-MAINT-{date}]"
        ),
        "test": True,
    }
    try:
        payload = _http_json("POST", f"{site_url}/api/contact", body, token=token)
    except RuntimeError as exc:
        return {"status": "fail", "detail": str(exc)[:300]}
    return _owner_delivery(payload, "the form did not store the test message")


def _first_shipping_zone(raw) -> Optional[str]:
    """First orderable zone id, or None.

    The panel stores the zones as a JSON string; a list is accepted too so a
    caller holding parsed config does not have to re-encode it. Anything
    unparseable means "no zone" and the order test runs without one.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, list):
        return None
    for zone in raw:
        if isinstance(zone, dict):
            zone_id = zone.get("id")
            if isinstance(zone_id, str) and zone_id != "otros":
                return zone_id
    return None


def _daily_order(site_url: str, token: str, config: dict,
                 test_mode: bool, notices: list[str]) -> dict:
    if not test_mode:
        return _no_test_mode(notices)
    try:
        products = _http_json("GET", f"{site_url}/api/products?limit=1").get("products") or []
    except RuntimeError as exc:
        return {"status": "fail", "detail": str(exc)[:300]}
    if not products:
        return {"status": "skipped", "detail": "the site sells nothing online"}
    body = {
        "customer_name": "BigLobster TEST",
        "customer_email": FORM_TEST_EMAIL,
        "customer_phone": "",
        "notes": "TEST — prueba automática diaria del mantenimiento web de BigLobster",
        "address": "Calle de Prueba 1",
        "postal_code": "28001",
        "city": "Madrid",
        "items": [{"sku": (products[0] or {}).get("sku"), "quantity": 1}],
        "accept_terms": True,
        "test": True,
    }
    zone = _first_shipping_zone(config.get("shipping_zones"))
    if zone:
        body["shipping_zone"] = zone
    try:
        payload = _http_json("POST", f"{site_url}/api/reservations", body, token=token)
    except RuntimeError as exc:
        return {"status": "fail", "detail": str(exc)[:300]}
    return _owner_delivery(payload, "the site did not register the test order")


def _send_notify(site_url: str, token: str, subject: str,
                 body_markdown: str, operator_copy: bool = False) -> dict:
    """One POST /api/site/notify. Never raises; the run has to continue."""
    body = {"subject": subject, "body_markdown": body_markdown}
    if operator_copy:
        body["operator_copy"] = True
    try:
        payload = _http_json("POST", f"{site_url}/api/site/notify", body, token=token)
    except RuntimeError as exc:
        return {"sent": False, "error": str(exc)[:200], "operator_copied": None}
    payload = payload if isinstance(payload, dict) else {}
    return {
        "sent": bool(payload.get("success")),
        "error": None,
        "operator_copied": payload.get("operator_copied") if operator_copy else None,
    }


def _daily_tests_rollup(history: dict) -> dict:
    entries = [
        entry for entry in history.get("daily_tests", [])
        if entry.get("status") == "done"
    ][-30:]
    failures: dict[str, int] = {}
    all_passed = 0
    for entry in entries:
        failed = entry.get("failed") or []
        for name in failed:
            failures[name] = failures.get(name, 0) + 1
        if not failed:
            all_passed += 1
    return {
        "days_run": len(entries),
        "days_all_passed": all_passed,
        "failures_by_check": failures,
    }


def _run_daily_tests(
    site_url: str, token: str, config: dict, site_status: Optional[dict],
    page_html: dict[str, str], down: list[dict], history: dict,
) -> dict:
    """Run today's live tests once, then e-mail the owner through their site.

    The client's own instance sends the "TEST: … funciona" receipts for the
    form and the order; this tool only drives the POSTs and reads the outcome.
    The run is stamped in history *before* the first POST, so a crash after
    sending costs that day's result, never a second e-mail.

    ``down`` is the fixed-route outage list as it stood when the daily tests
    start — the post routes and the link sweep run afterwards on purpose, so
    the client's morning e-mail is not held back by a slow crawl.
    """
    tz = config["tz"]
    tz_name = config["tz_name"]
    # One reading of the clock per run, shared with the daily report sent at its end.
    local_now = config.get("local_now") or _local_now(tz)
    date = local_now.date().isoformat()

    already = next(
        (entry for entry in history.get("daily_tests", []) if entry.get("date") == date),
        None,
    )
    if already:
        return {
            "ran": False,
            "date": date,
            "reason": "already_ran_today",
            "last": already,
        }

    entry = {
        "date": date,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "status": "started",
    }
    history.setdefault("daily_tests", []).append(entry)
    _save_history(history)

    notices = list(config.get("notices") or [])
    enabled = set(config.get("checks") or ())
    test_mode = bool(site_status and site_status.get("test_mode") is True)
    html = dict(page_html)
    checks: dict[str, dict] = {}

    if "uptime" in enabled:
        checks["uptime"] = _daily_uptime(down)
    if config.get("extra_urls"):
        checks["extra_urls"], extra_html = _daily_extra_urls(config["extra_urls"])
        html.update(extra_html)
    if "links" in enabled:
        checks["links"] = _daily_links(config, html)
    if "form" in enabled:
        checks["form"] = _daily_form(site_url, token, test_mode, notices, date)
    if "order" in enabled:
        checks["order"] = _daily_order(site_url, token, config, test_mode, notices)

    statuses = {name: check["status"] for name, check in checks.items()}
    failed = [name for name, check in checks.items() if check["status"] == "fail"]

    company = config.get("company_name") or "tu web"
    # The all-clear now travels in the daily report (maintenance_report), sent at the end of
    # the run with the warnings; the failure alert stays here, right after the tests.
    emails: dict[str, Optional[dict]] = {"failure_alert": None}
    if failed:
        emails["failure_alert"] = _send_notify(
            site_url, token,
            f"TEST FALLIDO: {', '.join(_FAILURE_NAMES[name] for name in failed)} — {company}",
            _failure_body(failed, checks),
            operator_copy=True,
        )

    entry.update({"status": "done", "failed": failed, "checks": statuses})
    _save_history(history)

    return {
        "ran": True,
        "date": date,
        "tz": tz_name,
        "local_time": local_now.strftime("%H:%M"),
        "checks": statuses,
        "failed": failed,
        "failed_details": {name: checks[name] for name in failed},
        "emails": emails,
        "notify_failed": any(
            email is not None and email["sent"] is False for email in emails.values()
        ),
        # Form and order both note a missing test mode; say it once.
        "operator_notices": list(dict.fromkeys(notices)),
    }


def _get_old_site_url() -> Optional[str]:
    """The client's previous site, if they gave one at provisioning.

    Same per-profile env var the onboarding-content agent reads
    (``scripts/provision_bl_client.py`` writes it). Absent for a client
    with no previous site, and the sweep then does not run at all.
    """
    from hermes_cli.config import get_env_value

    return (get_env_value("OLD_SITE_URL") or "").strip().rstrip("/") or None


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------

def _post_path(post: dict) -> str | None:
    """Where the site serves a published post. bl-site-package 1.36.2+ says so in `url`
    (/en/blog/<slug> for a translation; null when no page is built, e.g. a language not
    live yet, so it is not drift); older sites have no `url` and serve /blog/<slug>.
    Probing /blog/<slug> for a translation reported 8 live posts as down (2026-12-09).

    The site's `url` is appended to the site's own address, so only a post path is taken:
    anything else (another host via `@` or `//`, a fixed route, whitespace) falls back to
    /blog/<slug> rather than hiding the post or sending the probe elsewhere."""
    url = post.get("url", "")
    if url is None:
        return None
    if isinstance(url, str) and _POST_PATH.fullmatch(url):
        return url
    slug = post.get("slug")
    return f"/blog/{slug}" if slug else None


# [/<lang>]/blog/<slug>, a path on the site itself. The slug starts with a letter or digit
# and has no `%`, so no `..`, encoded dot or `@` can move the probe to another page or
# host. bl-site-package generates slugs of [a-z0-9-] only (generateSlug).
_POST_PATH = re.compile(r"/(?:[a-z]{2,3}(?:-[A-Za-z]{2,4})?/)?blog/[A-Za-z0-9][A-Za-z0-9._~-]*/?")


def _page_routes(config: dict) -> list[str]:
    """The fixed pages, at the paths the site's default language serves them on."""
    lang = _live_languages(config)[0]
    return list(CORE_ROUTES[lang] + CATALOG_ROUTES + LEGAL_ROUTES[lang])


def _run_check(site_url: str, token: str) -> dict:
    config = _http_json("GET", f"{site_url}/api/site/config")
    # None on an instance predating /api/site/status — which the release
    # section then reports as drift rather than this call crashing the run.
    site_status = _instance_status(site_url, token)
    posts = _http_json("GET", f"{site_url}/api/blog/posts", token=token).get("posts", [])
    published = [p for p in posts if (p.get("status") or "published") == "published"]

    page_routes = _page_routes(config)
    routes = page_routes + list(CRAWLER_ROUTES)
    post_routes = [path for p in published if (path := _post_path(p))]

    pages: list[dict] = []
    down: list[dict] = []
    slow: list[dict] = []
    heavy: list[dict] = []
    image_issues: list[dict] = []
    seen_links: dict[str, list[str]] = {}
    root_headers: dict = {}
    sitemap_body = ""
    robots_body = ""
    # HTML of every page that answered 200, kept for the checks that read the
    # document rather than its status: duplicate titles/descriptions, JSON-LD,
    # and the mailto:/tel:/wa.me links the link sweep deliberately skips.
    page_html: dict[str, str] = {}
    titles: dict[str, str] = {}
    descriptions: dict[str, str] = {}

    def visit(path: str) -> None:
        nonlocal root_headers, sitemap_body, robots_body
        res = _fetch(site_url + path)
        record = {
            "path": path,
            "status": res["status"],
            "ms": res["ms"],
            "bytes": res["bytes"],
        }
        is_html = path not in CRAWLER_ROUTES
        if path == "/":
            root_headers = res["headers"]
        if path == "/sitemap.xml":
            sitemap_body = res["body"]
        if path == "/robots.txt":
            robots_body = res["body"]
        if res["status"] != 200:
            record["error"] = res.get("error")
            down.append(record)
        else:
            if res["ms"] > SLOW_PAGE_MS:
                slow.append(record)
            if res["bytes"] > HEAVY_PAGE_BYTES:
                heavy.append(record)
            if is_html:
                page_html[path] = res["body"]
                titles[path] = _title_text(res["body"])
                descriptions[path] = _meta_description(res["body"])
                record["title_present"] = bool(titles[path])
                record["meta_description_present"] = bool(descriptions[path])
                for img in _images_in(res["body"]):
                    if img["alt"] is None or (img["alt"] == "" and not img["decorative"]):
                        image_issues.append({"page": path, "src": img["src"], "issue": "missing_alt"})
                    elif img["src"].startswith("http") and site_url not in img["src"]:
                        image_issues.append({"page": path, "src": img["src"], "issue": "hotlinked"})
                # The catalogue listing's links are generated from the database at
                # build time; they are no author's mistake, and on a 14,500-product
                # shop they alone (391 on /productos) used up the whole link budget
                # before any blog post was read (Shoroban, 2026-11).
                for href in () if path in CATALOG_ROUTES else _links_in(res["body"]):
                    target = _normalize(href, site_url)
                    if target:
                        seen_links.setdefault(target, []).append(path)
        pages.append(record)

    for path in routes:
        visit(path)

    # The daily tests are the only POSTs this tool makes, so they run before the
    # post routes and the link sweep: a slow crawl must not hold back the
    # client's morning "TEST: … funciona" e-mail. Uptime here sees only the fixed
    # routes, which is exactly the question this e-mail answers.
    history = _load_history()
    daily_config = {**config, **_daily_test_config()}
    daily_config["local_now"] = _local_now(daily_config["tz"])
    daily_tests = _run_daily_tests(
        site_url, token, daily_config, site_status, page_html, down, history,
    )
    # One backup a UTC day, the last 3 kept outside the profile home (D13). Never raises.
    backup = bl_site_backup.daily_backup(site_url, token, Path(get_hermes_home()))

    for path in post_routes:
        visit(path)

    # Sitemap emptiness: Eleventy renders zero <loc> entries when the site_url
    # config key is blank, which silently makes the whole site uncrawlable.
    sitemap_urls = len(_LOC_RE.findall(sitemap_body))
    # A site built with STAGING=true (the reference instance, a pre-launch
    # site) sends X-Robots-Tag noindex, disallows everything in robots.txt and
    # lists no URL in its sitemap, on purpose: its empty sitemap is that
    # setting, not a broken site_url.
    not_indexable = "noindex" in str(root_headers.get("x-robots-tag") or "").lower() or bool(
        re.search(r"(?im)^\s*disallow:\s*/\s*$", robots_body))

    # Link sweep. Each unique target is checked once; internal ones we already
    # fetched are answered from the page results instead of being re-fetched.
    already: dict[str, int] = {}
    for page in pages:
        full = site_url + page["path"]
        already[full] = page["status"]
        already[full.rstrip("/")] = page["status"]
        already[full.rstrip("/") + "/"] = page["status"]
    broken: list[dict] = []
    checked = 0
    # Other sites' links first, then the site's own: an author's dead external
    # link or a CTA to a retired host is what nothing else notices, and the cap
    # must not be spent on internal links before reaching it.
    for target, found_on in sorted(seen_links.items(), key=lambda kv: _is_internal(kv[0], site_url)):
        status = already.get(target)
        if status is None:
            if checked >= LINK_CHECK_CAP:
                continue
            checked += 1
            res = _fetch(target, method="HEAD")
            # Some hosts refuse HEAD; a 405/501 gets one GET retry before we
            # call a link dead, so we don't hand the client false positives.
            if res["status"] in (405, 501, 0):
                res = _fetch(target)
            status = res["status"]
        if status == 0 or status >= 400:
            broken.append({
                "url": target,
                "status": status,
                "internal": _is_internal(target, site_url),
                "found_on": sorted(set(found_on)),
            })

    # Publish drift: the DB says published, the built site doesn't have it.
    # Means src/build/rebuild.js didn't run (or failed) after the last write.
    page_status = {p["path"]: p["status"] for p in pages}
    drift = [
        {"slug": p.get("slug"), "title": p.get("title"), "path": path}
        for p in published
        if (path := _post_path(p)) and page_status.get(path) != 200
    ]

    missing_headers = [h for h in EXPECTED_HEADERS if h not in root_headers]

    empty_page_fields = [f for f in PAGE_TEXT_FIELDS if not (config.get(f) or "").strip()]
    empty_legal = [f for f in LEGAL_FIELDS if not (config.get(f) or "").strip()]
    empty_biz = [f for f in BIZ_FIELDS if not (config.get(f) or "").strip()]

    social_contact_issues = _check_social_contact(config, site_url, page_html)
    duplicate_content = _check_duplicate_content(titles, descriptions)
    boilerplate_descriptions = _check_boilerplate_descriptions(titles, descriptions)
    structured_data = _check_structured_data(page_html, site_url)

    old_site_url = _get_old_site_url()
    old_site_redirects = _old_site_sweep(old_site_url, site_url) if old_site_url else None

    all_up = not down
    now = datetime.now(UTC)
    period = now.strftime("%Y-%m")

    history["runs"].append({
        "at": now.isoformat(timespec="seconds"),
        "all_up": all_up,
        "down": [d["path"] for d in down],
        "broken_links": len(broken),
        "slowest_ms": max((p["ms"] for p in pages), default=0),
    })
    _save_history(history)

    report = {
        "checked_at": now.isoformat(timespec="seconds"),
        "site_url": site_url,
        "company_name": config.get("company_name"),
        "sector": config.get("sector"),
        "availability": {
            "all_up": all_up,
            "checked": len(pages),
            "down": down,
        },
        "pages": pages,
        "slow_pages": slow,
        "heavy_pages": heavy,
        "broken_links": broken,
        # The complete set of internal targets that may legitimately exist, so
        # the agent rewrites a broken internal link to one of these and never
        # invents a route. Post URLs are each post's `url` in GET /api/blog/posts
        # (/blog/<slug> on sites before bl-site-package 1.36.2).
        "valid_internal_routes": page_routes,
        "links_checked": len(seen_links),
        "link_check_capped": checked >= LINK_CHECK_CAP,
        "publish_drift": drift,
        "tls": _tls_days_remaining(site_url),
        "tls_warn_days": TLS_WARN_DAYS,
        "missing_security_headers": missing_headers,
        # Operator finding, never a client one: an outdated instance is
        # redeployed by BigLobster, the client is not told "your site is old".
        "release": _release_drift(site_status),
        "sitemap": {
            "urls": sitemap_urls,
            "site_url_config": (config.get("site_url") or "").strip(),
            "not_indexable": not_indexable,
        },
        "image_issues": image_issues,
        "social_contact_issues": social_contact_issues,
        "duplicate_content": duplicate_content,
        # Advisory and probabilistic — reported apart from the mechanical
        # findings above, and never auto-fixed. See _check_boilerplate_descriptions.
        "boilerplate_descriptions": boilerplate_descriptions,
        "structured_data": structured_data,
        # None when the client never had a previous site (no OLD_SITE_URL).
        "old_site_redirects": old_site_redirects,
        "daily_tests": daily_tests,
        "backup": backup,
        "daily_tests_30d": _daily_tests_rollup(history),
        "empty_page_fields": empty_page_fields,
        "empty_legal_fields": empty_legal,
        "empty_business_fields": empty_biz,
        "posts": {"published": len(published), "total": len(posts)},
        "history": _rollup(history),
        "report_period": period,
        "report_due": _report_due(history, period),
    }

    report["customer_emails"] = _bl_site_customer_emails(report, history, site_url, token, daily_config)
    return report


def _bl_site_customer_emails(report: dict, history: dict, site_url: str, token: str, config: dict) -> dict:
    """The daily report and, on the first run of a month, the monthly summary
    (tools/maintenance_report.py writes both).

    They leave from BigLobster's own account (tools/maintenance_mail.py), like every other
    platform's, to the profile's ``MAINT_REPORT_EMAIL``: a client whose site mail breaks still
    gets the report that says so. A profile without the address, or a Hermes without the SMTP
    account, falls back to the client's own ``/api/site/notify`` as before. The site's own
    ``TEST:`` receipts stay on its mail server: they exist to prove it works.
    """
    recipient = maintenance_mail.customer_address()

    def notify(subject: str, body: str, operator_copy: bool) -> dict:
        return {**_send_notify(site_url, token, subject, body, operator_copy), "channel": "site_notify"}

    def send(subject: str, body: str, operator_copy: bool) -> dict:
        result = maintenance_mail.send(recipient, subject, body)
        if result["error"] in maintenance_report.NOT_ATTEMPTED:
            return notify(subject, body, operator_copy)
        return result

    return maintenance_report.deliver(
        history, site=report.get("company_name") or urllib.parse.urlparse(site_url).hostname or site_url,
        local_now=config["local_now"], tz=config["tz"], tz_name=config["tz_name"],
        findings=maintenance_report.bl_site_findings(report), labels=maintenance_report.BL_SITE_CHECKS,
        daily_key="daily_tests", send=send, save=lambda: _save_history(history),
        extra=maintenance_report.BL_SITE_EXTRA)


def bl_site_health(action: str = "check", period: Optional[str] = None, summary: Optional[str] = None) -> str:
    from tools.registry import tool_error

    unsupported = platform_refusal("bl_site_health")
    if unsupported:
        return tool_error(unsupported)
    if configured_platform() == "wordpress":
        return _wordpress_health(action, period, summary, tool_error)

    site_url, password = _get_site_credentials()
    if not site_url or not password:
        return tool_error(
            "BL_SITE_URL and/or BL_SITE_PANEL_PASSWORD are not set for this profile. "
            "This tool only works when run under a client's dedicated profile."
        )

    try:
        if action == "check":
            token = _get_jwt(site_url, password)
            return json.dumps(_run_check(site_url, token))

        if action == "record_report":
            return _record_report(period, summary)

        if action == "history":
            return _history_view()

        return tool_error(f"Unknown action '{action}'. Use 'check', 'history' or 'record_report'.")
    except RuntimeError as exc:
        return tool_error(str(exc))


def _record_report(period: Optional[str], summary: Optional[str]) -> str:
    history = _load_history()
    stamp = period or datetime.now(UTC).strftime("%Y-%m")
    if not _report_due(history, stamp):
        return json.dumps({"success": True, "period": stamp, "already_recorded": True})
    history["reports"].append({
        "period": stamp,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": (summary or "")[:2000],
    })
    _save_history(history)
    return json.dumps({"success": True, "period": stamp, "already_recorded": False})


def _history_view() -> str:
    history = _load_history()
    return json.dumps({
        "success": True,
        "rollup": _rollup(history),
        "runs": history["runs"][-30:],
        "reports": [r["period"] for r in history["reports"]],
        "daily_tests": history.get("daily_tests", [])[-14:],
    })


def _wordpress_check() -> dict:
    """The checks-only WordPress run (tools/site_adapters/wordpress_health.py), with the
    same history, uptime rollup and monthly ``report_due`` as a bl-site run, the day's
    critical points (wordpress_critical.py) and the customer's e-mails, sent from Hermes."""
    history = _load_history()
    site = wp_adapter.site_from_profile()
    report = wordpress_health.run_check(site, history)
    report["daily_critical"] = wordpress_critical.run_daily(
        site, history, answered={p["url"]: p["status"] for p in report["pages"]},
        authenticated=bool(report["rest_api"]["authenticated"]))
    config = _daily_test_config()
    local_now = _local_now(config["tz"])
    findings = maintenance_report.wordpress_findings(report)
    maintenance_report.record_daily(history, "daily_critical", local_now.date().isoformat(), findings["checks"])
    _save_history(history)
    period = report["checked_at"][:7]
    report.update(history=_rollup(history), report_period=period, report_due=_report_due(history, period))
    recipient = maintenance_mail.customer_address()

    def smtp(subject: str, body: str, _operator_copy: bool) -> dict:
        # OPERATOR_EMAIL gets a blind copy of every message (maintenance_mail.send).
        return maintenance_mail.send(recipient, subject, body)

    report["customer_emails"] = maintenance_report.deliver(
        history, site=urllib.parse.urlparse(site.site_url).hostname or site.site_url, local_now=local_now,
        tz=config["tz"], tz_name=config["tz_name"], findings=findings,
        labels=maintenance_report.WORDPRESS_CHECKS, daily_key="daily_critical", send=smtp,
        save=lambda: _save_history(history))
    return report


def _wordpress_health(action: str, period: Optional[str], summary: Optional[str], tool_error) -> str:
    try:
        if action == "check":
            return json.dumps(_wordpress_check())
        if action == "record_report":
            return _record_report(period, summary)
        if action == "history":
            return _history_view()
        return tool_error(f"Unknown action '{action}'. Use 'check', 'history' or 'record_report'.")
    except RuntimeError as exc:
        return tool_error(str(exc))


BL_SITE_HEALTH_SCHEMA = {
    "name": "bl_site_health",
    "description": (
        "Run the maintenance health check on this profile's bl-site-package client site. "
        "It is deterministic, and also reads/stamps the check's run history. "
        "action='check' fetches every fixed route, the legal pages, robots.txt/sitemap.xml and "
        "every published blog post, then returns availability, response times, page weight, broken "
        "links (internal and outbound), publish drift (posts the API calls published but that 404 "
        "on the built site), TLS certificate days remaining, missing security headers, sitemap URL "
        "count, images with no alt text or hotlinked from another host, empty page/legal/business "
        "config fields, a 30-day uptime rollup from previous runs, and 'report_due' — true when no "
        "monthly report has been recorded for the current month yet. "
        "It also returns 'social_contact_issues' (malformed WhatsApp/phone/e-mail endpoints and "
        "social profile URLs that no longer resolve), 'duplicate_content' (page titles or meta "
        "descriptions that are near-identical by string similarity, plus ones that are too short), "
        "'boilerplate_descriptions' (ADVISORY, and the only probabilistic finding in this report: "
        "meta descriptions judged generic enough to sit on any page of the site. Read 'status' "
        "first — 'skipped' means the check did not run and the empty 'generic' list proves "
        "nothing; 'truncated' means pages past the cap were never examined. Treat an entry as a "
        "suggestion to a human, never as a defect to fix mechanically), "
        "'structured_data' (JSON-LD blocks that fail to parse or are missing required schema.org "
        "fields), 'old_site_redirects' (only when the profile has OLD_SITE_URL: old paths that now "
        "dead-end on the new site; null otherwise), 'release' (the instance's deployed "
        "bl-site-package version vs the latest released on main; 'outdated' is true on ANY "
        "mismatch and null when either side is unknown — an outdated instance is reported to "
        "BigLobster, who redeploys it; it is never something to tell the client), and "
        "'daily_tests' — once per local day it runs live tests of the paths a visitor uses: "
        "uptime, the WhatsApp/phone links, a test contact submission and a test order that "
        "make the client's own site e-mail the owner a 'TEST: … funciona' receipt, plus a "
        "'TEST FALLIDO' alert copied to BigLobster when any check fails. The model must "
        "never trigger these itself: they run once per local day, and re-running the check "
        "the same day answers 'already_ran_today' without sending anything. "
        "'daily_tests_30d' summarises the last 30 days it ran (how many passed and how many "
        "times each check failed). "
        "'customer_emails' says which e-mails the check itself sent the client: the daily "
        "report (critical points first, then warnings) once per local day, and the previous "
        "month's summary on the first run of a month; null means it was not due. Never send or "
        "re-send them yourself. "
        "On a WordPress profile the check also returns 'daily_critical': its contact forms (found "
        "on the key pages, endpoints checked, nothing submitted), the WooCommerce order path (a "
        "throwaway cart, never an order) and the key pages' buttons and contact links. "
        "action='history' returns the stored run history without checking anything. "
        "action='record_report' stamps the monthly report as delivered for 'period' (YYYY-MM, "
        "defaults to the current month) so it is never produced twice. "
        "This tool never writes to the client's site — apply fixes with bl_site_publish."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["check", "history", "record_report"],
                "description": "Which operation to perform.",
            },
            "period": {
                "type": "string",
                "description": "Month as YYYY-MM for record_report. Defaults to the current month.",
            },
            "summary": {
                "type": "string",
                "description": "Optional one-paragraph summary stored alongside a recorded report.",
            },
        },
        "required": ["action"],
    },
}

# Own toolset, deliberately separate from bl_site_publish: this tool used to
# share that toolset, and every job whose enabled_toolsets included
# "bl_site_publish" got bl_site_health schema-visible whether its prompt
# asked for it or not — confirmed live on Shoroban's SEO/GEO On-Site job,
# which reached for bl_site_health unprompted and never got back on script.
# Only maintenance/bl-site-package-maintenance.prompt should ever see this.
def register(ctx) -> None:
    """Add this tool to Hermes. Called by the bundled `bl_site` plugin (plugins/bl_site/)."""
    ctx.register_tool(
        name="bl_site_health",
        toolset="bl_site_health",
        schema=BL_SITE_HEALTH_SCHEMA,
        handler=lambda args, **kw: bl_site_health(
            action=args.get("action", "check"),
            period=args.get("period"),
            summary=args.get("summary"),
        ),
    )
