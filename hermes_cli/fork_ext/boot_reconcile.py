"""Per-boot env sync and config reconcile (fork-owned).

Run by ``docker/cont-init.d/03-biglobster-config`` as the hermes user, every boot::

    python -m hermes_cli.fork_ext.boot_reconcile

It used to be a 630-line heredoc inside that shell hook, which no test could call: the
contract tests grepped its text and replayed copies of its snippets, so they tested a
copy. Moved here verbatim in behaviour, so the tests call the real code.

Section numbers match the hook's (§1 env sync, §2 config keys). Idempotent: a boot with
nothing to change rewrites no config.yaml. Never fatal: the hook catches a non-zero exit.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Mapping, Optional

from hermes_cli.fork_ext.config_pins import (AUDITOR_IGNORED_PROVIDERS, AUDITOR_OPENROUTER_REQUEST_TIMEOUT, AUDITOR_ORCHESTRATOR_DEFAULT, FALLBACK_MODEL_DEFAULT, GSC_SERVER, OPENROUTER_REQUEST_TIMEOUT, OVERRIDES, PIN_IF_MISSING, PROFILE_OVERRIDES, _section, ensure_cron_phone_toolset, reconcile_profile_cfg)  # re-exported for existing callers
from hermes_cli.fork_ext.env_pins import (CRON_TUNING_PREFIX, INJECT, LANGFUSE_KEY_NAMES, TENANT_EXCLUDE, _pin_vars, _resolve, _strip_vars, is_rented_tenant, rental_langfuse_pin, rental_langfuse_source, sync_env_file)  # re-exported for existing callers

# Source of truth for which Telegram thread each profile owns: the per-profile
# routing.env bundled in the image. The same file already drives outbound
# delivery (TELEGRAM_HOME_CHANNEL_THREAD_ID, injected into each profile's .env);
# we reuse it to derive the INBOUND topic->profile bindings too.
PROFILES_SRC = Path("/opt/hermes/docker/profiles")

# Never let the auditor profile's .env receive the shared token via the generic
# path — §1b is its ONLY source for these two keys.
AUDITOR_EXCLUDE = ("GITHUB_TOKEN", "GH_TOKEN")

SHARED_RESEARCH_KEYS = ("EXA_API_KEY", "HUGGINGFACE_API_KEY")
# Keys of ours a rented tenant must never hold, stripped from an existing tenant .env
# every boot (TENANT_EXCLUDE only stops the next write). Not all of TENANT_EXCLUDE:
# OPENROUTER_API_KEY/PEXELS_API_KEY there are the client's own, and the Langfuse keys
# are re-pinned to the rental pair below.
TENANT_STRIP = (*SHARED_RESEARCH_KEYS, "GITHUB_TOKEN", "GH_TOKEN",
                "HERMES_CALLBACK_SECRET", "GSC_SERVICE_ACCOUNT_B64",
                "BL_SITE_AUTOMATION_KEY", "TYPESAFE_API_KEY")


# Every Telegram topic bound to a profile in telegram.extra.group_topics gets a matching
# gateway.profile_routes entry (multiplex stage 2b), so the one gateway runs that topic's
# turns in-process under the profile. A bound topic no route matches is dropped
# (TelegramAdapter._drop_unrouted_bound_topic, stage 3 step 3). Routes a human added are
# never touched: only names with ROUTE_NAME_PREFIX are ours. Multiplex itself is upstream's
# default since stage 3 step 4: no pin and no fork opt-out. An explicit false is retired and
# boot rewrites it (normalize_retired_multiplex_false), since upstream does so only when no
# blocker holds.
ROUTE_NAME_PREFIX = "fork-topic:"

# Docker bridge networks (Coolify's Traefik proxy reaches hermes:9119 from these ranges, never
# 127.0.0.1). Without them uvicorn ignores X-Forwarded-Proto/X-Forwarded-For, dropping Secure and
# __Host- on session cookies and collapsing client_ip() to the proxy's internal address.
DASHBOARD_TRUSTED_PROXIES = ["172.16.0.0/12", "10.0.0.0/8"]

# The Webapp (the browser-hosted Desktop, upstream gateway/webapp_listener.py) is served by the
# gateway on its own listener, apart from the dashboard on 9119, which keeps serving
# hermes.biglobster.top (the fork's routes and the customers' connect page live there).
# HERMES_WEBAPP_PUBLIC_URL in the service env is the switch: set, main's config gets the block
# below and Traefik routes that URL to hermes:9120; unset, an existing block is turned off.
# The wildcard bind is reachable only on the Docker network (the port is not published) and it
# engages the sign-in gate; public_url fixes the Nous callback, whose portal client
# `hermes webapp register --public-url <url>` registers once in the pod (Web Access's own client,
# never HERMES_DASHBOARD_OAUTH_CLIENT_ID, so the panel's sign-in is untouched).
WEBAPP_PUBLIC_URL_ENV = "HERMES_WEBAPP_PUBLIC_URL"
WEBAPP_HOST = "0.0.0.0"
WEBAPP_PORT = 9120


def reconcile_webapp(cfg: dict, environ: Mapping[str, str]) -> bool:
    """Pin main's ``webapp:`` block to ``HERMES_WEBAPP_PUBLIC_URL``; True when anything changed."""
    url = (environ.get(WEBAPP_PUBLIC_URL_ENV) or "").strip().rstrip("/")
    if not url:
        block = cfg.get("webapp")
        if isinstance(block, dict) and block.get("enabled") is not False:
            block["enabled"] = False
            return True
        return False
    want = {"enabled": True, "host": WEBAPP_HOST, "port": WEBAPP_PORT, "public_url": url}
    block = _section(cfg, "webapp")
    changed = False
    for key, val in want.items():
        if block.get(key) != val:
            block[key] = val
            changed = True
    return changed


# ── §1: env files ──────────────────────────────────────────────────────────────




# Prospector's Gmail account, pinned into the `team` profile .env only; growth/inbox.py
# reads them from that file. Unset in the service env means the lines are stripped.
TEAM_GMAIL_KEYS = ("PROSPECTOR_GMAIL_USER", "PROSPECTOR_GMAIL_APP_PASSWORD")

# The voice learning loop's OpenRouter key, pinned into the main .env only (§1a).
VOZ_KEY = "VOZ_OPENROUTER_API_KEY"


def pin_team_gmail(env_path: Path, home: Path, environ: Mapping[str, str]) -> None:
    """Write ``TEAM_GMAIL_KEYS``' set keys into the team .env; strip the unset ones."""
    values = {var: _resolve(home, environ, var) for var in TEAM_GMAIL_KEYS}
    _pin_vars(env_path, {var: val for var, val in values.items() if val})
    unset = [var for var, val in values.items() if not val]
    if unset and env_path.exists():
        current = env_path.read_text(encoding="utf-8-sig")
        env_path.write_text(_strip_vars(current, unset), encoding="utf-8")


def real_profiles(home: Path):
    """Profile dirs, sorted. SOUL.md is the "real profile" marker (same as the s6 reconciler)."""
    root = home / "profiles"
    if not root.is_dir():
        return []
    return [p for p in sorted(p for p in root.iterdir() if p.is_dir()) if (p / "SOUL.md").exists()]


def _rental_langfuse_pairs(home: Path, environ: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """Each rental's own Langfuse pair, by profile name; only complete, unshared pairs.

    A pair reads every trace in its project, so one pasted for two rentals is dropped for both.
    """
    pairs = {}
    for prof in real_profiles(home):
        if is_rented_tenant(prof / ".env"):
            public, secret = (_resolve(home, environ, v) for v in rental_langfuse_source(prof.name))
            if public and secret:
                pairs[prof.name] = (public, secret)
    publics = [public for public, _ in pairs.values()]
    shared = sorted(name for name, (public, _) in pairs.items() if publics.count(public) > 1)
    if shared:
        print(f"[03-biglobster] WARNING: {', '.join(shared)} were given the same Langfuse keys: "
              "each needs its own project, so tracing is off for them")
    return {name: pair for name, pair in pairs.items() if name not in shared}


def sync_envs(home: Path, environ: Mapping[str, str]) -> None:
    """§1: shared keys into main + every profile .env, then the auditor's own identity."""
    # Main profile .env
    sync_env_file(home / ".env", environ)
    print(f"[03-biglobster] Synced env vars into {home / '.env'}")

    # 1a. The voice learning loop's OpenRouter key (BigLobster's chat-and-calls key), main
    #     .env only: the job runs in the default store, as a child that never inherits the
    #     key (Tier-1 strip), so voz/learning/analizar_semana.py reads it from this file.
    #     Re-pinned every boot so a rotation in Coolify reaches the file; unset leaves any
    #     existing line alone (the loop then falls back to the shared key).
    voz_key = environ.get(VOZ_KEY, "").strip()
    if voz_key:
        _pin_vars(home / ".env", {VOZ_KEY: voz_key})
        print(f"[03-biglobster] Pinned {VOZ_KEY} in {home / '.env'}")

    # 1b. Auditor profile uses its OWN GitHub identity (hermes-auditor), never the
    #     shared agent token — a reviewer must be a distinct identity from the
    #     authors it reviews. Resolved BEFORE the per-profile loop so the loop can
    #     exclude GITHUB_TOKEN/GH_TOKEN from the auditor's .env outright instead of
    #     writing the shared token and hoping a later override catches it.
    #     Invariant: the auditor profile holds ONLY the bot token, NEVER the shared
    #     one — fail closed (no credential at all) if HERMES_AUDITOR_GITHUB_TOKEN is
    #     unset. A silent fallback here previously let the auditor authenticate
    #     `gh`/`git` AS the human account that owns the shared token when the bot
    #     token was transiently missing at boot (found 2026-07-15, biglobster PR
    #     #356's first review posted under the CEO's own GitHub identity).
    auditor_token = _resolve(home, environ, "HERMES_AUDITOR_GITHUB_TOKEN")

    # Dedicated OpenRouter key for the auditor, resolved the same way. Lets the
    # auditor's LLM spend bill to — and be capped by — a SEPARATE OpenRouter key
    # from the shared content fleet, so content agents exhausting the shared key's
    # weekly limit can no longer starve the auditor (the whole auditor cron failed
    # HTTP 402 for >1 day on 2026-09-01 once the shared key hit its cap). OPTIONAL:
    # if unset, the auditor keeps the shared OPENROUTER_API_KEY the §1 loop already
    # wrote — a missing LLM key kills reviews outright, so this falls back for
    # availability rather than failing closed like the GitHub token above.
    auditor_openrouter_key = _resolve(home, environ, "HERMES_AUDITOR_OPENROUTER_API_KEY")

    # 1e. Rental Langfuse pin, resolved once. Both or neither: half a key pair
    #     traces nowhere, so it is treated as unset.
    rental_langfuse = _rental_langfuse_pairs(home, environ)

    # Per-profile .env files — keeps tenant gateways on current keys after a rotation.
    for prof in real_profiles(home):
        prof_env = prof / ".env"
        if prof.name == "auditor":
            exclude, why = AUDITOR_EXCLUDE, ""
        elif is_rented_tenant(prof_env):
            exclude = TENANT_EXCLUDE
            why = (" (BYOK tenant — kept its own OPENROUTER_API_KEY/PEXELS_API_KEY;"
                   " withheld our shared keys: " + "/".join(TENANT_STRIP) + ")")
        else:
            exclude, why = (), ""
        sync_env_file(prof_env, environ, exclude=exclude)
        if prof.name == "team":
            pin_team_gmail(prof_env, home, environ)
            print(f"[03-biglobster] Pinned Prospector Gmail keys in {prof_env}")
        if is_rented_tenant(prof_env):
            # The exclude only stops FUTURE overwrites — a profile that already
            # picked up EXA_API_KEY/HUGGINGFACE_API_KEY from a boot before that
            # fix shipped keeps that stale line forever otherwise (no manifest of
            # already-provisioned tenants exists to backfill by hand; this loop
            # already visits every one of them, every boot).
            content = prof_env.read_text(encoding="utf-8-sig") if prof_env.exists() else ""
            stripped = _strip_vars(content, TENANT_STRIP)
            if stripped != content:
                prof_env.write_text(stripped, encoding="utf-8")
                print(f"[03-biglobster] Stripped stale shared keys ({', '.join(TENANT_STRIP)}) "
                      f"from {prof_env}")
            pair = rental_langfuse.get(prof.name, ("", ""))
            _pin_vars(prof_env, rental_langfuse_pin(*pair))
            if all(pair):
                print(f"[03-biglobster] Pinned {prof.name}'s own Langfuse keys in {prof_env}")
            else:
                print(f"[03-biglobster] WARNING: {prof.name} has no Langfuse project of its own "
                      f"({' / '.join(rental_langfuse_source(prof.name))}): tracing off")
        print(f"[03-biglobster] Synced env vars into {prof_env}{why}")

    auditor = home / "profiles" / "auditor"
    if not (auditor / "SOUL.md").exists():
        return
    auditor_env = auditor / ".env"
    if auditor_token:
        _pin_vars(auditor_env, {"GITHUB_TOKEN": auditor_token, "GH_TOKEN": auditor_token})
        print("[03-biglobster] Auditor profile pinned to hermes-auditor GitHub identity")
    else:
        # Fail closed: strip any stale GITHUB_TOKEN/GH_TOKEN lines (defense in
        # depth — the loop above already excluded them) so the auditor's gh/git
        # simply have no credential this boot, instead of silently keeping
        # whatever was written before. Loud, because a quiet no-op here is
        # exactly what let the fallback slip by unnoticed before.
        if auditor_env.exists():
            auditor_env.write_text(
                _strip_vars(auditor_env.read_text(encoding="utf-8-sig"), AUDITOR_EXCLUDE),
                encoding="utf-8")
        print("[03-biglobster] WARNING: HERMES_AUDITOR_GITHUB_TOKEN not set — "
              "auditor profile has NO GitHub credential this boot (fail-closed, "
              "will never fall back to the shared token)")

    # 1c. Auditor review-model knobs. Two env vars let the CEO swap the system- and
    #     content-tier review models from Zeabur without a redeploy (auditor/llm.py
    #     reads them at call time). Stamp whatever is set in the container env into
    #     the auditor .env so the cron's agent subprocess inherits them; if unset,
    #     auditor/llm.py falls back to its documented cheap defaults. Auditor-only —
    #     deliberately NOT in the shared INJECT list (other profiles don't review).
    knobs = {}
    for var in ("HERMES_AUDITOR_SYSTEM_MODEL", "HERMES_AUDITOR_CONTENT_MODEL",
                "HERMES_AUDITOR_JUDGE_MAX_TOKENS", "HERMES_AUDITOR_JUDGE_REASONING_EFFORT",
                "HERMES_AUDITOR_JUDGE_DEADLINE_SECONDS"):
        val = environ.get(var, "").strip()
        if val:
            knobs[var] = val
    content = auditor_env.read_text(encoding="utf-8-sig") if auditor_env.exists() else ""
    for var, val in knobs.items():
        content = _strip_vars(content, (var,))
        if content and not content.endswith("\n"):
            content += "\n"
        content += f"{var}={val}\n"
    auditor_env.write_text(content, encoding="utf-8")

    # 1d. Dedicated OpenRouter key override. The loop above wrote the SHARED
    #     OPENROUTER_API_KEY into the auditor .env; a dedicated key replaces it here,
    #     after the loop, so this override always wins. It is also pinned under its own
    #     name: child processes never inherit HERMES_AUDITOR_OPENROUTER_API_KEY (Tier-1
    #     strip, terminal_backends/local_env_policy.py), so auditor/llm.py finds it in this
    #     file, by the name that says spend is isolated.
    if auditor_openrouter_key:
        _pin_vars(auditor_env, {"OPENROUTER_API_KEY": auditor_openrouter_key,
                                "HERMES_AUDITOR_OPENROUTER_API_KEY": auditor_openrouter_key})
        print("[03-biglobster] Auditor profile pinned to dedicated OpenRouter key")


# ── §2: config.yaml ────────────────────────────────────────────────────────────


def _parse_env_lines(text: str) -> dict:
    vals = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            vals[k.strip()] = v.strip()
    return vals


def reconcile_group_topics(cfg: dict, profiles_src: Path = PROFILES_SRC) -> bool:
    """Ensure inbound topic->profile bindings exist in telegram.extra.group_topics.

    Derived from each bundled profile's routing.env. The live bindings were only
    ever set by hand (via the panel), so a fresh/rebuilt volume would lose all topic
    routing — every message would fall through to the default profile. Rebuilding
    them here makes routing reproducible from the image (DR) and back-fills any
    missing binding on existing volumes. Conservative: only ADDS a chat/topic entry
    or corrects a topic's `profile`; never removes user-defined topics, renames
    existing ones, or touches other telegram config (allowed_chats, reactions,
    token, ...). Returns True if cfg changed.
    """
    if not profiles_src.is_dir():
        return False
    changed = False
    for renv in sorted(profiles_src.glob("*/routing.env")):
        pname = renv.parent.name
        vals = _parse_env_lines(renv.read_text(encoding="utf-8-sig"))
        chat = vals.get("TELEGRAM_HOME_CHANNEL")
        thread = vals.get("TELEGRAM_HOME_CHANNEL_THREAD_ID")
        if not chat or not thread:
            continue
        try:
            thread = int(thread)
        except ValueError:
            continue
        tg = cfg.setdefault("telegram", {})
        if not isinstance(tg, dict):
            return changed
        extra = tg.setdefault("extra", {})
        if not isinstance(extra, dict):
            return changed
        gts = extra.get("group_topics")
        if not isinstance(gts, list):
            gts = []
            extra["group_topics"] = gts
        chat_entry = next(
            (e for e in gts if isinstance(e, dict) and str(e.get("chat_id")) == str(chat)),
            None,
        )
        if chat_entry is None:
            chat_entry = {"chat_id": chat, "topics": []}
            gts.append(chat_entry)
            changed = True
        topics = chat_entry.setdefault("topics", [])
        if not isinstance(topics, list):
            continue
        topic = next(
            (t for t in topics if isinstance(t, dict) and t.get("thread_id") == thread),
            None,
        )
        if topic is None:
            topics.append({"name": pname, "profile": pname, "thread_id": thread})
            changed = True
        elif topic.get("profile") != pname:
            topic["profile"] = pname
            changed = True
    return changed


def topic_routes(cfg: dict, served: set) -> list:
    """One ``profile_routes`` entry per group_topics topic bound to a served profile.

    Keyed on chat_id + thread_id (the topic), sorted so the list is stable across boots.
    A profile upstream does not serve is left out: a route to it makes the gateway drop
    the message (``ProfileRouteRejected``), where the subprocess path still answers.
    """
    tg = cfg.get("telegram")
    extra = tg.get("extra") if isinstance(tg, dict) else None
    chats = extra.get("group_topics") if isinstance(extra, dict) else None
    routes = {}
    for chat in chats if isinstance(chats, list) else []:
        if not isinstance(chat, dict) or chat.get("chat_id") in (None, ""):
            continue
        for topic in chat.get("topics") if isinstance(chat.get("topics"), list) else []:
            if not isinstance(topic, dict):
                continue
            profile, thread = topic.get("profile"), topic.get("thread_id")
            if not profile or thread in (None, "") or profile not in served:
                continue
            chat_id, thread_id = str(chat["chat_id"]), str(thread)
            routes[(chat_id, thread_id)] = {
                "name": f"{ROUTE_NAME_PREFIX}{profile}:{thread_id}",
                "platform": "telegram",
                "chat_id": chat_id,
                "thread_id": thread_id,
                "profile": profile,
            }
    return [routes[k] for k in sorted(routes)]


def _routes_slot(cfg: dict) -> tuple:
    """``(container, key)`` holding the profile_routes upstream actually reads.

    gateway/config_loader.py bridges a top-level ``profile_routes`` whose value is not None
    ahead of ``gateway.profile_routes`` (mode "none", an empty list included), so writing
    the nested key while a top-level one exists would be silently ignored.
    """
    if cfg.get("profile_routes") is not None:
        return cfg, "profile_routes"
    return _section(cfg, "gateway"), "profile_routes"


def normalize_retired_multiplex_false(cfg: dict) -> bool:
    """Rewrite an explicit ``multiplex_profiles: false`` to ``true``; leave every other value.

    Upstream retired ``false``, but rewrites it (``persist_resolved_default``) only when no
    blocker holds; with one, config.yaml keeps ``false`` and the gateway comes up standalone.
    The OVERRIDES pin used to close that on every boot. This does the same for ``false`` only:
    an unset key stays upstream's to decide. Reads both spellings upstream's loader accepts.
    """
    changed = False
    gateway = cfg.get("gateway")
    for container in (cfg, gateway if isinstance(gateway, dict) else None):
        if isinstance(container, dict) and container.get("multiplex_profiles") is False:
            container["multiplex_profiles"] = True
            changed = True
    return changed


def reconcile_profile_routes(cfg: dict, served: Optional[set]) -> bool:
    """Replace our generated routes with the current bound topics; keep every other route.

    ``served`` None (the served set could not be read) leaves the routes untouched rather
    than guessing. Returns True if changed.
    """
    if served is None:
        return False
    container, key = _routes_slot(cfg)
    current = container.get(key)
    current = current if isinstance(current, list) else []
    kept = [r for r in current
            if not (isinstance(r, dict) and str(r.get("name", "")).startswith(ROUTE_NAME_PREFIX))]
    wanted = kept + topic_routes(cfg, served)
    if wanted == current:
        return False
    container[key] = wanted
    return True


def served_profiles() -> Optional[set]:
    """Upstream's served-profile set (``profiles_to_serve``, a pure directory read), or None."""
    try:
        from hermes_cli.profiles import profiles_to_serve

        return {name for name, _home in profiles_to_serve(multiplex=True)}
    except Exception as e:
        print(f"[03-biglobster] Warning: served profiles unreadable ({e}); profile_routes left as is")
        return None




def reconcile_cfg(
    cfg: dict,
    label: str,
    environ: Mapping[str, str],
    *,
    is_rented: bool = False,
    profiles_src: Path = PROFILES_SRC,
    served: Optional[set] = None,
) -> bool:
    """Apply §2 to one parsed config in place. Returns True when anything changed.

    ``served`` (main only) is the profile set upstream serves; None skips the route step.
    """
    changed = reconcile_profile_cfg(cfg, label, environ, is_rented=is_rented)
    # The owner (`main`) profile must NOT carry the GSC server. Volumes
    # provisioned before GSC moved to the biglobster profile still have it
    # written onto main's config.yaml (the old `label == "main"` gate);
    # actively shed it so the owner drops the biglobster.top credential and
    # the tool can't run in the wrong lane. Idempotent on clean volumes.
    if label == "main":
        dash = _section(cfg, "dashboard")
        if dash.get("trusted_proxies") != DASHBOARD_TRUSTED_PROXIES:
            dash["trusted_proxies"] = list(DASHBOARD_TRUSTED_PROXIES)
            changed = True
        servers = cfg.get("mcp_servers")
        if isinstance(servers, dict) and "gsc" in servers:
            del servers["gsc"]
            changed = True
        # Inbound topic->profile routing lives only on the main profile's
        # config. Rebuild it from the profiles' routing.env so it survives a
        # volume rebuild (DR) and back-fills missing bindings.
        if reconcile_group_topics(cfg, profiles_src):
            changed = True
        # Stage 3 step 4: no multiplex pin, but a retired explicit `false` is still corrected.
        if normalize_retired_multiplex_false(cfg):
            print("[03-biglobster] Rewrote retired gateway.multiplex_profiles: false to true")
            changed = True
        # Stage 2b: route every bound topic in-process (after group_topics, so a binding
        # rebuilt above is routed the same boot).
        if reconcile_profile_routes(cfg, served):
            changed = True
        if reconcile_webapp(cfg, environ):
            changed = True
    return changed


def reconcile_config(
    config_path: Path,
    label: str,
    environ: Mapping[str, str],
    *,
    is_rented: bool = False,
    profiles_src: Path = PROFILES_SRC,
    served: Optional[set] = None,
) -> None:
    """§2 for one config.yaml on disk: rewritten only when something changed, never raises.

    The write goes through ``atomic_config_replace``, upstream's writer for a complete
    desired state (scripts/check_config_yaml_writers.py): atomic, so a pod killed mid-boot
    cannot leave a truncated config, and comment-preserving. Not ``atomic_config_write``:
    since upstream v0.22 that refuses any write that drops a key, and this function
    deletes keys on purpose (the per-profile image model), so every pin of that profile was
    silently not saved. The heredoc this replaced
    used a plain ``yaml.dump``; the resulting mapping is the same, keys this function
    deletes included. Importing it lays out the HERMES_HOME skeleton (and seeds a missing
    root SOUL.md) and the writer keeps bounded snapshots in backups/config/ — both exactly
    what the gateway does when it starts a moment later.
    """
    import hermes_yaml as yaml  # PyYAML left the image with upstream v0.22

    from hermes_cli.config import atomic_config_replace

    if not config_path.exists():  # config-reader: ok — boot-time reconciler of the on-disk file it rewrites, before any backend runs
        print(f"[03-biglobster] {label}: config.yaml not present yet — skipping")
        return
    try:
        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}  # config-reader: ok — boot-time reconciler of the on-disk file it rewrites, before any backend runs
        if reconcile_cfg(cfg, label, environ, is_rented=is_rented,
                         profiles_src=profiles_src, served=served):
            atomic_config_replace(config_path, cfg)
            print(f"[03-biglobster] {label}: reconciled config.yaml keys")
        else:
            print(f"[03-biglobster] {label}: config.yaml keys already current")
    except Exception as e:
        print(f"[03-biglobster] Warning: {label} config.yaml reconcile failed: {e}")


def reconcile_configs(home: Path, environ: Mapping[str, str],
                      profiles_src: Path = PROFILES_SRC, served: Optional[set] = None) -> None:
    """§2 for main, then every real profile (after §1, so tenant markers are current).

    ``served`` defaults to upstream's served-profile set, read once for main's routes.
    """
    if served is None:
        served = served_profiles()
    reconcile_config(home / "config.yaml", "main", environ, profiles_src=profiles_src,
                     served=served)
    for prof in real_profiles(home):
        rented = is_rented_tenant(prof / ".env")
        reconcile_config(
            prof / "config.yaml", prof.name, environ,
            is_rented=rented,
            profiles_src=profiles_src,
        )


# §2c: catalog plugins baked into the image (owner, 2026-10-23). Upstream v0.22 moved Langfuse out
# of core into the `langfuse` catalog plugin, which its left-core migration installs at gateway start
# by cloning GitHub, so a failed fetch quietly turned tracing off. The Dockerfile's catalog_plugins
# stage bakes the tree at plugin-catalog/<name>.yaml's sha (verified there); its Python dependency is
# in the venv (pyproject's observability extra). Placing it here, with the same install record a
# catalog install writes, makes upstream's migration find it installed and fetch nothing.
VENDOR_PLUGINS = Path("/opt/hermes/vendor-plugins")
CATALOG_DIR = Path(__file__).resolve().parents[2] / "plugin-catalog"
BAKED_CATALOG_PLUGINS = ("langfuse",)


def _catalog_entry(name: str, catalog_dir: Path) -> dict:
    import hermes_yaml as yaml

    entry = yaml.safe_load((catalog_dir / f"{name}.yaml").read_text(encoding="utf-8-sig")) or {}
    return {"name": str(entry["name"]), "repo": str(entry["repo"]), "tier": str(entry.get("tier") or "community"),
            "subdir": str(entry.get("subdir") or "") or None}


def _place_baked_plugin(home: Path, name: str, tree: Path, sha: str, entry: dict) -> str:
    """Place *tree* as *home*'s catalog install of *name* at *sha*. Returns what it did.

    Leaves alone a home that does not use the plugin, one already at *sha*, and a tree that is not
    the fork's bake (a user's own install, or another source). Replaces only an earlier bake, so a
    catalog pin bump in a later image reaches every home."""
    import shutil

    from hermes_cli import plugins_cmd_git as git
    from hermes_cli.left_core_migration import langfuse_in_use
    from hermes_cli.plugins_cmd_catalog import write_catalog_sidecar_record
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    if name == "langfuse" and not langfuse_in_use(home):
        return "not used"
    source = git._canonical_source(entry["repo"], entry["subdir"])
    token = set_hermes_home_override(home)
    try:
        prior = git._pc()._read_install_metadata().get(name)
        target = home / "plugins" / name
        if target.exists() or target.is_symlink():
            ours = isinstance(prior, dict) and prior.get("source") == source and prior.get("pinned") is True
            if not ours:
                return "kept (not the fork's bake)"
            if prior.get("revision") == sha and target.is_dir():
                return "current"
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.parent / f".{name}.baked"
        shutil.rmtree(staging, ignore_errors=True)
        shutil.copytree(tree, staging, symlinks=True)
        catalog = {"name": entry["name"], "repo": entry["repo"], "tier": entry["tier"]}
        write_catalog_sidecar_record(staging, catalog, sha)
        if target.exists() or target.is_symlink():
            retired = target.parent / f".{name}.retired"
            shutil.rmtree(retired, ignore_errors=True)
            os.replace(target, retired)
            os.replace(staging, target)
            shutil.rmtree(retired, ignore_errors=True)
        else:
            os.replace(staging, target)
        git._update_install_record(name, lambda _old: {
            "pinned": True, "revision": sha, "source": source,
            "catalog": {**catalog, "sha": sha, "pin": sha},
        })
        return "placed"
    finally:
        reset_hermes_home_override(token)


def place_catalog_plugins(home: Path, vendor_root: Path = VENDOR_PLUGINS,
                          catalog_dir: Path = CATALOG_DIR) -> None:
    """§2c, after §2 (so each home's plugins.enabled is current): the baked catalog plugins into
    main and every real profile that uses them. Non-fatal per home; a missing bake (a local run, an
    image built before it) is a no-op."""
    for name in BAKED_CATALOG_PLUGINS:
        tree, sha_file = vendor_root / name, vendor_root / f"{name}.sha"
        if not tree.is_dir() or not sha_file.is_file():
            continue
        sha = sha_file.read_text(encoding="utf-8-sig").strip()
        entry = _catalog_entry(name, catalog_dir)
        for target_home in [home, *real_profiles(home)]:
            label = "main" if target_home == home else target_home.name
            try:
                outcome = _place_baked_plugin(target_home, name, tree, sha, entry)
            except Exception as e:
                print(f"[03-biglobster] Warning: baked {name} plugin not placed for {label}: {e}")
                continue
            if outcome == "placed":
                print(f"[03-biglobster] {label}: placed the baked {name} plugin at {sha[:12]}")


# The Webapp loads its own plugins from ``<home>/desktop-plugins`` only, so the owner's page
# (plugins/control) puts its menu entry there on every boot.
APP_PAGE_SRC = CATALOG_DIR.parent / "plugins" / "control" / "webapp" / "plugin.js"
APP_PAGE_NAME = "bl-control"  # the folder and the plugin's ``id``


def place_app_page(home: Path, source: Path = APP_PAGE_SRC) -> None:
    """§2d: the Webapp's «Control» entry, rewritten only when the image brings another version."""
    from utils import atomic_replace

    target = home / "desktop-plugins" / APP_PAGE_NAME / "plugin.js"
    try:
        wanted = source.read_bytes()
        if target.is_file() and target.read_bytes() == wanted:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.with_name(".plugin.js.tmp")
        staging.write_bytes(wanted)
        atomic_replace(staging, target)
        print("[03-biglobster] main: placed the Control page in the Webapp")
    except OSError as e:
        print(f"[03-biglobster] Warning: Control page not placed in the Webapp: {e}")


def main(argv: Optional[list] = None) -> int:
    home = Path(os.environ.get("HERMES_HOME", "/opt/data"))
    sync_envs(home, os.environ)
    reconcile_configs(home, os.environ)
    place_catalog_plugins(home)
    place_app_page(home)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
