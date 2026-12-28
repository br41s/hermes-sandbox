"""Config keys every profile's config.yaml carries (fork-owned).

The per-profile half of ``boot_reconcile`` §2, moved here so ``scripts/provision_bl_client.py``
can write a new rental's config exactly as the next boot would, without importing
boot_reconcile: CI selects tests by import graph (``scripts/ci/select_tests.py``), and the web
server reaches the provisioner, so that edge would make every boot_reconcile change run the whole
suite (the same reason ``env_pins`` exists). ``boot_reconcile`` re-exports every name and adds
the main-only keys (dashboard proxies, topic routes).
"""

from __future__ import annotations

from typing import Mapping

# 2. Re-assert runtime-critical config keys (idempotent). docker/config.yaml
#    is the first-boot source of truth; here we only force the keys that must
#    track the intended deploy even on volumes seeded before a change.
#    Applied to BOTH the main config.yaml and every per-profile config.yaml so
#    new profiles created via `hermes profile create` get working provider
#    settings immediately without requiring a manual setup step.
OVERRIDES = {
    ("web", "backend"): "exa",
    ("image_gen", "provider"): "openrouter",
    ("video_gen", "provider"): "huggingface",
    ("memory", "memory_char_limit"): 6000,
    ("memory", "user_char_limit"): 3000,
    # Tool-iteration budget per agent run. Cron uses this as max_iterations
    # (cron/scheduler.py), and 60 was too tight for heavy jobs like the SEO/GEO
    # cron — they exhausted it mid-run, so the run ended completed=False and the
    # model's summary surfaced as a RuntimeError. Raised to 90 (run_agent's own
    # default). Enforced on main + every profile so the budget is uniform.
    ("agent", "max_turns"): 90,
    # Shutdown drain budgets must fit inside s6's stop grace (Dockerfile:
    # S6_KILL_GRACETIME=20s, the only s6 timer the gateway's dynamic slot gets), or a
    # deploy made while a chat turn or cron run is in flight is SIGKILLed mid-drain:
    # unclean exit, state.db quick_check on the next boot. The seed config asked for
    # 180s and upstream's cron default is 30s. Interrupted turns are marked
    # resume_pending before the drain, so they resume.
    ("agent", "restart_drain_timeout"): 10,
    ("agent", "cron_drain_timeout"): 10,
    # Privacy: ask OpenRouter to route only to providers that neither store the prompt nor
    # train on it. Replaces the account-wide Zero Data Retention switch, which left models
    # with no provider at all (meta/muse-image and qwen3.7-flash had 0 ZDR endpoints).
    # Read by the gateway turn (gateway/run_turn*.py), the cron agent (cron/scheduler.py)
    # and delegation; auxiliary tasks and the OpenRouter image/video plugins add it through
    # fork_ext/openrouter_data_policy.py; the auditor judge sends its own (auditor/llm.py).
    # Forced like the rest of this table so a profile cannot opt itself out.
    ("provider_routing", "data_collection"): "deny",
    # Skill writes wait for a human (owner, 2026-10-23). Upstream v0.22 (e3d2e57c9e) lets the
    # background skill review patch ANY skill, not only the ones it created; with this on, every
    # skill write (foreground or background) is staged under <HERMES_HOME>/pending/skills/ and
    # applied only when approved (`/skills approval`). Forced so a profile cannot opt out.
    ("skills", "write_approval"): True,
    # Triage never auto-decomposes (owner, 2026-12-05). Upstream's default (True) split an
    # Explorador card moved to `triage` into tasks for the default and biglobster profiles,
    # whose dispatcher workers acted outside the Explorador's limits (one registered BigLobster
    # on agentes.ai). Read fresh on every dispatcher tick (gateway/kanban_watchers_common.py).
    ("kanban", "auto_decompose"): False,
    # Plugin updates wait for a deploy (owner, 2026-12-21). Upstream v1.0.8 turned
    # plugins.auto_apply on by default (unset means on), so the gateway would pull and apply
    # plugin updates in production between deploys, untested and unreviewed. Forced off on
    # main and every profile; the hourly check still logs when updates exist.
    ("plugins", "auto_apply"): False,
    # Agents never propose scheduled jobs on their own (owner, 2026-12-28). Upstream v1.1 turned
    # cron.proactive on by default (unset means on): every profile's system prompt, rentals
    # included, would tell the model to create jobs nobody asked for and show "run this on a
    # schedule?" cards. Jobs the user asks for, and `/suggestions catalog`, still work.
    ("cron", "proactive"): False,
}

# Forced on every NAMED profile, never on main (stage 3 step 5, ops/multiplex-stage3-plan.md).
# Upstream sizes one parallel pool per profile home from that home's cron.max_parallel_jobs
# (unbounded by default). 1 keeps a profile's jobs serial and in submit order, as the fork's
# single lane did, while profiles now run beside each other, so a 38-minute auditor run no
# longer holds a client's Gap Hunter. Main is left unbounded: its plain jobs (backups, the
# incident watcher) never were on the lane, and pinning them would queue the hourly watcher
# behind the nightly backup.
PROFILE_OVERRIDES = {
    ("cron", "max_parallel_jobs"): 1,
}

# Cost ceilings the upstream merge would otherwise raise; applied only where a
# config does not set them (see reconcile_config). Values = today's defaults.
PIN_IF_MISSING = {
    ("delegation", "max_iterations"): 50,
    ("delegation", "max_concurrent_children"): 3,
    # Upstream v2026.8.31 (c32119b12c) made the agent loop's default UNLIMITED;
    # cron now takes its cap only from agent.max_turns. 90 is the budget
    # auditor.pending's DEFAULT_LIMIT is sized against (CLAUDE.md, "One cron
    # job at a time per profile; profiles run side by side").
    ("agent", "max_turns"): 90,
}

AUDITOR_ORCHESTRATOR_DEFAULT = "deepseek/deepseek-v4-flash-0731"
FALLBACK_MODEL_DEFAULT = "deepseek/deepseek-v4-flash"
OPENROUTER_REQUEST_TIMEOUT = 600
# Tighter for the auditor: every trickled call costs it the whole value (see reconcile_cfg).
AUDITOR_OPENROUTER_REQUEST_TIMEOUT = 420
# OpenRouter providers the auditor never routes to (see reconcile_cfg). auditor/llm.py mirrors it;
# tests/test_auditor_provider_pinning.py keeps the two equal.
AUDITOR_IGNORED_PROVIDERS = ["open-inference"]

GSC_SERVER = {
    "command": "/opt/hermes/.venv/bin/python",
    "args": ["/opt/hermes/optional-mcps/gsc/server.py"],
    "env": {"GSC_SERVICE_ACCOUNT_B64": "${GSC_SERVICE_ACCOUNT_B64}"},
    "timeout": 60,
}


def _section(cfg: dict, name: str) -> dict:
    """``cfg[name]`` as a dict, replacing anything else (None, a scalar) with ``{}``."""
    if not isinstance(cfg.get(name), dict):
        cfg[name] = {}
    return cfg[name]


def ensure_cron_phone_toolset(cfg: dict) -> bool:
    """Keep ``phone-harness`` known-but-off for cron: plugin toolsets are on by default.

    ``hermes_cli/tools_config.py::_enabled_plugin_toolsets`` enables a plugin toolset unless it
    is listed in ``known_plugin_toolsets.<platform>`` and absent from the saved
    ``platform_toolsets.<platform>`` list. Listing it under cron only — never in
    ``platform_toolsets`` — leaves it off for cron jobs with no per-job ``enabled_toolsets``,
    while a job that names ``phone-harness`` there still gets it.
    """
    known = cfg.get("known_plugin_toolsets")
    if not isinstance(known, dict):
        known = cfg["known_plugin_toolsets"] = {}
    cron = known.get("cron")
    if not isinstance(cron, list):
        cron = known["cron"] = []
    if "phone-harness" in cron:
        return False
    cron.append("phone-harness")
    return True


def _pin_fixed_keys(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    for (section, key), val in OVERRIDES.items():
        sec = _section(cfg, section)
        if sec.get(key) != val:
            sec[key] = val
            changed = True
    if label != "main":
        for (section, key), val in PROFILE_OVERRIDES.items():
            sec = _section(cfg, section)
            if sec.get(key) != val:
                sec[key] = val
                changed = True
    # Written only where ABSENT, never forced: pins today's value so the
    # next upstream merge cannot raise it silently, while a profile that
    # chose its own limit keeps it. Upstream v2026.9.x raises the
    # delegation defaults 50 -> 250 iterations and 3 -> 10 parallel
    # children — a 5x cost ceiling on every profile that never set them —
    # and v2026.8.31 already made agent.max_turns unlimited by default.
    for (section, key), val in PIN_IF_MISSING.items():
        sec = _section(cfg, section)
        if key not in sec:
            sec[key] = val
            changed = True
    return changed


def _drop_image_model_pins(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    # Images: every profile, rented or not, generates through the OpenRouter plugin
    # (OVERRIDES above) on its own scope's OPENROUTER_API_KEY — a rental on the client's,
    # never ours, and a rental without one gets no image backend at all (Brais,
    # 2026-12-16: FAL is dropped for rentals). The model is the service env's
    # OPENROUTER_IMAGE_MODEL, which the plugin's _resolve_model_chain reads before any
    # config key, inside a tenant's secret scope too, so a per-profile image_gen.model or
    # image_gen.openrouter.model is dead and only misleads whoever reads the file. Both
    # are dropped: up to 2026-12-16 boot wrote the curated OpenRouter model into every
    # profile, and bl-shoroban still carried a FAL model as image_gen.model.
    image_gen = cfg.get("image_gen")
    if isinstance(image_gen, dict):
        if "model" in image_gen:
            del image_gen["model"]
            changed = True
        pinned = image_gen.get("openrouter")
        if isinstance(pinned, dict) and "model" in pinned:
            del pinned["model"]
            changed = True
            if not pinned:
                del image_gen["openrouter"]
    return changed


def _pin_tenant_web_search(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    # Rented tenants: force web research onto the free ddgs backend, never the
    # "web.backend": "exa" override above. Deliberately a MORE SPECIFIC key
    # (search_backend, not backend) — the resolver (agent/web_search_registry.py
    # get_active_search_provider) reads search_backend first and only falls back
    # to backend when it's unset, so this wins without having to touch/remove the
    # generic override. Forces the provider even before the ddgs package is
    # physically installed on a fresh tenant (its own lazy-install fires on first
    # real search — plugins/web/ddgs/provider.py). See issue #174: EXA_API_KEY
    # billed every tenant's web_search calls to BigLobster's own Exa account; §1
    # stops handing tenants the key at all, this is the other half — without it, a
    # tenant with a stale key already on disk (or none at all) would still either
    # bill us or hard-fail with "no provider configured".
    if is_rented:
        web = _section(cfg, "web")
        if web.get("search_backend") != "ddgs":
            web["search_backend"] = "ddgs"
            changed = True
    return changed


def _reconcile_main_model(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    # model.default from HERMES_DEFAULT_MODEL when provided.
    # AUDITOR EXEMPTION: the auditor profile's base model drives a tool-calling
    # ORCHESTRATOR loop (gh / python -m auditor.*), not prose. The free,
    # rate-limited owl-alpha default makes weak tool decisions and derails into
    # long flailing runs (blocked rm/script/auth.json retries) that take ~25min
    # and starve every other cron (agent runs serialize). Pin the auditor to a
    # reliable cheap orchestrator instead — tunable from Zeabur via
    # HERMES_AUDITOR_ORCHESTRATOR_MODEL, mirroring the §1c review-model knobs.
    # The reviewer models (auditor/llm.py, §1c) are separate and unaffected.
    # The default names the DATED slug on purpose: the undated alias
    # `deepseek/deepseek-v4-flash` resolves to the 0423 snapshot on
    # OpenRouter ($0.087/M input) while `-0731` is $0.065/M — 25% cheaper
    # on the input tokens that are ~99% of this orchestrator's bill
    # (tasks/token-optimization.md). Never let the auditor fall back to the
    # undated alias.
    eff_model = environ.get("HERMES_DEFAULT_MODEL", "")
    if label == "auditor":
        eff_model = environ.get(
            "HERMES_AUDITOR_ORCHESTRATOR_MODEL", AUDITOR_ORCHESTRATOR_DEFAULT).strip()
    if eff_model:
        mv = cfg.get("model")
        if isinstance(mv, dict):
            cur = mv.get("default")
        elif isinstance(mv, str):
            cur = mv.strip()
        else:
            cur = None
        if cur != eff_model:
            if isinstance(mv, dict):
                mv["default"] = eff_model
                cfg["model"] = mv
            else:
                cfg["model"] = {"default": eff_model, "provider": "openrouter", "base_url": ""}
            changed = True
    return changed


def _reconcile_fallback_model(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    # fallback_model must stay a DIFFERENT model than model.default — a
    # fallback that matches the main model is a no-op retry against the
    # same dead/rate-limited upstream. Incident 2026-07-02: swapping the
    # main model to tencent/hy3-preview also clobbered fallback_model to
    # the same value on 4 profiles (main, biglobster, finview, grow-shop,
    # socialagenda), silently disabling fallback account-wide. Reconciled
    # here like model.default so this can't drift again. Auditor is
    # exempt — OpenRouter's own provider fallback serves it, not this key.
    if label != "auditor":
        fb_model = environ.get("HERMES_FALLBACK_MODEL", FALLBACK_MODEL_DEFAULT).strip()
        if fb_model:
            fbv = cfg.get("fallback_model")
            if not isinstance(fbv, dict):
                fbv = {}
            if fbv.get("model") != fb_model:
                fbv["model"] = fb_model
                fbv["provider"] = "openrouter"
                cfg["fallback_model"] = fbv
                changed = True
    return changed


def _reconcile_auditor_routing(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    # AUDITOR: route like the rest of the fleet, minus OpenInference.
    # The old `order: ["deepseek"]` pin (2026-07-02, for a warm DeepSeek
    # prompt cache) never took effect: the OpenRouter account refuses
    # providers that train on paid prompts, and DeepSeek's own API does, so
    # routing drops it ("Paid model training violation (account settings)",
    # probed 2026-10-01). DeepSeek served 0 of 3,993 logged calls. Worse, the
    # dead pin put the auditor in a different fallback pool led by
    # OpenInference's fp4 endpoint, which trickles responses for 10-50 min.
    # All 7 OpenInference calls in the fleet were the auditor's, and the
    # unpinned profiles (~3,400 calls, mostly Together/AtlasCloud/Parasail)
    # had no slow calls. So: drop the pin (only the exact value we wrote,
    # never a hand-set order) and ignore OpenInference outright.
    if label == "auditor":
        pr = _section(cfg, "provider_routing")
        if pr.get("order") == ["deepseek"]:
            del pr["order"]
            changed = True
        if pr.get("ignore") != AUDITOR_IGNORED_PROVIDERS:
            pr["ignore"] = list(AUDITOR_IGNORED_PROVIDERS)
            changed = True
    return changed


def _pin_request_timeout(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    # Bound every OpenRouter request to 600s. Without a per-provider
    # request_timeout_seconds the httpx timeout falls back to
    # HERMES_API_TIMEOUT (1800s), which is LOOSER than the cron inactivity
    # watchdog (1200s) — so a hung non-streaming response was never a
    # retryable SDK timeout, it was always the watchdog killing the whole
    # run ("idle for 1204s ... waiting for non-streaming API response",
    # ~14 times since 2026-08 across auditor-review, gap hunters and the
    # Shoroban jobs). At 600s the request fails first and the agent's own
    # retry gets a second attempt inside the same run. Main + every
    # profile, because a profile job reads ITS config.yaml, not main's.
    # First set by hand on 2026-09-21; reconciled here so a newly
    # provisioned profile gets it too.
    # Since #376 it is also each streaming call's overall deadline, and
    # OpenRouter trickles the auditor's calls often (the first run after
    # that deploy did). The auditor gets 420s: its healthy calls are capped
    # at max_tokens 16000, so even at 40 tok/s they finish inside it, and
    # 8 of its 10 calls ever logged at 420-600s ran under 13 tok/s.
    # Three trickled attempts then end at ~21 min with a real API timeout
    # instead of the 30-min run ceiling.
    want_timeout = (AUDITOR_OPENROUTER_REQUEST_TIMEOUT if label == "auditor"
                    else OPENROUTER_REQUEST_TIMEOUT)
    orc = _section(_section(cfg, "providers"), "openrouter")
    if orc.get("request_timeout_seconds") != want_timeout:
        orc["request_timeout_seconds"] = want_timeout
        changed = True
    return changed


def _enable_langfuse(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    # Enable the Langfuse observability plugin when its keys are present.
    # The recorder is OPT-IN via plugins.enabled — the env keys alone do
    # NOT activate it (the #1 source of "I set the keys but see no traces").
    # Append the plugin's registry key (loader also accepts the bare
    # "langfuse") WITHOUT clobbering any other enabled plugins. Idempotent:
    # once present, later boots make no change. Gated on the keys so we
    # never enable a recorder that has nowhere to send traces.
    if environ.get("HERMES_LANGFUSE_PUBLIC_KEY") and environ.get("HERMES_LANGFUSE_SECRET_KEY"):
        plugins_cfg = _section(cfg, "plugins")
        enabled = plugins_cfg.get("enabled")
        if not isinstance(enabled, list):
            enabled = []
        if "observability/langfuse" not in enabled and "langfuse" not in enabled:
            enabled.append("observability/langfuse")
            plugins_cfg["enabled"] = enabled
            changed = True
    return changed


def _ensure_gsc_server(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    changed = False
    # Ensure the read-only GSC MCP server is registered — biglobster
    # profile only. docker/config.yaml ships this block, but that is only
    # the first-boot seed: an existing volume keeps its own config.yaml
    # (which starts as `mcp_servers: {}`), so the image change never reaches
    # the running agent and the SEO/GEO cron silently runs without Search
    # Console data. Scoped to the `biglobster` profile (the biglobster.top
    # website lane): the tool reads biglobster.top data and must NOT leak into
    # the owner (`main`) profile or other tenant profiles. The credential is
    # interpolated from the env at load time (tools/mcp_tool.py), so only the
    # ${...} placeholder is written here, never the key. See optional-mcps/gsc/.
    if label == "biglobster":
        servers = _section(cfg, "mcp_servers")
        if servers.get("gsc") != GSC_SERVER:
            servers["gsc"] = {**GSC_SERVER, "args": list(GSC_SERVER["args"]),
                              "env": dict(GSC_SERVER["env"])}
            changed = True
    return changed


# Plugins a rented website profile never uses, which upstream would otherwise install into every
# new home: the default plugin installer (``default: true`` catalog entries) and the left-core
# migrator both treat ``plugins.disabled`` as the owner's choice and install nothing it names.
# Each install rebuilt the shared dependencies, and each rebuild restarted the dashboard that serves
# /conectar mid sign-up (2026-12-21, Smart Servicios: hermes-mobile-app-connector, qqbot, weixin).
# Registry keys, so the left-core predicates (which read ``platforms/<x>``) match too.
TENANT_DISABLED_PLUGINS = ("hermes-mobile-app-connector", "platforms/qqbot", "platforms/weixin")


def _disable_tenant_unused_plugins(cfg: dict, label: str, environ: Mapping[str, str], is_rented: bool) -> bool:
    if not is_rented:
        return False
    plugins_cfg = _section(cfg, "plugins")
    enabled = plugins_cfg.get("enabled")
    disabled = plugins_cfg.get("disabled")
    if not isinstance(disabled, list):
        disabled = []
    wanted = enabled if isinstance(enabled, list) else []
    missing = [name for name in TENANT_DISABLED_PLUGINS if name not in disabled and name not in wanted]
    if not missing:
        return False
    plugins_cfg["disabled"] = [*disabled, *missing]
    return True


_PROFILE_PHASES = (
    _pin_fixed_keys,
    _drop_image_model_pins,
    _pin_tenant_web_search,
    _reconcile_main_model,
    _reconcile_fallback_model,
    _reconcile_auditor_routing,
    _pin_request_timeout,
    _enable_langfuse,
    _ensure_gsc_server,
    _disable_tenant_unused_plugins,
)


def reconcile_profile_cfg(
    cfg: dict,
    label: str,
    environ: Mapping[str, str],
    *,
    is_rented: bool = False,
) -> bool:
    """The keys of §2 that every profile gets, applied in place. True when anything changed.

    ``label`` is the profile name (``main`` for the root config); ``environ`` the service env.
    """
    # Every phase runs, in this order; each reports whether it changed anything.
    changed = False
    for phase in _PROFILE_PHASES:
        changed = phase(cfg, label, environ, is_rented) or changed
    # Every profile's cron default must not reach the phone: only a job that names
    # phone-harness in its own enabled_toolsets does (see ensure_cron_phone_toolset).
    changed = ensure_cron_phone_toolset(cfg) or changed
    return changed
