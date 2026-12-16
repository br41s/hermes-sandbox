"""The .env lines boot writes into main and every profile `.env` file.

Shared by boot_reconcile (every boot), process_env_scope (the read-only scope
check) and scripts/provision_bl_client.py (a new rental, right away).

Separate on purpose: process_env_scope is reached from agent/secret_scope.py and
therefore from every test, so anything process_env_scope imports lands in every
test's import graph. Keeping boot_reconcile's boot logic out of that graph keeps
a change to it on a narrow CI test selection. Do not import boot_reconcile here.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Mapping


# 1. Sync Zeabur process env → .env (override wins via load_dotenv(override=True)).
#    The same keys are ALSO propagated into every profile's .env so a key
#    rotation (which only updates the process env / main .env) doesn't leave
#    per-profile gateways running on a stale, revoked key. This is the failure
#    mode that broke the grow-shop profile after the 2026-06-05 secret rotation:
#    the main .env got the new OPENROUTER_API_KEY but profiles/grow-shop/.env
#    kept the old (revoked) one → 401 "User not found" on every grow-shop turn.
#
#    POLICY: the main .env is the single source of truth for these keys and we
#    OVERWRITE the per-profile value. If you later want per-tenant billing with
#    a DISTINCT OPENROUTER_API_KEY per profile, drop that key from `INJECT`
#    (or special-case it) before deploying.
#    GH_TOKEN is synced alongside GITHUB_TOKEN (mirrored to the same value by
#    the hook's token-resolution block) so any consumer that reads only GH_TOKEN
#    — and the gateway/delegate process env via load_dotenv — gets it too.
INJECT = [
    "OPENROUTER_API_KEY", "HERMES_CALLBACK_SECRET", "HERMES_CALLBACK_URL",
    "HERMES_MAX_ITERATIONS", "EXA_API_KEY", "HUGGINGFACE_API_KEY",
    "GITHUB_TOKEN", "GH_TOKEN", "AUXILIARY_VISION_MODEL",
    # Read-only Google Search Console service-account key (base64), consumed by
    # the gsc MCP server (config.yaml mcp_servers.gsc). See optional-mcps/gsc/.
    "GSC_SERVICE_ACCOUNT_B64",
    # Stock B-roll for the `shorts` agent (plugins/shorts/stock.py). This is
    # BigLobster's OWN key, for BigLobster's own profiles running shorts against
    # biglobster.top. Rented tenants bring their own and are excluded from it
    # (TENANT_EXCLUDE), exactly like OPENROUTER_API_KEY — being in this list is
    # only half the contract, and the half that keeps our rotation working.
    "PEXELS_API_KEY",
    # Langfuse, BigLobster's own project (stage 3 step 0c). A satellite store's
    # scope is its .env only, so without these a moved job traces nowhere, with
    # no error. The two keys are ALSO in TENANT_EXCLUDE: rentals trace into a
    # separate project, pinned in sync_envs from HERMES_RENTAL_LANGFUSE_*.
    # The base URL and labels are not secrets and reach every profile; the plugin
    # reads the HERMES_-prefixed name first, then the bare one, so both sync.
    "HERMES_LANGFUSE_PUBLIC_KEY", "HERMES_LANGFUSE_SECRET_KEY",
    "HERMES_LANGFUSE_BASE_URL", "LANGFUSE_BASE_URL",
    "HERMES_LANGFUSE_ENV", "HERMES_LANGFUSE_RELEASE", "HERMES_LANGFUSE_SAMPLE_RATE",
]

# Run-time cron tuning (HERMES_CRON_TIMEOUT, HERMES_CRON_MAX_RUNTIME, ...) is read
# from the run's scope (cron/env_settings.py), so a value set only in the Zeabur
# env is lost to a satellite store. Every HERMES_CRON_* in the service env syncs
# like an INJECT key. Tuning only, never a secret.
CRON_TUNING_PREFIX = "HERMES_CRON_"


# BYOK: a rented bl-site-package client brings their OWN OpenRouter key and their
# model usage bills to them. Injecting ours silently defeated that — every boot
# overwrote the client key written by provision_bl_client.py, so tenant agent runs
# billed to BigLobster (found on bl-shoroban 2026-07-31).
#
# PEXELS_API_KEY is the same contract for the `shorts` agent. Being free does not
# make it shareable: Pexels issues one key per account at 200 req/hour and
# 20k/month, so one key across the fleet caps every client at once and lets a heavy
# tenant throttle the rest into background-only videos. Each tenant brings their
# own, and provision_bl_client.py refuses to sell the SKU without it.
#
# Trade-off, accepted deliberately: rental profiles no longer get the rotation
# repair that §1's injection exists to provide (the 2026-06-05 grow-shop incident).
# That repair is the wrong thing for a key we do not own and must not rotate. A
# tenant whose own key dies now fails visibly on their own jobs instead of silently
# spending our credit.
#
# EXA_API_KEY / HUGGINGFACE_API_KEY are a DIFFERENT shape of leak: those two are
# ours alone and a tenant should never have EITHER — no rented prompt uses
# HuggingFace at all, and web research for tenants runs on the free ddgs backend
# (§2 forces web.search_backend: ddgs), never billed to BigLobster's Exa account.
# gap-hunter and product-articles (both daily SKUs) call web_search, so this was a
# live, recurring leak, not a theoretical one (issue #174).
#
# GITHUB_TOKEN / GH_TOKEN are BigLobster's CEO PAT. Rentals never use GitHub (they
# write to client sites over HTTP), and a rental's agent reads untrusted web pages:
# its Landlock-confined terminal can still read its own profile home, .env included,
# so a prompt-injected agent could exfiltrate the PAT (seen on bl-shoroban,
# bl-prueba-wp and bl-cliente, 2026-12-15). Withheld, full stop, like EXA above.
#
# HERMES_CALLBACK_SECRET is the x-hermes-secret gate on the public /api/delegate
# (fork_ext/web.py): its holder runs any prompt in any profile it names, default
# included, and gets the answer posted to a webhook of its choosing. Only the web
# server reads it, from its own process env; no profile-scoped code does.
# GSC_SERVICE_ACCOUNT_B64 is BigLobster's Search Console key, read only by the gsc
# MCP server boot registers on the biglobster profile. Rentals have no GSC.
TENANT_EXCLUDE = ("OPENROUTER_API_KEY", "PEXELS_API_KEY", "EXA_API_KEY", "HUGGINGFACE_API_KEY",
                  "HERMES_LANGFUSE_PUBLIC_KEY", "HERMES_LANGFUSE_SECRET_KEY",
                  "GITHUB_TOKEN", "GH_TOKEN",
                  "HERMES_CALLBACK_SECRET", "GSC_SERVICE_ACCOUNT_B64")

# Rentals trace into their OWN Langfuse project (decided 2026-09-29,
# ops/multiplex-stage3-plan.md "Rental Langfuse"): a key in a client profile's reach
# can be read by that client's agent, and a Langfuse key pair reads every trace in
# its project. Pinned on every boot so a rotation in Zeabur reaches every rental.
RENTAL_LANGFUSE_SOURCE = ("HERMES_RENTAL_LANGFUSE_PUBLIC_KEY", "HERMES_RENTAL_LANGFUSE_SECRET_KEY")
# Every name the plugin resolves a key from (plugins/observability/langfuse
# _build_client: HERMES_LANGFUSE_* first, then LANGFUSE_*).
LANGFUSE_KEY_NAMES = ("HERMES_LANGFUSE_PUBLIC_KEY", "HERMES_LANGFUSE_SECRET_KEY",
                      "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")


def sync_env_file(env_path: Path, environ: Mapping[str, str], exclude=()) -> None:
    """Write every set ``INJECT`` var from ``environ`` into ``env_path``, one line each."""
    content = env_path.read_text(encoding="utf-8-sig") if env_path.exists() else ""
    cron_tuning = sorted(k for k in environ if k.startswith(CRON_TUNING_PREFIX))
    for var in [*INJECT, *cron_tuning]:
        if var in exclude:
            continue
        val = environ.get(var, "")
        if not val:
            continue
        line_re = rf"^{re.escape(var)}=.*$"
        matches = re.findall(line_re, content, flags=re.MULTILINE)
        if len(matches) == 1:
            # Single line — replace in place, preserving file position.
            content = re.sub(line_re, lambda _m: f"{var}={val}", content, flags=re.MULTILINE)
        elif len(matches) > 1:
            # DUPLICATE / divergent lines (the GITHUB_TOKEN case: a stale
            # ghp_ PAT plus the valid github_pat_ one). load_dotenv keeps the
            # last occurrence, so leaving duplicates risks loading a revoked
            # token. Strip every occurrence and append exactly one canonical
            # line. Idempotent: on the next boot the single line is stripped
            # and re-appended unchanged.
            content = re.sub(rf"^{re.escape(var)}=.*(?:\n|$)", "", content, flags=re.MULTILINE)
            if content and not content.endswith("\n"):
                content += "\n"
            content += f"{var}={val}\n"
        else:
            sep = "" if (not content or content.endswith("\n")) else "\n"
            content += f"{sep}{var}={val}\n"
    env_path.write_text(content, encoding="utf-8")


def _strip_vars(content: str, names) -> str:
    for name in names:
        content = re.sub(rf"^{name}=.*(?:\n|$)", "", content, flags=re.MULTILINE)
    return content


def _pin_vars(env_path: Path, values: Mapping[str, str]) -> None:
    """Replace every line of each var in ``values`` with exactly one line, appended."""
    content = env_path.read_text(encoding="utf-8-sig") if env_path.exists() else ""
    content = _strip_vars(content, values)
    if content and not content.endswith("\n"):
        content += "\n"
    content += "".join(f"{k}={v}\n" for k, v in values.items())
    env_path.write_text(content, encoding="utf-8")


def _resolve(home: Path, environ: Mapping[str, str], var: str) -> str:
    """``var`` from the process env first, then the durable main .env."""
    value = environ.get(var, "")
    if not value and (home / ".env").exists():
        m = re.search(rf"^{var}=(.*)$", (home / ".env").read_text(encoding="utf-8-sig"),
                      flags=re.MULTILINE)
        value = m.group(1).strip() if m else ""
    return value


# The sandbox's sticky tenant list (tenant_sandbox.TENANT_REGISTRY; not imported, to keep
# this module light — a test holds the two names equal).
TENANT_REGISTRY = "tenant_profiles"


def is_rented_tenant(env_path: Path) -> bool:
    """True for a bl-site-package rental — a profile that pays its own way.

    BL_SITE_URL is the marker rather than a slug prefix like "bl-": the slug is
    chosen by whoever runs provision_bl_client.py and a client named without
    that prefix would silently fall back to being billed to us. BL_SITE_URL is
    written by the provisioner for every rental and by nothing else.

    A tenant can rewrite its own .env, so a profile listed in the sandbox's registry
    (``<root>/tenant_profiles``, outside every profile home) is a tenant whatever its
    .env says: otherwise dropping the line would get it every key TENANT_EXCLUDE
    withholds at the next boot.
    """
    if env_path.parent.parent.name == "profiles":
        registry = env_path.parent.parent.parent / TENANT_REGISTRY
        if registry.exists() and env_path.parent.name in {
                line.strip() for line in registry.read_text(encoding="utf-8-sig").splitlines()}:
            return True
    if not env_path.exists():
        return False
    return bool(re.search(r"^BL_SITE_URL=", env_path.read_text(encoding="utf-8-sig"),
                          flags=re.MULTILINE))


def rental_langfuse_pin(public_key: str, secret_key: str) -> dict:
    """The four Langfuse key lines every rental .env gets, on every boot.

    The rental pair under the names the plugin reads first, and the bare
    LANGFUSE_* names pinned EMPTY. Unset (either half missing) pins all four empty.
    Empty, never absent: a fork profile job's scope is ``{**os.environ, **.env}``,
    so a missing line resolves BigLobster's key from the service env, while
    ``KEY=`` overrides it with "" and the plugin then builds no client.
    """
    if public_key and secret_key:
        return {"HERMES_LANGFUSE_PUBLIC_KEY": public_key, "HERMES_LANGFUSE_SECRET_KEY": secret_key,
                "LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": ""}
    return {name: "" for name in LANGFUSE_KEY_NAMES}


# Service-env keys BigLobster provides to every rental, pinned into its .env by
# name on every boot (and at provisioning), so a rotation in Zeabur reaches every
# rental. A rental reads them today only because a fork profile job's scope merges
# os.environ; a job in the rental's OWN store reads its .env alone (stage 3,
# cohort 3), so without this they vanish on the move:
#   BL_SITE_AUTOMATION_KEY  bl_site_* send it to log in past the site's Turnstile;
#                           without it a Turnstile-protected site refuses every write.
#   TYPESAFE_API_KEY        bl_site_health's boilerplate-description check, billed
#                           to BigLobster. Drop it from this tuple to make rentals
#                           skip that check instead.
# Not INJECT: only rentals use the bl_site tools. Unset in the service env means the
# line is stripped, never left stale.
RENTAL_PASSTHROUGH = ("BL_SITE_AUTOMATION_KEY", "TYPESAFE_API_KEY")


def pin_rental_passthrough(env_path: Path, home: Path, environ: Mapping[str, str]) -> None:
    """Write ``RENTAL_PASSTHROUGH``'s set keys into a rental .env; strip the unset ones."""
    values = {var: _resolve(home, environ, var) for var in RENTAL_PASSTHROUGH}
    _pin_vars(env_path, {var: val for var, val in values.items() if val})
    unset = [var for var, val in values.items() if not val]
    if unset and env_path.exists():
        current = env_path.read_text(encoding="utf-8-sig")
        env_path.write_text(_strip_vars(current, unset), encoding="utf-8")
