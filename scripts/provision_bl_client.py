#!/usr/bin/env python3
"""Provision a rented bl-site-package agent for a new client — the
deterministic version of the manual runbook in AGENT_RENTAL_SETUP.md.

Replaces the CEO-via-Telegram + Hermes-follows-a-markdown-runbook flow with
one call: creates the client's isolated profile, writes its SOUL.md, config.yaml
(the base/orchestrator model and the keys the next boot would write — without it
the profile has no model and every cron run 400s), and .env (BL_SITE_URL /
BL_SITE_PANEL_PASSWORD / their own OPENROUTER_API_KEY — BYOK, never
BigLobster's own keys), and registers one cron
job per agent they ordered, each pointed at the *shared* prompt template for
that agent (gap-hunter/bl-site-package-gap-hunter.prompt, etc.) — no per-client
prompt file is ever created.

Two callers, one code path:

* the CEO (or Hermes acting on the CEO's explicit request) running it by hand
  for a rental ordered through the manual flow, and
* ``hermes_cli/bl_rental_webhook.py`` — the authenticated, payment-confirmed
  webhook BigLobster's Stripe side calls, which provisions with no human in
  the per-order loop. See AGENT_RENTAL_SETUP.md for that contract.

Both go through ``provision()`` so an LLM can never skip a runbook step (e.g.
forgetting to validate the key before the job goes live).

The ``site-setup`` agent is the *Site Launch* checkout product. Ordering it
requires ``--questionnaire`` — the buyer's structured form answers — and
applies bl-site-package's fixed five-page template deterministically
(``scripts/bl_site_setup.py``) before scheduling the one-shot copywriting job.

Usage (must run with the repo's venv Python — the bare `python3` on PATH
won't have PyYAML and other deps this imports, e.g. via cron/jobs.py):
    .venv/bin/python3 scripts/provision_bl_client.py \\
        --slug bl-cliente-nieto \\
        --client-name "Francisco Nieto" \\
        --site-url https://cliente.biglobster.top \\
        --panel-password '...' \\
        --openrouter-key sk-or-... \\
        --agents gap-hunter,seo,onboarding-content,product-articles,infographic,maintenance \\
        --old-site-url https://their-old-site.example.com \\
        --runs-per-week 2   # optional; default 2, 7 = daily

Blog covers and page images go through the OpenRouter image plugin on the
client's own `--openrouter-key`, never BigLobster's, on the image model the
service env sets (`OPENROUTER_IMAGE_MODEL`). A rental has no FAL path (Brais,
2026-12-16); agents never block on a missing image.

`--old-site-url` is required when `onboarding-content` is ordered: a one-shot
agent that scans the old site once, shortly after provisioning, and populates
the new site's blank pages from it. Omit it if the client has no existing site.

`product-articles` (*Product Guide Agent*) is daily, like gap-hunter, and only
makes sense for a client with a catalogue: each run publishes one buying/usage
guide built around real products from the client's own shop, live, with the CTA
button on the featured product's sheet. It needs no extra flags.

`shorts` is the *Social Shorts* subscription product: a daily job that turns one
not-yet-processed blog post into 3-5 vertical MP4s for Instagram Reels and
TikTok, plus a `captions.md` of per-network copy, written into the profile's
`workspace/shorts/<slug>/`. Video and caption text are in English by design; the
job's report stays Spanish like the rest of the fleet. Rendering is local ffmpeg
(`plugins/shorts`) with the profile's configured TTS voice, so the marginal cost
of a video is zero. Its stock B-roll is Mixkit's free footage, which needs no key, so the
customer brings one key only, OpenRouter (Brais, 2026-12-20). `--pexels-key` stays
optional: when given (the client's own, never ours) the agent searches Pexels first, and
Mixkit when Pexels has nothing. A rental provisioned before
2026-12-16 that holds a `FAL_KEY` also gets one AI-generated 4s opening hook per
video via the existing `video_generate` tool; every other falls back to stock.
It requires no `--old-site-url` and never posts to any social network — it
produces files a human uploads.

`maintenance` is the *Website Maintenance* subscription product: a daily
deterministic health check (`tools/bl_site_health_tool.py`) plus a closed list
of mechanical fixes, and one client-facing report per calendar month. Its daily
run also performs live tests (uptime, contact links, a test form submission and
a test order) and e-mails the client the `TEST:` results before 06:00 in their
own timezone — `--maint-tz` for the zone, `--maint-ready-hour` for that hour.
It requires no extra flags besides those two defaults, but it *uses*
`--old-site-url` when one is given: the check then also sweeps the old site's
published paths and reports the ones that now dead-end. It is not listed in AGENTS_REQUIRING_OLD_SITE because it degrades
cleanly without one.

`geo-scout` is the *Off-Site GEO Scout*, on both platforms: once a week it finds one public
thread or page where the client can earn a mention answer engines cite, drafts the text, and
e-mails it to the client's report address (`--report-email`, MAINT_REPORT_EMAIL) in
`--customer-lang`, from BigLobster's account. Without that address it mails nobody.

Removing a client (unchanged from the runbook — still manual, still
confirmed by hand): remove its cron jobs, then `hermes profile delete <slug>`.
"""

import argparse
import contextlib
import json
import os
import sys
import urllib.error
import urllib.request
import zoneinfo
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
os.environ.setdefault("HERMES_HOME", os.path.join(os.path.expanduser("~"), ".hermes"))

from hermes_cli.profiles import (  # profile-create: ok — a rental gets no bundled skills or default plugins
    create_profile,
    get_profile_dir,
    normalize_profile_name,
    profile_exists,
    validate_profile_name,
)
from cron.jobs import compute_next_run, create_job, list_jobs, update_job
from hermes_cli.fork_ext.private_files import source_path
from hermes_time import now as hermes_now
from scripts.bl_site_setup import apply_site_template, validate_answers
from tools.maintenance_mail import valid_address
from tools.site_adapters import wordpress as wp_adapter
from tools.site_adapters import writing_pace
from tools.site_adapters.base import DEFAULT_PLATFORM, PUBLISH_MODES

# agent key -> (prompt_source relative to repo root, display name, schedule kind,
#               enabled toolsets)
# schedule kind "daily" = recurring via pick_stagger_schedule(); "once" = single
# run a few minutes after provisioning (see provision()).
#
# The toolsets entry is what the job's agent may call. None means "the cron
# default", which is `_HERMES_CORE_TOOLS` in toolsets.py — an allowlist that
# does NOT contain this fork's own tools. That gap is not theoretical: the
# Product Sheet Writer ran for five days against a prompt telling it to call
# `bl_site_product`, never had the tool in its schema, and reached the function
# by importing the module under execute_code instead. Every run reported
# success. Naming the toolsets here is what keeps a rented agent's prompt and
# its actual capabilities from drifting apart silently.
#
# Declaring toolsets *restricts* the job to them, which is the point twice
# over: the agent gets what its prompt names, and nothing else — no terminal,
# no execute_code — so the workflow cannot be short-circuited into a script,
# and the unused schemas stop riding along in every cached prefix.
AGENT_SOURCES = {
    # Each content agent's list is a superset of the tools its runs actually
    # used, plus the `bl_site_publish` its prompt has always instructed and
    # never had. Nothing an agent relies on is removed — terminal and file stay,
    # so a run that still reaches the site over the shell keeps working — while
    # the schema drops from 52 tools to roughly a dozen.
    #
    # `todo` is listed because all three prompts use it and it lives in the
    # core set; declaring toolsets would otherwise take it away silently. That
    # is the trap in restricting: it removes as well as adds.
    "gap-hunter": (
        "gap-hunter/bl-site-package-gap-hunter.prompt",
        "Content Gap Hunter",
        "daily",
        ["bl_site_publish", "image_gen", "web", "file", "terminal", "skills", "todo"],
    ),
    # seo: the list bl-shoroban's live job runs daily with (2026-12-10). Its prompt
    # publishes only through bl_site_publish (bl_site_redirect is in that toolset)
    # and reads the site's API over the shell.
    "seo": ("onsite-seo/bl-site-package-seo-agent.prompt", "SEO/GEO On-Site", "daily",
            ["bl_site_publish", "terminal"]),
    "onboarding-content": (
        "onboarding-content/bl-site-package-onboarding-content.prompt",
        "Onboarding Content Agent",
        "once",
        None,
    ),
    # Publishes ONE buying/usage guide per run ("cómo elegir…", "X vs Y"),
    # built around real products from the client's own catalogue, with the CTA
    # button on the featured product's sheet. Only useful to a client with a
    # catalogue: with none, every run goes [SILENT]. Reads the catalogue through
    # the public /api/products endpoints, so it gets the same list as
    # gap-hunter — it has to reach `bl_site_publish`, which it never could
    # while this entry was None.
    "product-articles": (
        "product-articles/bl-site-package-product-articles.prompt",
        "Product Guide Agent",
        "daily",
        ["bl_site_publish", "image_gen", "web", "file", "terminal", "skills", "todo"],
    ),
    # Writes the product sheets the distributor never wrote. Only useful to a
    # client whose catalogue comes from a distributor feed — it works from the
    # feed's own specifications, barcode and documents, so a client with no
    # feed has nothing for it to read and every run would go quiet.
    #
    # Daily and open-ended, unlike the content agents: the queue is thousands
    # of products long, a run takes ten, and it stops on its own once every
    # sellable product has a sheet or a recorded reason for not having one.
    # `bl_site_product` carries both bl_site_product and product_enrich; `web`
    # carries web_search. That is the whole of what this prompt asks for.
    "product-sheets": (
        "product-sheets/bl-site-package-product-sheets.prompt",
        "Product Sheet Writer",
        "daily",
        ["bl_site_product", "web"],
    ),
    # Adds ONE inline-SVG infographic (or one HTML table) to ONE existing blog
    # post per run, editing it in place. Needs no --old-site-url: it only ever
    # reads the client's own blog. Goes quiet ([SILENT]) once every post already
    # carries one, so it's safe to leave scheduled daily on a small blog.
    #
    # Shares ONE prompt with the biglobster job; the lane is resolved at runtime
    # from BL_SITE_URL.
    #
    # `image_gen` IS required. It was removed in September when raster
    # generation was dropped — an image model misspells its own labels and
    # renders hex codes as text — and the poster format brought it back under a
    # rule that makes those failures impossible: the artwork carries NO
    # information, so every label and figure is inline SVG over it. Without the
    # toolset entry the agent cannot call image_generate at all and silently
    # ships a plain SVG instead, which is what a live run did on 2026-09-23:
    # no error, no report, just a quietly downgraded graphic.
    "infographic": (
        "infographic/infographic-engineer.prompt",
        "Infographic Engineer",
        "daily",
        ["bl_site_publish", "image_gen", "file", "terminal", "skills", "todo"],
    ),
    # The "Website Maintenance" subscription product. Daily, like gap-hunter:
    # availability and publish-drift are only meaningful checked often, and a
    # weekly cadence would let a site sit broken for six days. The monthly
    # client report is NOT a second job — bl_site_health returns report_due
    # once per calendar month, so the same daily run produces it exactly once
    # (two jobs would race for the same "have I reported yet" state).
    "maintenance": (
        "maintenance/bl-site-package-maintenance.prompt",
        "Website Maintenance",
        "daily",
        ["bl_site_publish", "bl_site_health", "terminal", "file", "todo"],
    ),
    # The "Site Launch" checkout product. One-shot, like onboarding-content,
    # but it is the *whole* create-your-website job: the deterministic half
    # (setup wizard, identity/legal fields, logo) runs in-process here via
    # scripts/bl_site_setup.py BEFORE the job is scheduled, and this prompt
    # only writes copy into the same fixed five-page field list. Needs no
    # --old-site-url: a buyer with no previous site is the normal case.
    #
    # Its list is what the prompt calls: bl_site_publish (site_context to read the site, the
    # page fields, upload_image, create_blog_post), image_generate, web_extract for the old
    # site, todo. `file` for notes in its own home. No terminal: with
    # the cron default (None) the job had no bl_site_publish at all, read the site over the shell
    # with a panel token it saved to disk, spent its 90 turns and published nothing
    # (bl-prueba-smart, 2026-12-21).
    "site-setup": (
        "site-setup/bl-site-package-site-setup.prompt",
        "Site Launch",
        "once",
        ["bl_site_publish", "image_gen", "web", "file", "todo"],
    ),
    # The "Content Updater" subscription product. The only rented agent whose
    # job is CHANGING prose that is already live — every other one here adds.
    #
    # Its toolset is deliberately narrow. `web` is the expensive half and the
    # whole point: a change it cannot source is a change it does not make. It
    # gets `file` for its own ledger in the profile home (not the client's
    # site) and NOT `terminal`, so there is no shell to reach the site through
    # if the prompt's two-lane rule ever gets in its way.
    #
    # Publishes straight to the live site, like gap-hunter. What makes that
    # defensible is not a review step but that the site keeps the previous
    # version of every article and the client can restore it from their panel
    # in one click (Blog -> Historial). The agent stamps `author` so that
    # history says who changed what, and its report always tells the client
    # how to undo.
    #
    # Requires the client's site to run bl-site-package >= 1.8.0, which added
    # the revision history and the lost-update guard. The prompt checks for
    # `content_hash` on its first read and refuses to edit anything if the
    # site predates it — editing with no way back is the one thing this agent
    # must not do.
    "content-updater": (
        "content-updater/bl-site-package-content-updater.prompt",
        "Content Updater",
        "daily",
        ["bl_site_publish", "web", "file", "todo"],
    ),
    # The "Translation Reviewer" subscription product. Only useful on a
    # multi-language site: bl-site-package >= 1.36.0 translates every agent post
    # itself, one model call per language, so a site with one language has no
    # translation rows and this agent answers [SILENT] every run.
    #
    # Each run reviews ONE translated post against its original and rewrites it
    # in place with update_blog_post, stamped with author "translation-reviewer"
    # and base_hash, and reversible from Blog -> Historial like every other
    # on-site edit. Its toolset is deliberately narrow: `file` is for its ledger
    # in the profile home, and it gets no `web` (it judges language, not facts)
    # and no `terminal`.
    "translation-reviewer": (
        "translation/bl-site-package-translation-reviewer.prompt",
        "Translation Reviewer",
        "daily",
        ["bl_site_publish", "file", "todo"],
    ),
    # The "Social Shorts" subscription product. Turns ONE existing blog post per
    # run into 3-5 vertical MP4s plus a captions.md of Instagram/TikTok copy,
    # rendered locally with ffmpeg (plugins/shorts). Needs no --old-site-url: it
    # only reads the client's own blog. Like infographic, it marks each post
    # done with a sentinel and goes [SILENT] once the blog is exhausted, so it
    # is safe to leave scheduled daily. Stock B-roll is Mixkit's free footage (no key),
    # or Pexels first when the profile holds its own PEXELS_API_KEY; FAL_KEY, on an older
    # rental that still holds one, additionally buys an AI-generated opening hook.
    # The WordPress lane's list: the two prompts call the same tools (list_posts, get_post,
    # update_blog_post, shorts_render, video_generate, write_file). It ran with None, the cron
    # default, which carries none of the fork tools, so it could never render (2026-12-13).
    # The "Off-Site GEO Scout" subscription product (customer lane, 2026-12-14). Once a week it
    # finds ONE public thread or page where the customer's business can earn a mention answer
    # engines cite, drafts the text, and e-mails it to the customer (geo_scout send_brief, from
    # BigLobster's account to MAINT_REPORT_EMAIL). It never writes to the site and needs no
    # site credential: `geo_scout` keeps its ledger in the profile home and `web` reads public
    # pages. No terminal, no file, no todo (the prompt plans nothing). One prompt for both platforms; BigLobster's own scout
    # (offsite-geo/geo-scout.prompt, biglobster store) is a separate job, untouched.
    "geo-scout": (
        "offsite-geo/customer-geo-scout.prompt",
        "Off-Site GEO Scout",
        "daily",
        ["geo_scout", "web"],
    ),
    "shorts": (
        "shorts/bl-site-package-shorts.prompt",
        "Social Shorts",
        "daily",
        ["bl_site_publish", "shorts", "video_gen", "file", "todo"],
    ),
}

# The agents a WordPress site can rent today (docs/platform-agnostic-agents.md, phase 1), with
# their WordPress prompt. Same tuple shape as AGENT_SOURCES. The Content Gap Hunter: it
# creates posts and reads nothing but the blog, so it needs no page, redirect, translation
# or catalogue write that WordPress lacks. Its prompt is a lane of its own because the bl-site
# one reads bl-site-package's public API over the shell; the writing rules the two share are
# held identical by tests/tools/test_bl_site_gap_hunter_contract.py. No terminal: there is no
# site API for it to curl, and site_context / search_products replace those reads.
WORDPRESS_AGENT_SOURCES = {
    "gap-hunter": (
        "gap-hunter/wordpress-gap-hunter.prompt",
        "Content Gap Hunter",
        "daily",
        ["bl_site_publish", "image_gen", "web", "file", "skills", "todo"],
    ),
    # Social Shorts only reads the blog. The bl-site lane marks a post done by appending a
    # sentinel to its body, which on WordPress would rewrite the owner's post; this lane keeps
    # a ledger in the profile home instead (bl_site_publish list_processed / mark_processed),
    # so it never writes the site. No terminal: shorts_render runs ffmpeg in-process, and
    # video_generate (video_gen, off by default) is the optional FAL hook of older
    # rentals. Delivers the folder, like bl-site.
    "shorts": (
        "shorts/wordpress-shorts.prompt",
        "Social Shorts",
        "daily",
        ["bl_site_publish", "shorts", "video_gen", "file", "todo"],
    ),
    # One buying guide per run around real WooCommerce products. Its prompt is a lane of its
    # own for the same reason as gap-hunter's (tests/tools/test_bl_site_product_articles_contract.py
    # holds the shared writing rules); the catalogue comes from product_facets / list_products /
    # get_product / list_guides. Sold only to a site whose shop lists products
    # (_check_catalogue): without one every run would go [SILENT].
    "product-articles": (
        "product-articles/wordpress-product-articles.prompt",
        "Product Guide Agent",
        "daily",
        ["bl_site_publish", "image_gen", "web", "file", "skills", "todo"],
    ),
    # Website Maintenance, checks only (docs §5/§6): we do not host the site, so no
    # restores, no form/order tests and no fixes. bl_site_health runs the WordPress check
    # set (tools/site_adapters/wordpress_health.py); the agent has nothing that writes to
    # the site, not even bl_site_publish, and no terminal. Daily, with the monthly report.
    "maintenance": (
        "maintenance/wordpress-maintenance.prompt",
        "Website Maintenance",
        "daily",
        ["bl_site_health", "todo"],
    ),
    # Rewrites only posts an agent wrote, and only when WordPress already holds the current
    # text as a revision (the owner's undo, Entradas -> Revisiones); for the owner's own
    # posts, or when it may not write, its report carries the proposed change instead.
    # update_blog_post enforces both for author "content-updater" (wordpress_publish.py
    # check_undoable_edit). Same toolset as the bl-site lane, which already had no terminal;
    # the shared rules are held by tests/tools/test_content_updater_wordpress_contract.py.
    "content-updater": (
        "content-updater/wordpress-content-updater.prompt",
        "Content Updater",
        "daily",
        ["bl_site_publish", "web", "file", "todo"],
    ),
    # SEO/GEO On-Site. Fixes what agents wrote (internal links, title, excerpt, meta
    # description) and reports everything on pages and owner posts as recommendations.
    # bl_site_redirect rides in the bl_site_publish toolset; on WordPress it needs the
    # Redirection plugin and saves redirects disabled. Shared rules pinned by
    # tests/tools/test_bl_site_seo_contract.py.
    "seo": (
        "onsite-seo/wordpress-seo-agent.prompt",
        "SEO/GEO On-Site",
        "daily",
        ["bl_site_publish"],
    ),
    # The Infographic Engineer: one SVG (or table) per run into an agent-written post. Its own
    # prompt because the bl-site lane runs its pipeline as scripts over the shell; here every
    # step is a site_infographic action (sanitiser, validator, palette, plates, splice), and
    # tests/tools/test_wordpress_infographic_contract.py holds the drawing rules word for word
    # to the shared prompt. No terminal and no file tools: nothing reaches the site but the
    # figure that tool built.
    "infographic": (
        "infographic/wordpress-infographic-engineer.prompt",
        "Infographic Engineer",
        "daily",
        ["bl_site_publish", "site_infographic", "image_gen", "skills", "todo"],
    ),
    # The Off-Site GEO Scout: the same prompt and toolset as the bl-site lane. It reads only
    # public pages and the profile's own geo_scout ledger, so the platform makes no difference.
    "geo-scout": AGENT_SOURCES["geo-scout"],
}
# WordPress agents that need a WooCommerce catalogue (wc/store/v1 with at least one product).
WORDPRESS_AGENTS_REQUIRING_CATALOGUE = {"product-articles"}
PLATFORMS = (DEFAULT_PLATFORM, "wordpress")


def _agent_sources(platform: str) -> dict:
    return WORDPRESS_AGENT_SOURCES if platform == "wordpress" else AGENT_SOURCES


def _check_platform(platform: str, site_url: str, wp_user: str | None, wp_app_password: str | None) -> None:
    """Refuse a platform or WordPress credentials that cannot work, before anything exists."""
    if platform not in PLATFORMS:
        raise ValueError(f"--platform {platform!r}: use one of {', '.join(PLATFORMS)}.")
    if platform != "wordpress":
        return
    if not wp_user or not wp_app_password:
        raise ValueError(
            "--platform wordpress needs --wp-user and --wp-app-password: the WordPress user "
            "and the Application Password the client created for the agents.")
    if not site_url.startswith("https://"):
        raise ValueError("--platform wordpress needs an https:// --site-url: WordPress only "
                         "accepts Application Passwords over HTTPS.")


def _validate_wordpress(site_url: str, wp_user: str, wp_app_password: str) -> None:
    """Sign in once and check the user may write posts and upload covers."""
    site = wp_adapter.WordPressSite(site_url, wp_user, wp_app_password)
    try:
        caps = site.me().get("capabilities") or {}
    except wp_adapter.WordPressError as exc:
        raise KeyValidationError(
            f"WordPress refused the Application Password for {wp_user!r} at {site_url}: {exc}") from exc
    missing = [c for c in ("edit_posts", "upload_files") if not caps.get(c)]
    if missing:
        raise KeyValidationError(
            f"The WordPress user {wp_user!r} may not {' or '.join(missing)}: give it the Author "
            "role or higher.")


def _check_catalogue(platform: str, site_url: str, wp_user: str | None, wp_app_password: str | None,
                     agents: list[str]) -> None:
    """Refuse an agent that needs a shop on a WordPress site without WooCommerce products.

    A ValueError, like any other order that cannot work: the connect page shows it as an
    invalid order, never as a bad key. The text is the customer's, so it is Spanish.
    """
    if platform != "wordpress" or not WORDPRESS_AGENTS_REQUIRING_CATALOGUE & set(agents):
        return
    site = wp_adapter.WordPressSite(site_url, wp_user, wp_app_password)
    if not wp_adapter.has_catalogue(site):
        raise ValueError(
            "La Guía de producto necesita una tienda WooCommerce con productos "
            f"publicados, y {site_url} no tiene ninguno a la vista (no responde la API de tienda "
            "de WooCommerce, wc/store/v1, o su catálogo está vacío). Quita este agente del pedido "
            "o activa WooCommerce y publica tus productos antes de conectar la web.")


def _validate_site_login(platform: str, site_url: str, wp_user: str | None, wp_app_password: str | None) -> None:
    """A WordPress profile's sign-in, checked with the keys. A bl-site one is checked by
    the site template (site-setup) or on the agents' first run, as before."""
    if platform == "wordpress":
        _validate_wordpress(site_url, wp_user, wp_app_password)


def _soul(client_name: str, platform: str) -> str:
    soul = SOUL_TEMPLATE.format(client_name=client_name)
    return soul.replace("bl-site-package", "WordPress") if platform == "wordpress" else soul


# Some agents run on a stronger model than the profile's base model, still on
# the client's own key. The reviewer exists to improve on the site's own
# translator (openai/gpt-oss-120b), so reviewing on a model no better than it
# would add little. The pin is validated like the base model before anything is
# created.
AGENT_MODEL_PINS = {"translation-reviewer": "moonshotai/kimi-k3.1-pro"}


def _pinned_models(agents) -> list[str]:
    """Every distinct model the ordered agents pin, for validation up front."""
    return sorted({AGENT_MODEL_PINS[a] for a in agents if a in AGENT_MODEL_PINS})


def _job_model(agent_key: str) -> dict:
    """The job kwargs that pin this agent's model; empty when it has no pin."""
    pin = AGENT_MODEL_PINS.get(agent_key)
    return {"model": pin, "provider": "openrouter"} if pin else {}


# The model a new bl-site-package site runs its panel agent and its translations on
# (bl-site-package src/ai/agent-config.js DEFAULT_AGENT_MODEL), mirrored here.
SITE_AGENT_MODEL = "anthropic/claude-haiku-5.5"


def _site_agent_model(openrouter_key: str) -> tuple[str | None, str]:
    """The ``ai_model`` to write on a new site: None keeps the site's own default when this key
    can call it, else the fleet's model when that one answers. OpenRouter can refuse a model for
    one account only (403 «prohibited due to a violation of provider Terms Of Service» on Haiku,
    bl-prueba-smart2 2026-12-21), and then every translation failed and /es, /en were 404s.
    Returns ``(model, note)``; the note names what was refused, for the report. A spending limit
    is not the model's fault: :class:`KeyBudgetError` propagates."""
    try:
        _validate_model_call(openrouter_key, SITE_AGENT_MODEL)
        return None, ""
    except KeyBudgetError:
        raise
    except KeyValidationError as exc:
        refused = str(exc)
    except (ValueError, OSError):  # OpenRouter unreachable: the base model check above just answered
        return None, ""
    fallback = default_model()
    try:
        _validate_model_call(openrouter_key, fallback)
    except KeyBudgetError:
        raise
    except (ValueError, OSError) as exc:  # KeyValidationError included: refused, or unreachable
        return None, f"{refused}; the fallback {fallback} could not be used either: {exc}"
    return fallback, f"{refused}; the site uses {fallback} instead"


def _validate_agent_pins(openrouter_key: str, agents: list[str]) -> None:
    """Check every distinct agent pin is callable, like the base model."""
    for pin in _pinned_models(agents):
        _validate_model_call(openrouter_key, pin)


# Agents that need --old-site-url (the client's existing site to migrate/read from).
AGENTS_REQUIRING_OLD_SITE = {"onboarding-content"}

# site-setup and onboarding-content both do the initial page fill. Ordering
# both would have two one-shot jobs racing to write the same fields.
MUTUALLY_EXCLUSIVE_AGENTS = ("site-setup", "onboarding-content")

# Delay before the one-shot onboarding-content job fires — long enough that
# the profile/.env writes below are certainly flushed to disk first.
ONBOARDING_CONTENT_DELAY = "in 5m"  # a bare "5m" is a RECURRING interval in cron/jobs.py

# Base/orchestrator model for the rented profile. Billed to the CLIENT's own
# BYOK OpenRouter key (profile .env OPENROUTER_API_KEY), so the default is the
# cheap orchestrator the auditor already uses. A profile with no config.yaml
# has NO base model, and the orchestrator loop then calls OpenRouter with no
# model → RuntimeError: 400 "No models provided" and the agent silently does
# nothing (confirmed on bl-shoroban, 2026-07-24). Override with --model.
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"


def default_model() -> str:
    """The fleet's model, ``HERMES_DEFAULT_MODEL`` (service env, stamped on every profile at boot),
    else DEFAULT_MODEL. Without it a new rental ran DEFAULT_MODEL until the next boot re-stamped
    it: the undated alias, ~7x the fleet's dated snapshot on cached input (canary, 2026-12-16)."""
    return os.environ.get("HERMES_DEFAULT_MODEL", "").strip() or DEFAULT_MODEL


SOUL_TEMPLATE = """# {client_name} — Hermes Agent (rented, bl-site-package)

You are Hermes Agent, an intelligent AI assistant created by Nous Research.

## Scope
- This profile is dedicated to ONE bl-site-package client: {client_name}.
- Their site is `BL_SITE_URL` (this profile's .env) — the only site you ever touch.
- You publish exclusively through the `bl_site_publish` tool. Never git, never PR,
  never another client's site or profile.
- Never modify, overwrite, or delete SOUL.md — restored automatically.

## Communication
- Reply in Spanish unless the client's own site config says otherwise.
- Escalate to the CEO only for: destructive ops, ambiguous requirements, security concerns.
- Never send/publish/schedule anything externally beyond what the agent's own
  prompt already authorizes (draft-only blog posts, direct on-site text edits).
"""


class KeyValidationError(ValueError):
    """The client's own BYOK credentials are bad — not an infrastructure fault.

    Kept distinct from the generic ValueError so the payment-confirmed webhook
    can answer "the key the buyer gave us is rejected, ask them for a new one"
    (400, don't retry) instead of "something broke, retry" (502). It stays a
    ValueError so the CLI's existing handler keeps catching it.
    """


class KeyBudgetError(KeyValidationError):
    """The key is real but may not spend right now: no credit left (402), or a spending limit
    reached (403 «Workspace daily budget of $2.00 exceeded», «Key limit exceeded»). The customer
    raises the limit or adds credit and retries with the SAME key; connecting OpenRouter again
    would only mint another key under the same limit (Smart Servicios, 2026-12-21)."""


_BUDGET_WORDS = ("budget", "limit", "credit", "insufficient")


def _openrouter_refusal(exc: urllib.error.HTTPError, what: str) -> KeyValidationError:
    """The error for OpenRouter's refusal ``exc``: :class:`KeyBudgetError` for a spending limit or
    no credit, else :class:`KeyValidationError`. The message keeps OpenRouter's own words (never
    the key, which no OpenRouter error body carries)."""
    body = exc.read().decode(errors="replace")[:500]
    budget = exc.code == 402 or (exc.code == 403 and any(w in body.lower() for w in _BUDGET_WORDS))
    return (KeyBudgetError if budget else KeyValidationError)(f"{what}: HTTP {exc.code} — {body}")


def _validate_openrouter_key(key: str) -> None:
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/auth/key",
        headers={"Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                raise KeyValidationError(f"OpenRouter key check returned HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        raise _openrouter_refusal(exc, "OpenRouter key rejected") from exc
    except urllib.error.URLError as exc:
        raise ValueError(f"Could not reach OpenRouter to validate the key: {exc.reason}")


def _validate_pexels_key(key: str) -> None:
    """Prove the client's own Pexels key works BEFORE the shorts jobs go live.

    Mirrors _validate_openrouter_key. Pexels has no dedicated key-check
    endpoint, so we make the cheapest real query there is (one result) — it
    costs one of the client's 200/hour and proves both auth and quota headroom.
    401/403 is a bad key; 429 means the key is real but already throttled,
    which is worth failing on here rather than discovering it on the first
    cron run. Anything else, or unreachable, is treated as "couldn't verify"
    rather than a hard fail, so a Pexels API change never bricks provisioning.
    """
    # Pexels refuses Python's default User-Agent with a 403 that reads like a bad key
    # (2026-12-20: a key the connect page had accepted was rejected here).
    req = urllib.request.Request(
        "https://api.pexels.com/v1/search?query=test&per_page=1",
        headers={"Authorization": key, "User-Agent": "biglobster-provisioner/1 (+https://biglobster.top)"},
    )
    try:
        urllib.request.urlopen(req, timeout=15).close()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise KeyValidationError(
                f"Pexels key rejected: HTTP {exc.code} — check the key is correct. "
                "The client gets one free at https://www.pexels.com/api/."
            )
        if exc.code == 429:
            raise KeyValidationError(
                "Pexels key is already rate-limited (HTTP 429). It is valid but "
                "has no headroom right now — the free tier is 200 requests/hour "
                "and 20,000/month. Retry later or use a different key."
            )
        # Other status: past auth, or the endpoint drifted — accept.
    except urllib.error.URLError as exc:
        print(
            f"Warning: could not reach Pexels to validate the key ({exc.reason}); continuing.",
            file=sys.stderr,
        )


def _validate_model_call(key: str, model: str) -> None:
    """Prove the profile can actually make a model call before it goes live.

    The key check above only proves the key is *valid*; it says nothing about
    whether the chosen model is callable on this client's account (typo'd id,
    model retired, no credits for it). Because the one-shot onboarding-content
    job auto-removes itself after its single run, a first run that 400s can't
    be re-run by id — so we validate the model here, BEFORE the profile and its
    jobs are created, and fail loudly instead of every cron run failing
    silently. Costs one 1-token completion, billed to the client's own key.
    """
    body = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1}
    ).encode()
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status != 200:
                raise KeyValidationError(f"Model check for '{model}' returned HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        raise _openrouter_refusal(exc, f"Model '{model}' is not callable on this key") from exc
    except urllib.error.URLError as exc:
        raise ValueError(f"Could not reach OpenRouter to validate the model: {exc.reason}")


def _write_config(profile_dir: Path, model: str, *, environ=None) -> Path:
    """Write the profile's config.yaml with a base/orchestrator model.

    Only the model block is written — everything else is deep-merged from
    DEFAULT_CONFIG at runtime (see hermes_cli.config.load_config), so this
    mirrors exactly what `hermes -p <slug> config set model.default …` produces.
    Without this file the profile has no base model at all (the Shoroban bug).

    Every profile this function writes IS a rented tenant (it's only ever
    called from provision(), never for a BigLobster-owned profile), so
    web.search_backend is always pinned to the free ddgs backend — never
    Exa, which would bill the tenant's web_search calls to BigLobster's own
    account (issue #174). docker/cont-init.d/03-biglobster-config's boot
    reconciler (§2, is_rented branch) re-asserts the same key on every boot,
    so a client can't drift off it even by hand-editing config.yaml; writing
    it here too means a client's FIRST job — which can fire as soon as 5
    minutes after provisioning — gets it immediately, without waiting for
    the next container restart.

    The same holds for every other key the boot writes on a profile, so the
    file is passed through ``config_pins.reconcile_profile_cfg`` (the boot's
    own per-profile reconcile, ``environ`` = the service env) before it is
    written: ``provider_routing.data_collection: deny``, the Langfuse plugin,
    the turn budget, and the image backend: images go through the OpenRouter
    plugin on the client's own key (``image_gen.provider: openrouter``), on the
    model the service env names, never one written here. The canary's first job ran on the
    bare file on 2026-12-16: no image backend, no ``deny``, no trace. A test
    holds the result equal to what the next boot writes.
    """
    import hermes_yaml as yaml

    from hermes_cli.fork_ext.config_pins import reconcile_profile_cfg

    data: dict = {
        "model": {"default": model, "provider": "openrouter"},
        "web": {"search_backend": "ddgs"},
    }
    reconcile_profile_cfg(data, profile_dir.name, os.environ if environ is None else environ,
                          is_rented=True)

    config_path = profile_dir / "config.yaml"
    # Keep the schema stamp. ``create_profile`` may already have written a stamped file, and this one
    # replaces it; an unstamped config.yaml reads as a home from before every core split, so the
    # left-core migrator installed plugins into the new profile and its config never migrated
    # (Smart Servicios, 2026-12-21). A new file gets its first stamp the way upstream gives one.
    from hermes_cli.config_version_stamp import stamp_new_config

    previous = {}
    if config_path.exists():
        previous = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if isinstance(previous, dict) and "_config_version" in previous:
        data = {"_config_version": previous["_config_version"], **data}
    else:
        stamp_new_config(profile_dir, data)
        data = {"_config_version": data.pop("_config_version"), **data}
    config_path.write_text(
        yaml.safe_dump(data, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    return config_path


def _write_env(
    profile_dir: Path,
    site_url: str,
    panel_password: str,
    openrouter_key: str,
    old_site_url: str | None = None,
    pexels_key: str | None = None,
    maint_tz: str | None = None,
    publish_mode: str = "live",
    wordpress: tuple[str, str] | None = None,
    report_email: str | None = None,
    customer: tuple[str, str] | None = None,
    posts_per_week: int | None = None,
) -> Path:
    env_path = profile_dir / ".env"
    # A WordPress profile signs in with the user and Application Password the client
    # created for the agents (tools/site_adapters/wordpress.py); it has no panel password.
    credentials = (
        f"SITE_PLATFORM=wordpress\nWP_USERNAME={wordpress[0]}\nWP_APP_PASSWORD={wordpress[1]}\n"
        if wordpress else f"BL_SITE_PANEL_PASSWORD={panel_password}\n"
    )
    contents = f"BL_SITE_URL={site_url}\n{credentials}OPENROUTER_API_KEY={openrouter_key}\n"
    if old_site_url:
        contents += f"OLD_SITE_URL={old_site_url}\n"
    # Client's own Pexels key (BYOK) — stock B-roll for the shorts agent bills
    # against their 200/hour and 20k/month, never BigLobster's. This file is the
    # only source: docker/cont-init.d/03-biglobster-config excludes
    # PEXELS_API_KEY from its per-profile sync for rented tenants, alongside
    # OPENROUTER_API_KEY, so a boot can never overwrite it with ours.
    if pexels_key:
        contents += f"PEXELS_API_KEY={pexels_key}\n"
    # The client's own timezone, so the maintenance tool's daily tests run and
    # report on their local day and not the server's.
    if maint_tz:
        contents += f"MAINT_TZ={maint_tz}\n"
    # The customer's address for every e-mail Hermes sends them (tools/maintenance_mail.py).
    if report_email:
        contents += f"MAINT_REPORT_EMAIL={report_email}\n"
    # Who the GEO Scout's and the article e-mails are about, and in which language
    # (tools/geo_scout_tool.py, tools/content_mail.py).
    if customer:
        name, lang = customer
        contents += f"CUSTOMER_NAME={_one_line(name)}\nCUSTOMER_LANG={_one_line(lang) or 'es'}\n"
    # The customer chose to review new posts before they go live
    # (tools/site_adapters/base.py). Written only for drafts: a profile without the
    # key publishes live, as every rental always has, so "live" adds no line.
    if publish_mode == "draft":
        contents += "SITE_PUBLISH_MODE=draft\n"
    # The new posts a week all this site's agents share, and the day its two-month soft
    # start counts from (tools/site_adapters/writing_pace.py).
    if posts_per_week:
        contents += f"{writing_pace.CAP_ENV}={posts_per_week}\n{writing_pace.START_ENV}={_today()}\n"
    env_path.write_text(contents, encoding="utf-8")
    os.chmod(env_path, 0o600)
    return env_path


def _today() -> str:
    return hermes_now().date().isoformat()


def _one_line(value: str) -> str:
    """A .env value on one line: a business name with a newline must not add a key."""
    return " ".join(str(value or "").split())[:120]


def _report_email(report_email: str | None, questionnaire: dict | None) -> str | None:
    """Where Website Maintenance mails its reports (MAINT_REPORT_EMAIL): the explicit address,
    else a bl-site questionnaire's ``notify_email``. A malformed explicit one is refused."""
    report_email = (report_email or "").strip() or None
    if report_email and not valid_address(report_email):
        raise ValueError(f"--report-email {report_email!r} is not one plain e-mail address")
    notify_email = str((questionnaire or {}).get("notify_email") or "").strip()
    return report_email or (notify_email if valid_address(notify_email) else None)


def _report_email_status(report_email: str | None, platform: str, agents=("maintenance",)) -> str:
    if report_email:
        return "set"
    if "geo-scout" in agents:
        return "NOT SET: the GEO Scout e-mails nobody until MAINT_REPORT_EMAIL is set (AGENT_RENTAL_SETUP.md)"
    if platform == DEFAULT_PLATFORM:
        return "NOT SET: the reports go through the site's own notify until MAINT_REPORT_EMAIL is set"
    return "NOT SET: the client gets no e-mails from us until MAINT_REPORT_EMAIL is set (AGENT_RENTAL_SETUP.md)"


@contextlib.contextmanager
def _profile_store(profile_dir: Path):
    """Create jobs in ``profile_dir``'s own cron store, under its home."""
    from cron.jobs import use_cron_store
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    token = set_hermes_home_override(str(profile_dir))
    try:
        with use_cron_store(profile_dir):
            yield
    finally:
        reset_hermes_home_override(token)


def _sync_rental_env_now(env_path: Path, environ) -> None:
    """Apply the boot's per-rental ``.env`` sync to a new rental right away.

    The same two calls ``boot_reconcile.sync_envs`` makes for every rented
    tenant on each boot: the shared ``INJECT`` keys (minus ``TENANT_EXCLUDE``,
    so the client's own OpenRouter/Pexels keys stay and BigLobster's research
    and Langfuse keys never arrive) plus the cron tuning, then the rental
    Langfuse pin. A test holds the result equal to what the next boot writes.
    """
    from hermes_cli.fork_ext import env_pins

    home = env_path.parent.parent.parent
    env_pins.sync_env_file(env_path, environ, exclude=env_pins.TENANT_EXCLUDE)
    public_key, secret_key = (env_pins._resolve(home, environ, v) for v in env_pins.rental_langfuse_source(env_path.parent.name))
    env_pins._pin_vars(env_path, env_pins.rental_langfuse_pin(public_key, secret_key))


# How often a recurring agent runs, chosen per client. Every agent CAN run daily
# (7), and that is what we sell; most businesses do better with 1-2 runs a week,
# so a new client starts at 2 unless they ask for more (CEO, 2026-11-01). A blog
# that publishes daily on loosely related topics is what got biglobster.top
# demoted site-wide on 2026-10-18.
DEFAULT_RUNS_PER_WEEK = 2

# Agents whose daily run is the product itself, not a publishing cadence: the
# maintenance availability/drift check would let a site sit broken for days at
# 2 runs a week. These ignore --runs-per-week.
DAILY_ONLY_AGENTS = {"maintenance"}

# Agents that run once a week whatever --runs-per-week says. The GEO Scout's product is one
# e-mail a week: its platform cooldown is 21 days, and a daily brief would bury the owner.
WEEKLY_ONLY_AGENTS = {"geo-scout"}

# Agents that e-mail the customer from BigLobster's account (tools/maintenance_mail.py), to the
# profile's report address MAINT_REPORT_EMAIL; they also need the customer's timezone (MAINT_TZ).
AGENTS_EMAILING_CUSTOMER = {"maintenance", "geo-scout"}

# Agents whose writing the customer hears about by e-mail (tools/content_mail.py, sent by
# bl_site_publish): every edit the Content Updater makes to a live article, and, for a customer
# who reviews posts before they go live, every new draft.
AGENTS_EDITING_LIVE_POSTS = {"content-updater"}
AGENTS_WRITING_POSTS = {"gap-hunter", "product-articles", "onboarding-content", "site-setup"}


def _mails_customer(agents, publish_mode: str) -> bool:
    """Whether this order needs the customer's report address (MAINT_REPORT_EMAIL)."""
    return bool(AGENTS_EMAILING_CUSTOMER & set(agents)) or _mails_about_posts(agents, publish_mode)


def _mails_about_posts(agents, publish_mode: str) -> bool:
    writers = AGENTS_WRITING_POSTS if publish_mode == "draft" else set()
    return bool((AGENTS_EDITING_LIVE_POSTS | writers) & set(agents))


def _names_customer(agents, publish_mode: str) -> bool:
    """Whether a mail of this order uses the customer's name and language (CUSTOMER_*)."""
    return "geo-scout" in agents or _mails_about_posts(agents, publish_mode)

# The client's own timezone for Website Maintenance's daily live tests, and the
# local hour by which their TEST e-mails must already be in the inbox.
DEFAULT_MAINT_TZ = "Europe/Madrid"
DEFAULT_MAINT_READY_HOUR = 6


def pick_maintenance_schedule(slug: str, ready_hour: int = DEFAULT_MAINT_READY_HOUR) -> str:
    """Pick the daily slot for a client's maintenance job.

    The job must finish its daily live tests before the client's staff arrive,
    so it runs in the hour before ``ready_hour`` local time. The minute is
    hashed from the slug across a 15-minute window (30..44) so clients do not
    all fire at once; the tool runs the tests first and the slow crawl after,
    which is why the window stays that short. Returns a 5-field cron expression
    (the scheduler has no "daily HH:MM" shorthand — see cron/jobs.py).
    """
    if not 1 <= ready_hour <= 23:
        raise ValueError(f"ready_hour must be 1-23, got {ready_hour}")
    import hashlib

    digest = hashlib.sha256(f"{slug}:maintenance".encode()).hexdigest()
    minute = 30 + int(digest[:8], 16) % 15
    return f"{minute} {ready_hour - 1} * * *"


def pick_stagger_schedule(slug: str, agent_key: str, runs_per_week: int = 7,
                          first_day: int | None = None) -> str:
    """Pick an off-peak cron expression for this client+agent's job.

    ``runs_per_week`` 7 is every day; 1-6 spreads that many days evenly across
    the week, starting on a day hashed from (slug, agent_key) so clients on the
    same cadence don't all run on Monday, or on ``first_day`` (cron's weekday,
    0 = Sunday) when the caller anchors the cadence on the day it set it up.

    TODO(product decision): this just hashes (slug, agent_key) into a minute
    inside a 02:00-06:00 window so customers don't all fire at once — it's
    deterministic and collision-*resistant* (not collision-free: two clients
    can still land on the same minute, which is fine for cron, just not
    perfectly spread). Revisit if you'd rather track "next free slot" against
    existing jobs for a truly collision-free spread, or want the window itself
    configurable per agent type. Returns a 5-field cron expression (the
    scheduler has no "daily HH:MM" shorthand — see cron/jobs.py:parse_schedule).
    """
    import hashlib

    digest = hashlib.sha256(f"{slug}:{agent_key}".encode()).hexdigest()
    minute_offset = int(digest[:8], 16) % (4 * 60)  # spread across 4h window
    hour = 2 + minute_offset // 60
    minute = minute_offset % 60
    if not 1 <= runs_per_week <= 7:
        raise ValueError(f"runs_per_week must be 1-7, got {runs_per_week}")
    if runs_per_week == 7:
        return f"{minute} {hour} * * *"
    if first_day is None:
        first_day = int(digest[8:16], 16) % 7
    elif not 0 <= first_day <= 6:
        raise ValueError(f"first_day must be 0-6 (0 = Sunday), got {first_day}")
    days = sorted({(first_day + i * 7 // runs_per_week) % 7 for i in range(runs_per_week)})
    return f"{minute} {hour} * * {','.join(map(str, days))}"


# Agents whose run is an article. A buyer who sets them up on the connect page gets the first
# one right away (a one-shot job FIRST_ARTICLE_DELAY after setup, the onboarding job's delay),
# and the recurring cadence counts from that day instead of a hashed one (CEO, 2026-12-13).
ARTICLE_AGENTS = {"gap-hunter", "product-articles"}
FIRST_ARTICLE_DELAY = ONBOARDING_CONTENT_DELAY


def _setup_weekday() -> int:
    """Today's weekday in the store's zone, as cron counts it (0 = Sunday)."""
    return (hermes_now().weekday() + 1) % 7


def _start_first_article(job: dict, runs_per_week: int, job_kwargs: dict) -> dict:
    """Write the first article now: a one-shot twin of ``job``, then move ``job``'s first slot
    at least a third of its interval past it, so a setup at 01:00 does not get a second article
    from the 03:00 slot. The slot it moves to is one of the cron's own, never off the lattice.
    """
    first = create_job(schedule=FIRST_ARTICLE_DELAY, name=f"{job['name']} (primer artículo)", **job_kwargs)
    first_at = datetime.fromisoformat(first["next_run_at"])
    gap = timedelta(days=7 / runs_per_week / 3)
    later = compute_next_run(job["schedule"], last_run_at=(first_at + gap).isoformat(),
                             timezone=job.get("timezone"))
    if later and later != job["next_run_at"]:
        update_job(job["id"], {"next_run_at": later})
    return first


def _job_schedule(slug: str, agent_key: str, schedule_kind: str, runs_per_week: int,
                  maint_ready_hour: int, maint_tz: str, first_now: bool) -> tuple[str, str | None]:
    """``(schedule, job timezone)`` for one agent's job."""
    if agent_key == "maintenance":
        # The daily live tests must land in the client's inbox before 06:00 local, so the
        # job's own zone pins its schedule to their wall clock instead of the server's.
        return pick_maintenance_schedule(slug, maint_ready_hour), maint_tz
    if schedule_kind == "once":
        return ONBOARDING_CONTENT_DELAY, None
    runs = 7 if agent_key in DAILY_ONLY_AGENTS else 1 if agent_key in WEEKLY_ONLY_AGENTS else runs_per_week
    return pick_stagger_schedule(slug, agent_key, runs, first_day=_setup_weekday() if first_now else None), None


def article_runs(agents, posts_per_week: int) -> dict[str, int]:
    """Split the site's weekly total between the agents that write new posts, at least one run each.

    The total is the site's (writing_pace.weekly_cap), so two writers on the full pace would
    spend half their runs finding the week already used."""
    writers = [agent for agent in agents if agent in ARTICLE_AGENTS]
    share, extra = divmod(posts_per_week, len(writers)) if writers else (0, 0)
    return {agent: max(1, share + (i < extra)) for i, agent in enumerate(writers)}


def _check_publish_mode(publish_mode: str) -> None:
    """Refuse an unknown ``--publish-mode`` before the profile or any job exists."""
    if publish_mode not in PUBLISH_MODES:
        raise ValueError(
            f"--publish-mode {publish_mode!r}: use one of {', '.join(PUBLISH_MODES)}."
        )


def _prompt(source: str) -> str:
    return source_path(source, Path(REPO_ROOT)).read_text(encoding="utf-8-sig")


def _create_jobs(profile_dir: Path, canon: str, client_name: str, agents: list[str], sources: dict, *,
                 deliver: str, runs_per_week: int, maint_ready_hour: int, maint_tz: str,
                 first_article_now: bool) -> list[dict]:
    """One cron job per agent in the rental's own store; the report of each, as ``provision`` returns."""
    created_jobs = []
    writer_runs = article_runs(agents, runs_per_week)
    # One-shot jobs first: a Site Launch's own opening article comes before the first of the
    # recurring writers, which the soft start may then hold back.
    agents = sorted(agents, key=lambda key: sources[key][2] != "once")
    with _profile_store(profile_dir):
        for agent_key in agents:
            runs = writer_runs.get(agent_key, runs_per_week)
            source, display_name, schedule_kind, toolsets = sources[agent_key]
            first_now = first_article_now and schedule_kind != "once" and agent_key in ARTICLE_AGENTS
            schedule, job_timezone = _job_schedule(
                canon, agent_key, schedule_kind, runs, maint_ready_hour, maint_tz, first_now)
            job_model = _job_model(agent_key)
            job_kwargs: dict[str, Any] = dict(
                prompt=_prompt(source),
                deliver=deliver,
                prompt_source=source,
                enabled_toolsets=list(toolsets) if toolsets else None,
                **({"timezone": job_timezone} if job_timezone else {}),
                **job_model,
            )
            job = create_job(schedule=schedule, name=f"{display_name} — {client_name}", **job_kwargs)
            created = {
                "job_id": job["id"],
                "name": job["name"],
                "schedule": schedule,
                "source": source,
            }
            if first_now:
                created["first_run_job_id"] = _start_first_article(job, runs, job_kwargs)["id"]
            if job_timezone:
                created["timezone"] = job_timezone
            # Only the pin itself is reported; the provider is create_job's.
            job_model.pop("provider", None)
            created.update(job_model)
            created_jobs.append(created)
    return created_jobs


def provision(
    slug: str,
    client_name: str,
    site_url: str,
    panel_password: str,
    openrouter_key: str,
    agents: list[str],
    deliver: str = "local",
    skip_key_check: bool = False,
    old_site_url: str | None = None,
    model: str | None = None,
    questionnaire: dict | None = None,
    pexels_key: str | None = None,
    runs_per_week: int = DEFAULT_RUNS_PER_WEEK,
    maint_tz: str = DEFAULT_MAINT_TZ,
    maint_ready_hour: int = DEFAULT_MAINT_READY_HOUR,
    publish_mode: str = "live",
    platform: str = DEFAULT_PLATFORM,
    wp_user: str | None = None,
    wp_app_password: str | None = None,
    first_article_now: bool = False,
    report_email: str | None = None,
    customer_lang: str = "es",
    allow_no_agents: bool = False,
    topics: list[str] | None = None,
) -> dict:
    """Create the rental. ``first_article_now`` (the connect page) writes the first article of each
    ``ARTICLE_AGENTS`` job right away and anchors its cadence on today; the webhook leaves it off.
    ``allow_no_agents`` (the connect page, for the Chat Assistant or the receptionist alone on a
    site with no profile yet) makes the profile with its ``.env`` and no job: the chat and the
    receptionist need a profile, not an agent. ``runs_per_week`` is, for the agents that write new
    posts, the site's total (``article_runs``). ``topics``: what the customer sells and wants to be
    found for, which their agents read as a closed list."""
    _check_publish_mode(publish_mode)
    _check_platform(platform, site_url, wp_user, wp_app_password)
    if (deliver or "local").strip() != "local":
        # The jobs live in the rental's own store, where delivery goes through a
        # profile route or nowhere: a rental has neither routing.env nor a route,
        # so any Telegram target would fail closed on every run, silently for the
        # buyer. The old shape fell back to General, which leaked one client's
        # output into BigLobster's chat. Refuse before anything is created.
        raise ValueError(
            f"--deliver {deliver!r}: a rental's jobs deliver 'local' only. Their "
            "profile has no Telegram route, so any other target fails on every run."
        )
    try:
        zoneinfo.ZoneInfo(maint_tz)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        # Refuse before the profile or any job exists: a bad zone would only
        # surface on the maintenance job's first run, after the client is live.
        raise ValueError(f"--maint-tz {maint_tz!r} is not a valid IANA timezone")
    if "maintenance" in agents:
        # Same reason: a bad hour must fail here, not inside the job loop.
        pick_maintenance_schedule(slug, maint_ready_hour)
    report_email = _report_email(report_email, questionnaire)
    canon = normalize_profile_name(slug)
    validate_profile_name(canon)
    if profile_exists(canon):
        raise FileExistsError(
            f"Profile '{canon}' already exists. Remove it first "
            f"(`hermes profile delete {canon}`) if you want to re-provision, "
            f"or pick a different slug."
        )

    sources = _agent_sources(platform)
    unknown = [a for a in agents if a not in sources]
    if unknown:
        raise ValueError(f"Unknown agent(s) {unknown} for a {platform} site — choose from {list(sources)}")
    if not agents and not allow_no_agents:
        raise ValueError("At least one agent must be ordered")
    needs_old_site = AGENTS_REQUIRING_OLD_SITE & set(agents)
    if needs_old_site and not old_site_url:
        raise ValueError(
            f"{sorted(needs_old_site)} need(s) --old-site-url (the client's "
            "existing site to read/migrate content from) — omit the agent(s) if "
            "the client has no existing site to draw from."
        )
    if set(MUTUALLY_EXCLUSIVE_AGENTS) <= set(agents):
        raise ValueError(
            f"{list(MUTUALLY_EXCLUSIVE_AGENTS)} both do the initial page fill and "
            "would race each other. Order site-setup (the Site Launch product) or "
            "onboarding-content, not both."
        )
    if "site-setup" in agents and not questionnaire:
        raise ValueError(
            "site-setup needs --questionnaire (the buyer's structured form "
            "answers) — it is what the template is applied from."
        )

    # A server whose private prompts never downloaded must stop here, not with half a profile
    # that makes the retry answer "already exists".
    for agent in agents:
        _prompt(sources[agent][0])

    # Validate the questionnaire against the fixed schema BEFORE anything is
    # created or any key is spent: a drifted BigLobster form must fail here,
    # not halfway through a paid order.
    if questionnaire is not None:
        questionnaire = validate_answers(questionnaire)

    model = model or default_model()
    # Validate the key AND that the chosen model is callable BEFORE creating
    # the profile/jobs — a broken model must never reach the point where a
    # one-shot job auto-removes itself on a silent 400.
    if not skip_key_check:
        _validate_openrouter_key(openrouter_key)
        _validate_model_call(openrouter_key, model)
        _validate_agent_pins(openrouter_key, agents)
        if pexels_key:
            _validate_pexels_key(pexels_key)
        _validate_site_login(platform, site_url, wp_user, wp_app_password)
        _check_catalogue(platform, site_url, wp_user, wp_app_password, agents)

    # Apply the fixed site template from the questionnaire BEFORE creating the
    # profile: it's the step most likely to fail on a fresh instance
    # (unreachable, already claimed under another password, bad logo), and
    # failing here leaves no half-built profile behind. It is idempotent, so a
    # retried provision after a later failure re-converges rather than 409ing.
    site_setup_report = None
    if "site-setup" in agents:
        # The site's own agent and translations call OpenRouter on this key too.
        site_model, site_model_note = (None, "") if skip_key_check else _site_agent_model(openrouter_key)
        site_setup_report = apply_site_template(
            site_url,
            panel_password,
            questionnaire,
            openrouter_key,
            ai_model=site_model,
        )
        if site_model_note:
            site_setup_report["site_model_note"] = site_model_note

    profile_dir = create_profile(  # profile-create: ok — this script writes SOUL, config and .env itself
        canon, no_skills=True, description=f"bl-site-package rental: {client_name}")
    (profile_dir / "SOUL.md").write_text(_soul(client_name, platform), encoding="utf-8")
    # Write config.yaml so the profile has a base/orchestrator model. Without
    # it the profile has none → orchestrator 400 "No models provided".
    config_path = _write_config(profile_dir, model)
    env_path = _write_env(
        profile_dir,
        site_url,
        panel_password,
        openrouter_key,
        old_site_url,
        pexels_key=pexels_key,
        maint_tz=maint_tz if AGENTS_EMAILING_CUSTOMER & set(agents) else None,
        publish_mode=publish_mode,
        wordpress=(wp_user, wp_app_password) if platform == "wordpress" else None,
        report_email=report_email if _mails_customer(agents, publish_mode) else None,
        customer=(client_name, customer_lang) if _names_customer(agents, publish_mode) else None,
        posts_per_week=_posts_cap(agents, runs_per_week),
    )
    topics = writing_pace.clean_topics(topics)
    if topics:
        writing_pace.write_topics(profile_dir, topics)

    # The jobs go in the rental's OWN cron store, with no fork ``profile`` field
    # (stage 3 step 1.5, ops/multiplex-stage3-plan.md): the old shape, a
    # ``profile=`` job in BigLobster's store, is what step 1 migrates away from,
    # and every rental created that way only grew the backlog. A job there runs
    # on the profile's .env alone, so that file gets the boot's per-rental sync
    # now: the onboarding job fires in minutes, well before the next boot.
    _sync_rental_env_now(env_path, os.environ)

    created_jobs = _create_jobs(profile_dir, canon, client_name, agents, sources, deliver=deliver,
                                runs_per_week=runs_per_week, maint_ready_hour=maint_ready_hour,
                                maint_tz=maint_tz, first_article_now=first_article_now)

    return {
        "profile": canon,
        "profile_dir": str(profile_dir),
        "config_path": str(config_path),
        "model": model,
        "pexels_key": "set" if pexels_key else "not set (Social Shorts uses Mixkit's free footage)",
        "env_path": str(env_path),
        "site_setup": site_setup_report,
        "platform": platform,
        "maintenance_report_email": (_report_email_status(report_email, platform, agents)
                                     if _mails_customer(agents, publish_mode) else None),
        "topics": topics,
        "jobs": created_jobs,
    }


class AddRefused(ValueError):
    """``add_agents`` will not add these agents; ``code`` says why, for the customer's page."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def add_refusal(present: set[str], new: list[str], platform: str) -> str | None:
    """Why ``new`` cannot join a profile already running ``present``, as a code, or None.

    ``present`` and ``new`` are agent keys (``AGENT_SOURCES``); ``platform`` is the site's.
    A code sends the order to us instead (the page says we write today, the CEO is told why):
    ``already_present`` means the customer paid twice for one agent; any other code is a
    combination we finish by hand.
    """
    ordered = set(new)
    if len(ordered) != len(new) or ordered & present:  # the same agent twice: one job, one refund
        return "already_present"
    if "site-setup" in ordered:  # Site Launch fills a blank instance; this site is already live
        return "site_setup_on_live_site"
    if set(MUTUALLY_EXCLUSIVE_AGENTS) <= present | ordered:  # both fill the pages: they would race
        return "exclusive_agents"
    if AGENTS_REQUIRING_OLD_SITE & ordered:  # needs the old site's URL, which this path never asks
        return "needs_old_site"
    return None


def split_addable(present: set[str], new: list[str], platform: str) -> tuple[list[str], dict[str, str]]:
    """``new`` split into the agents that can join a profile running ``present`` (in order) and
    the ones ``add_refusal`` refuses, each with its code. A repeat in ``new`` is ``already_present``."""
    addable: list[str] = []
    dropped: dict[str, str] = {}
    for agent in new:
        reason = add_refusal(present | set(addable), [agent], platform)
        if reason:
            dropped.setdefault(agent, reason)
        else:
            addable.append(agent)
    return addable, dropped


def _read_env(env_path: Path) -> dict[str, str]:
    values = {}
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and not key.lstrip().startswith("#"):
            values[key.strip()] = value.strip().strip("'\"")
    return values


def _present_agents(profile_dir: Path, sources: dict) -> set[str]:
    """The agents a profile already runs: its jobs' ``prompt_source``, paused jobs included."""
    by_source = {spec[0]: key for key, spec in sources.items()}
    with _profile_store(profile_dir):
        jobs = list_jobs(include_disabled=True)
    return {by_source[job["prompt_source"]] for job in jobs if job.get("prompt_source") in by_source}


def _posts_cap(agents, runs_per_week: int) -> int | None:
    """The site's weekly total for these agents (SITE_POSTS_PER_WEEK), or None when none of
    them writes new posts."""
    return sum(article_runs(agents, runs_per_week).values()) or None


def _added_posts_cap(env: dict[str, str], present: set[str], agents, runs_per_week: int) -> int | None:
    """The site's new weekly total once ``agents`` join, or None to leave the file as it is.

    A new writer adds its own pace to the total the running ones have. A rental from before the
    cap, with writers already running, stays without one: guessing a total here would silently
    throttle agents the customer pays for (AGENT_RENTAL_SETUP.md says how to set it by hand)."""
    added = _posts_cap(agents, runs_per_week)
    current = env.get(writing_pace.CAP_ENV, "")
    if not added or (not current and ARTICLE_AGENTS & present):
        return None
    return added + (int(current) if current.isdigit() else 0)


def _set_env_key(contents: str, key: str, value) -> str:
    """``contents`` of a ``.env`` with ``key`` set once to ``value``, every other line untouched."""
    kept = [line for line in contents.splitlines() if line.partition("=")[0].strip() != key]
    return "\n".join([*kept, f"{key}={value}"]) + "\n"


def add_agents(
    profile: str,
    agents: list[str],
    client_name: str,
    wp_user: str | None = None,
    skip_key_check: bool = False,
    pexels_key: str | None = None,
    runs_per_week: int = DEFAULT_RUNS_PER_WEEK,
    maint_tz: str = DEFAULT_MAINT_TZ,
    maint_ready_hour: int = DEFAULT_MAINT_READY_HOUR,
    first_article_now: bool = False,
    report_email: str | None = None,
    customer_lang: str = "es",
    drop_refused: bool = False,
    topics: list[str] | None = None,
) -> dict:
    """Add agents to a rental that already runs on the site: new cron jobs only.

    ``drop_refused`` (the connect page): an agent ``add_refusal`` refuses is left out instead of
    refusing the order, and the rest are added; ``result["dropped"]`` maps each one left out to
    its code, for the page to say so and the CEO to refund it. ``not_owner`` and ``no_profile``
    still refuse the whole order: they are about who asks, not what.

    The profile keeps its ``.env``: its site credentials, OpenRouter key and publish mode are the
    ones its running agents use. A key the new agents need and the file lacks is appended
    (``PEXELS_API_KEY``, ``MAINT_TZ``, ``MAINT_REPORT_EMAIL``, ``CUSTOMER_*``);
    one it has is never replaced, except the site's weekly total of new posts, which grows by the
    new writers' pace (``_added_posts_cap``). ``topics``, when given, replace the list. Running jobs are not touched, so their cached prompts stay
    valid. On WordPress, ``wp_user`` (the user who just authorized BigLobster) must be the
    profile's own ``WP_USERNAME``: another account on that WordPress cannot put agents on the
    owner's OpenRouter key. The caller holds the order's claim, so one order adds once.
    """
    canon = normalize_profile_name(profile)
    profile_dir = get_profile_dir(canon)
    env_path = profile_dir / ".env"
    env = _read_env(env_path) if env_path.is_file() else {}
    site_url = env.get("BL_SITE_URL", "")
    if not site_url:
        raise AddRefused("no_profile", f"Profile '{canon}' has no BL_SITE_URL: it is not a rental")
    platform = "wordpress" if env.get("SITE_PLATFORM") == "wordpress" else DEFAULT_PLATFORM
    if platform == "wordpress" and wp_user != env.get("WP_USERNAME"):
        raise AddRefused("not_owner", f"WordPress user {wp_user!r} is not the one profile '{canon}' signs in as")
    sources = _agent_sources(platform)
    unknown = [a for a in agents if a not in sources]
    if unknown or not agents:
        raise ValueError(f"Unknown agent(s) {unknown} for a {platform} site, or none ordered")
    present = _present_agents(profile_dir, sources)
    dropped: dict[str, str] = {}
    if drop_refused:
        agents, dropped = split_addable(present, list(agents), platform)
    reason = add_refusal(present, list(agents), platform) if agents else None
    if reason:
        raise AddRefused(reason, f"{agents} cannot join profile '{canon}': {reason}")
    if not agents:  # every one ordered was left out: nothing to create
        return {"profile": canon, "added_to_existing": True, "platform": platform, "site_url": site_url,
                "env_keys_added": [], "jobs": [], "dropped": dropped}
    for agent in agents:
        _prompt(sources[agent][0])
    pexels_key = None if env.get("PEXELS_API_KEY") else pexels_key
    if "maintenance" in agents:
        pick_maintenance_schedule(canon, maint_ready_hour)
    if not skip_key_check:
        _validate_agent_pins(env.get("OPENROUTER_API_KEY", ""), agents)
        if pexels_key:
            _validate_pexels_key(pexels_key)
        _check_catalogue(platform, site_url, env.get("WP_USERNAME"), env.get("WP_APP_PASSWORD"), agents)

    publish_mode = "draft" if env.get("SITE_PUBLISH_MODE") == "draft" else "live"
    named = _names_customer(agents, publish_mode)
    wanted = {
        "PEXELS_API_KEY": pexels_key,
        "MAINT_TZ": maint_tz if AGENTS_EMAILING_CUSTOMER & set(agents) else None,
        "MAINT_REPORT_EMAIL": _report_email(report_email, None) if _mails_customer(agents, publish_mode) else None,
        "CUSTOMER_NAME": _one_line(client_name) if named else None,
        "CUSTOMER_LANG": (_one_line(customer_lang) or "es") if named else None,
    }
    added = "".join(f"{key}={value}\n" for key, value in wanted.items() if value and not env.get(key))
    if added:
        current = env_path.read_text(encoding="utf-8-sig")
        env_path.write_text(current + ("" if current.endswith("\n") else "\n") + added, encoding="utf-8")
    posts_cap = _added_posts_cap(env, present, agents, runs_per_week)
    if posts_cap:
        current = _set_env_key(env_path.read_text(encoding="utf-8-sig"), writing_pace.CAP_ENV, posts_cap)
        if not env.get(writing_pace.START_ENV):
            current = _set_env_key(current, writing_pace.START_ENV, _today())
        env_path.write_text(current, encoding="utf-8")
    os.chmod(env_path, 0o600)
    topics = writing_pace.clean_topics(topics)
    if topics:
        writing_pace.write_topics(profile_dir, topics)

    jobs = _create_jobs(profile_dir, canon, client_name, list(agents), sources, deliver="local",
                        runs_per_week=runs_per_week, maint_ready_hour=maint_ready_hour,
                        maint_tz=env.get("MAINT_TZ") or maint_tz, first_article_now=first_article_now)
    return {"profile": canon, "added_to_existing": True, "platform": platform, "site_url": site_url,
            "env_keys_added": [key for key, value in wanted.items() if value and not env.get(key)],
            "jobs": jobs, "dropped": dropped}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--client-name", required=True)
    parser.add_argument("--site-url", required=True)
    parser.add_argument("--panel-password", default="",
                        help="The bl-site panel password. Required unless --platform wordpress")
    parser.add_argument("--openrouter-key", required=True)
    parser.add_argument("--agents", required=True, help="Comma-separated: gap-hunter,seo,onboarding-content,product-articles,infographic,maintenance,site-setup,shorts")
    parser.add_argument("--deliver", default="local",
                        help="Cron job delivery target. Only 'local': a rental has no Telegram route")
    parser.add_argument(
        "--model",
        default=None,
        help="Base/orchestrator model for the profile, billed to the client's own OpenRouter key "
        f"(default: HERMES_DEFAULT_MODEL, else {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--pexels-key",
        default=None,
        help="Optional: the client's own Pexels API key for the shorts agent's stock "
        "B-roll, searched before Mixkit's free footage (which needs no key). Deliberately does NOT "
        "default to PEXELS_API_KEY in the environment — that would silently bill "
        "the client's searches to BigLobster's quota.",
    )
    parser.add_argument(
        "--questionnaire",
        default=None,
        help="Path to the buyer's structured form answers (JSON). Required when "
        "--agents includes site-setup — it is what the fixed site template is "
        "applied from. Schema: scripts/bl_site_setup.py.",
    )
    parser.add_argument(
        "--runs-per-week",
        type=int,
        choices=range(1, 8),
        default=DEFAULT_RUNS_PER_WEEK,
        help=f"How often each recurring agent runs, 1-7 (7 = daily); for the agents that write new "
        f"posts, the site's total, shared between them and never above "
        f"{writing_pace.SOFT_START_MAX} in the first {writing_pace.SOFT_START_DAYS} days. Default "
        f"{DEFAULT_RUNS_PER_WEEK}: every agent can run daily, but most businesses do "
        "better with 1-2 runs a week. Maintenance always runs daily.",
    )
    parser.add_argument(
        "--maint-tz",
        default=DEFAULT_MAINT_TZ,
        help="IANA timezone of the client for Website Maintenance's daily tests",
    )
    parser.add_argument(
        "--maint-ready-hour",
        type=int,
        default=DEFAULT_MAINT_READY_HOUR,
        help="Local hour by which the daily TEST e-mails must be in the client's inbox",
    )
    parser.add_argument("--skip-key-check", action="store_true", help="Skip the live OpenRouter key + model validation calls")
    parser.add_argument(
        "--old-site-url",
        default=None,
        help="Client's existing site to migrate/read content from — required if --agents includes onboarding-content",
    )
    parser.add_argument(
        "--publish-mode",
        choices=PUBLISH_MODES,
        default="live",
        help="live (default): new posts go live at once. draft: they wait for the client "
             "to publish them from their panel.",
    )
    parser.add_argument(
        "--platform",
        choices=PLATFORMS,
        default=DEFAULT_PLATFORM,
        help="bl-site (default) or wordpress. A WordPress site rents the agents in "
             "WORDPRESS_AGENT_SOURCES only, and needs --wp-user and --wp-app-password "
             "instead of --panel-password.",
    )
    parser.add_argument("--wp-user", default=None, help="WordPress user the agents sign in as")
    parser.add_argument("--wp-app-password", default=None,
                        help="The Application Password the client created for that user")
    parser.add_argument("--report-email", default=None,
                        help="The customer's report address (MAINT_REPORT_EMAIL): Website Maintenance's "
                             "daily report and monthly summary and the GEO Scout's weekly brief go there, "
                             "sent from BigLobster's account. Defaults to the questionnaire's notify_email; "
                             "without either, a WordPress client gets no report, a bl-site client gets "
                             "maintenance through the site's own notify, and the GEO Scout mails nobody")
    parser.add_argument("--customer-lang", default="es",
                        help="The language of the GEO Scout's e-mail (CUSTOMER_LANG): es (default) or en")
    parser.add_argument("--topics", default="",
                        help="What the customer sells and wants to be found for, 3-5 separated by "
                             "commas: the closed list its writing agents work from (site_topics.json)")
    args = parser.parse_args()
    if args.platform != "wordpress" and not args.panel_password:
        parser.error("--panel-password is required for a bl-site site")

    agents = [a.strip() for a in args.agents.split(",") if a.strip()]

    questionnaire = None
    if args.questionnaire:
        try:
            with open(args.questionnaire, encoding="utf-8-sig") as fh:
                questionnaire = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Provisioning failed: could not read --questionnaire: {exc}", file=sys.stderr)
            return 1

    try:
        result = provision(
            slug=args.slug,
            client_name=args.client_name,
            site_url=args.site_url,
            panel_password=args.panel_password,
            openrouter_key=args.openrouter_key,
            agents=agents,
            deliver=args.deliver,
            skip_key_check=args.skip_key_check,
            old_site_url=args.old_site_url,
            model=args.model,
            questionnaire=questionnaire,
            pexels_key=args.pexels_key,
            runs_per_week=args.runs_per_week,
            maint_tz=args.maint_tz,
            maint_ready_hour=args.maint_ready_hour,
            publish_mode=args.publish_mode,
            platform=args.platform,
            wp_user=args.wp_user,
            wp_app_password=args.wp_app_password,
            report_email=args.report_email,
            customer_lang=args.customer_lang,
            topics=args.topics.split(","),
        )
    except (ValueError, FileExistsError) as exc:
        print(f"Provisioning failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    print(
        f"\nProfile '{result['profile']}' ready on model '{result['model']}' "
        f"with {len(result['jobs'])} job(s)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
