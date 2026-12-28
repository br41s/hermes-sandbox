"""Fork: the boot hook's env sync and config reconcile, on a fixture volume.

hermes_cli/fork_ext/boot_reconcile.py was a heredoc in docker/cont-init.d/03-biglobster-config
until 2026-09-28; the per-key contract tests (token propagation, BYOK images, delegation
pins, request timeout, auditor pinning) live beside the incidents they came from. These
cover the rest: the auditor's identity, topic routing, lane-scoped MCP servers, and the
hook's own invocation.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import hermes_yaml as yaml

from hermes_cli.fork_ext import boot_reconcile as br

REPO_ROOT = Path(__file__).resolve().parents[2]


def _profile(home: Path, name: str, env: str = "", cfg: dict | None = None) -> Path:
    prof = home / "profiles" / name
    prof.mkdir(parents=True)
    (prof / "SOUL.md").write_text("soul", encoding="utf-8")
    (prof / ".env").write_text(env, encoding="utf-8")
    if cfg is not None:
        (prof / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return prof


def _env(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _cfg(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture
def home(tmp_path) -> Path:
    home = tmp_path / "data"
    home.mkdir()
    return home


# ── the auditor's identity ─────────────────────────────────────────────────────


def test_auditor_gets_its_own_github_identity_never_the_shared_one(home):
    auditor = _profile(home, "auditor", "GITHUB_TOKEN=shared\nOTHER=1\n")
    br.sync_envs(home, {"GITHUB_TOKEN": "shared", "GH_TOKEN": "shared",
                        "HERMES_AUDITOR_GITHUB_TOKEN": "bot"})
    env = _env(auditor / ".env")
    assert "shared" not in env
    assert "GITHUB_TOKEN=bot\n" in env and "GH_TOKEN=bot\n" in env
    assert (home / ".env").read_text(encoding="utf-8").count("GITHUB_TOKEN=shared") == 1


def test_auditor_fails_closed_without_its_token(home, capsys):
    auditor = _profile(home, "auditor", "GITHUB_TOKEN=stale\nGH_TOKEN=stale\nOTHER=1\n")
    br.sync_envs(home, {"GITHUB_TOKEN": "shared", "GH_TOKEN": "shared"})
    assert _env(auditor / ".env") == "OTHER=1\n"
    assert "NO GitHub credential" in capsys.readouterr().out


def test_auditor_token_falls_back_to_the_main_env_file(home):
    (home / ".env").write_text("HERMES_AUDITOR_GITHUB_TOKEN=from-file\n", encoding="utf-8")
    auditor = _profile(home, "auditor")
    br.sync_envs(home, {})
    assert "GITHUB_TOKEN=from-file\n" in _env(auditor / ".env")


def test_auditor_dedicated_openrouter_key_wins_over_the_shared_one(home):
    auditor = _profile(home, "auditor")
    other = _profile(home, "biglobster")
    br.sync_envs(home, {"OPENROUTER_API_KEY": "shared",
                        "HERMES_AUDITOR_OPENROUTER_API_KEY": "auditor-only"})
    assert "\nOPENROUTER_API_KEY=auditor-only\n" in "\n" + _env(auditor / ".env")
    # Pinned by its own name too: children never inherit it (Tier-1 strip).
    assert "HERMES_AUDITOR_OPENROUTER_API_KEY=auditor-only\n" in _env(auditor / ".env")
    assert "shared" not in _env(auditor / ".env")
    assert "HERMES_AUDITOR_OPENROUTER_API_KEY" not in _env(other / ".env")
    assert "OPENROUTER_API_KEY=shared\n" in _env(other / ".env")


def test_voz_key_is_pinned_into_the_main_env_only(home):
    other = _profile(home, "biglobster")
    (home / ".env").write_text("VOZ_OPENROUTER_API_KEY=old\nA=1\n", encoding="utf-8")
    br.sync_envs(home, {"VOZ_OPENROUTER_API_KEY": "rotated"})
    main = _env(home / ".env")
    assert main.count("VOZ_OPENROUTER_API_KEY=") == 1 and "VOZ_OPENROUTER_API_KEY=rotated\n" in main
    assert "A=1\n" in main
    assert "VOZ_OPENROUTER_API_KEY" not in _env(other / ".env")


def test_unset_voz_key_leaves_the_main_env_line_alone(home):
    (home / ".env").write_text("VOZ_OPENROUTER_API_KEY=by-hand\n", encoding="utf-8")
    br.sync_envs(home, {"VOZ_OPENROUTER_API_KEY": "  "})
    assert "VOZ_OPENROUTER_API_KEY=by-hand\n" in _env(home / ".env")


def test_auditor_review_model_knobs_are_stamped_only_when_set(home):
    auditor = _profile(home, "auditor", "HERMES_AUDITOR_SYSTEM_MODEL=old\n")
    br.sync_envs(home, {"HERMES_AUDITOR_SYSTEM_MODEL": "new", "HERMES_AUDITOR_CONTENT_MODEL": "  "})
    env = _env(auditor / ".env")
    assert env.count("HERMES_AUDITOR_SYSTEM_MODEL=") == 1 and "HERMES_AUDITOR_SYSTEM_MODEL=new" in env
    assert "HERMES_AUDITOR_CONTENT_MODEL" not in env


def test_a_dir_without_soul_is_not_a_profile(home):
    ghost = home / "profiles" / "ghost"
    ghost.mkdir(parents=True)
    (ghost / ".env").write_text("A=1\n", encoding="utf-8")
    br.sync_envs(home, {"OPENROUTER_API_KEY": "k"})
    assert _env(ghost / ".env") == "A=1\n"


# ── Prospector's Gmail keys ────────────────────────────────────────────────────


def test_team_gmail_keys_are_pinned_only_in_the_team_profile(home, capsys):
    team = _profile(home, "team", "PROSPECTOR_GMAIL_USER=stale\nOTHER=1\n")
    other = _profile(home, "biglobster")
    br.sync_envs(home, {"PROSPECTOR_GMAIL_USER": "prospector@ejemplo.com",
                        "PROSPECTOR_GMAIL_APP_PASSWORD": "app-password"})
    env = _env(team / ".env")
    assert env.count("PROSPECTOR_GMAIL_USER=") == 1
    assert "PROSPECTOR_GMAIL_USER=prospector@ejemplo.com\n" in env
    assert "PROSPECTOR_GMAIL_APP_PASSWORD=app-password\n" in env
    assert "PROSPECTOR_GMAIL" not in _env(other / ".env")
    assert "PROSPECTOR_GMAIL" not in _env(home / ".env")
    assert f"Pinned Prospector Gmail keys in {team / '.env'}" in capsys.readouterr().out


def test_team_gmail_pin_strips_unset_keys(tmp_path):
    home = tmp_path / "data"
    home.mkdir()
    env_path = home / "profiles" / "team" / ".env"
    env_path.parent.mkdir(parents=True)
    env_path.write_text("PROSPECTOR_GMAIL_USER=stale\nPROSPECTOR_GMAIL_APP_PASSWORD=stale\nOTHER=1\n",
                        encoding="utf-8")
    br.pin_team_gmail(env_path, home, {})
    assert _env(env_path) == "OTHER=1\n"


def test_team_gmail_pin_writes_set_keys_and_resolves_from_the_main_env(tmp_path):
    (tmp_path / ".env").write_text("PROSPECTOR_GMAIL_USER=from-file@ejemplo.com\n", encoding="utf-8")
    env_path = tmp_path / "profiles" / "team" / ".env"
    env_path.parent.mkdir(parents=True)
    env_path.write_text("PROSPECTOR_GMAIL_USER=old\nPROSPECTOR_GMAIL_USER=older\nOTHER=1\n",
                        encoding="utf-8")
    br.pin_team_gmail(env_path, tmp_path, {"PROSPECTOR_GMAIL_APP_PASSWORD": "app-password"})
    env = _env(env_path)
    assert "OTHER=1\n" in env
    assert env.count("PROSPECTOR_GMAIL_USER=") == 1
    assert "PROSPECTOR_GMAIL_USER=from-file@ejemplo.com\n" in env
    assert "PROSPECTOR_GMAIL_APP_PASSWORD=app-password\n" in env


# ── config.yaml ────────────────────────────────────────────────────────────────


def test_group_topics_are_rebuilt_from_routing_env(home, tmp_path):
    src = tmp_path / "src"
    for name, thread in (("biglobster", "7"), ("grow-shop", "3"), ("broken", "x")):
        (src / name).mkdir(parents=True)
        (src / name / "routing.env").write_text(
            f"# c\nTELEGRAM_HOME_CHANNEL=-100\nTELEGRAM_HOME_CHANNEL_THREAD_ID={thread}\n",
            encoding="utf-8")
    cfg = {"telegram": {"extra": {"group_topics": [
        {"chat_id": -100, "topics": [{"thread_id": 3, "profile": "wrong", "name": "kept"},
                                     {"thread_id": 99, "profile": "mine", "name": "user"}]}]}}}

    assert br.reconcile_group_topics(cfg, src) is True
    topics = cfg["telegram"]["extra"]["group_topics"][0]["topics"]
    assert topics == [
        {"thread_id": 3, "profile": "grow-shop", "name": "kept"},
        {"thread_id": 99, "profile": "mine", "name": "user"},
        {"name": "biglobster", "profile": "biglobster", "thread_id": 7},
    ]
    assert br.reconcile_group_topics(cfg, src) is False


def test_gsc_server_is_biglobster_only_and_shed_from_main():
    main = {"mcp_servers": {"gsc": {"old": True}, "other": {}}}
    br.reconcile_cfg(main, "main", {}, profiles_src=Path("/nonexistent"))
    assert main["mcp_servers"] == {"other": {}}

    biglobster: dict = {}
    br.reconcile_cfg(biglobster, "biglobster", {})
    assert biglobster["mcp_servers"]["gsc"] == br.GSC_SERVER
    assert biglobster["mcp_servers"]["gsc"] is not br.GSC_SERVER

    tenant: dict = {}
    br.reconcile_cfg(tenant, "grow-shop", {})
    assert "gsc" not in tenant.get("mcp_servers", {})


def test_langfuse_is_enabled_only_with_both_keys():
    cfg = {"plugins": {"enabled": ["x"]}}
    br.reconcile_cfg(cfg, "main", {"HERMES_LANGFUSE_PUBLIC_KEY": "p"})
    assert cfg["plugins"]["enabled"] == ["x"]
    both = {"HERMES_LANGFUSE_PUBLIC_KEY": "p", "HERMES_LANGFUSE_SECRET_KEY": "s"}
    br.reconcile_cfg(cfg, "main", both)
    assert cfg["plugins"]["enabled"] == ["x", "observability/langfuse"]
    assert br.reconcile_cfg(cfg, "main", both) is False


def test_webapp_follows_its_env_switch_on_main_only():
    url = "https://app.biglobster.top"
    environ = {br.WEBAPP_PUBLIC_URL_ENV: url + "/"}
    main: dict = {}
    assert br.reconcile_cfg(main, "main", environ, profiles_src=Path("/nonexistent")) is True
    assert main["webapp"] == {"enabled": True, "host": "0.0.0.0", "port": 9120, "public_url": url}
    assert br.reconcile_cfg(main, "main", environ, profiles_src=Path("/nonexistent")) is False

    # The served config is valid for the upstream listener: enabled, gated, callback fixed.
    from gateway.webapp_listener import webapp_settings
    settings = webapp_settings(Path("/nonexistent"), document=main)
    assert (settings.enabled, settings.host, settings.port, settings.public_url, settings.reason) == (
        True, "0.0.0.0", 9120, url, None)

    # Unset turns it off and keeps the rest; a config that never had it gains nothing.
    br.reconcile_cfg(main, "main", {}, profiles_src=Path("/nonexistent"))
    assert main["webapp"]["enabled"] is False
    assert br.reconcile_cfg(main, "main", {}, profiles_src=Path("/nonexistent")) is False
    clean: dict = {}
    br.reconcile_cfg(clean, "main", {}, profiles_src=Path("/nonexistent"))
    assert "webapp" not in clean

    # Profiles never serve it: the one gateway's listener belongs to main.
    prof: dict = {}
    br.reconcile_cfg(prof, "biglobster", environ)
    assert "webapp" not in prof


# ── phone-harness: off for cron unless a job names it ──────────────────────────


def test_cron_phone_toolset_is_added_as_known_when_missing():
    cfg: dict = {}
    assert br.ensure_cron_phone_toolset(cfg) is True
    assert cfg["known_plugin_toolsets"] == {"cron": ["phone-harness"]}
    assert "platform_toolsets" not in cfg


def test_cron_phone_toolset_appends_once_and_leaves_other_platforms_alone():
    cfg = {"known_plugin_toolsets": {"cron": ["social"], "telegram": ["phone-harness"]}}
    assert br.ensure_cron_phone_toolset(cfg) is True
    assert cfg["known_plugin_toolsets"] == {
        "cron": ["social", "phone-harness"], "telegram": ["phone-harness"]}
    assert br.ensure_cron_phone_toolset(cfg) is False
    assert cfg["known_plugin_toolsets"]["cron"] == ["social", "phone-harness"]


def test_cron_phone_toolset_already_present_is_unchanged():
    cfg = {"known_plugin_toolsets": {"cron": ["phone-harness", "social"]}}
    assert br.ensure_cron_phone_toolset(cfg) is False
    assert cfg["known_plugin_toolsets"]["cron"] == ["phone-harness", "social"]


def test_reconcile_cfg_scopes_phone_harness_out_of_cron_for_main_and_profiles():
    main: dict = {}
    assert br.reconcile_cfg(main, "main", {}, profiles_src=Path("/nonexistent")) is True
    assert "phone-harness" in main["known_plugin_toolsets"]["cron"]
    assert "phone-harness" not in (main.get("platform_toolsets") or {}).get("cron", [])
    prof: dict = {}
    br.reconcile_cfg(prof, "biglobster", {})
    assert "phone-harness" in prof["known_plugin_toolsets"]["cron"]


def test_models_default_fallback_and_the_auditor_exemption():
    environ = {"HERMES_DEFAULT_MODEL": "def/m", "HERMES_FALLBACK_MODEL": "fb/m"}
    cfg = {"model": "old/m", "fallback_model": {"model": "def/m"}}
    br.reconcile_cfg(cfg, "grow-shop", environ)
    assert cfg["model"] == {"default": "def/m", "provider": "openrouter", "base_url": ""}
    assert cfg["fallback_model"] == {"model": "fb/m", "provider": "openrouter"}

    auditor = {"fallback_model": {"model": "untouched"}}
    br.reconcile_cfg(auditor, "auditor", {**environ, "HERMES_AUDITOR_ORCHESTRATOR_MODEL": "orch/m"})
    assert auditor["model"]["default"] == "orch/m"
    assert auditor["fallback_model"] == {"model": "untouched"}


def test_a_current_config_is_not_rewritten(home):
    _profile(home, "biglobster", cfg={})
    path = home / "profiles" / "biglobster" / "config.yaml"
    br.reconcile_configs(home, {}, profiles_src=home / "none")
    first = path.read_text(encoding="utf-8")
    os.utime(path, (0, 0))
    br.reconcile_configs(home, {}, profiles_src=home / "none")
    assert path.stat().st_mtime == 0 and path.read_text(encoding="utf-8") == first


def test_skill_writes_wait_for_approval_everywhere(home):
    """Owner, 2026-10-23: every skill write is staged for a human, on main and every profile,
    even one that set it off (upstream e3d2e57c9e lets background review patch any skill)."""
    (home / "config.yaml").write_text(yaml.safe_dump({}), encoding="utf-8")
    _profile(home, "grow-shop", cfg={"skills": {"write_approval": False}})
    br.reconcile_configs(home, {}, profiles_src=home / "none")
    assert _cfg(home / "config.yaml")["skills"]["write_approval"] is True
    assert _cfg(home / "profiles" / "grow-shop" / "config.yaml")["skills"]["write_approval"] is True
    from approval import write_approval as wa
    seed = yaml.safe_load((REPO_ROOT / "docker" / "config.yaml").read_text(encoding="utf-8"))
    assert wa._normalize_enabled(seed["skills"]["write_approval"]) is True


def test_triage_never_auto_decomposes(home):
    """Owner, 2026-12-05: a card moved to triage must not be split into other profiles' tasks."""
    (home / "config.yaml").write_text(yaml.safe_dump({"kanban": {"auto_decompose": True}}), encoding="utf-8")
    _profile(home, "biglobster", cfg={})
    br.reconcile_configs(home, {}, profiles_src=home / "none")
    assert _cfg(home / "config.yaml")["kanban"]["auto_decompose"] is False
    assert _cfg(home / "profiles" / "biglobster" / "config.yaml")["kanban"]["auto_decompose"] is False


def test_a_broken_config_warns_and_the_rest_still_reconcile(home, capsys):
    (home / "config.yaml").write_text("- not\n- a mapping\n", encoding="utf-8")
    _profile(home, "biglobster", cfg={})
    br.reconcile_configs(home, {}, profiles_src=home / "none")
    assert "Warning: main config.yaml reconcile failed" in capsys.readouterr().out
    assert _cfg(home / "profiles" / "biglobster" / "config.yaml")["agent"]["max_turns"] == 90


# ── the hook's invocation ──────────────────────────────────────────────────────


def test_runs_as_the_boot_hook_invokes_it(home):
    """`PYTHONPATH=$INSTALL_DIR HERMES_HOME=... $PY -m hermes_cli.fork_ext.boot_reconcile`."""
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    prof = _profile(home, "biglobster", cfg={})
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO_ROOT),
           "HERMES_HOME": str(home), "OPENROUTER_API_KEY": "k"}
    result = subprocess.run([sys.executable, "-m", "hermes_cli.fork_ext.boot_reconcile"],
                            env=env, cwd="/", capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    assert "biglobster: reconciled config.yaml keys" in result.stdout
    assert "OPENROUTER_API_KEY=k\n" in _env(prof / ".env")
    cfg = _cfg(home / "config.yaml")
    assert cfg["agent"]["max_turns"] == 90
    # Stage 3 step 4: multiplex is upstream's default; boot no longer pins it either way.
    assert "multiplex_profiles" not in (cfg.get("gateway") or {})


def test_boot_keeps_an_existing_multiplex_flag(home):
    """Production's config.yaml already carries `multiplex_profiles: true` from the old pin.
    Boot only ever sets keys, so dropping the pin must leave it, not strip it."""
    (home / "config.yaml").write_text("gateway:\n  multiplex_profiles: true\n", encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO_ROOT),
           "HERMES_HOME": str(home), "OPENROUTER_API_KEY": "k"}
    result = subprocess.run([sys.executable, "-m", "hermes_cli.fork_ext.boot_reconcile"],
                            env=env, cwd="/", capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    assert _cfg(home / "config.yaml")["gateway"]["multiplex_profiles"] is True


def test_boot_rewrites_a_retired_explicit_false(home):
    """Upstream rewrites a retired `false` only when no blocker holds
    (``persist_resolved_default`` on a ``retired-opt-out`` decision). With one, the file would
    keep `false` and the gateway would come up standalone. The old pin closed that on every
    boot; boot still does, for `false` only, through the loader's own read of the file."""
    (home / "config.yaml").write_text("gateway:\n  multiplex_profiles: false\n", encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO_ROOT),
           "HERMES_HOME": str(home), "OPENROUTER_API_KEY": "k"}
    result = subprocess.run([sys.executable, "-m", "hermes_cli.fork_ext.boot_reconcile"],
                            env=env, cwd="/", capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    assert "Rewrote retired gateway.multiplex_profiles" in result.stdout
    assert _cfg(home / "config.yaml")["gateway"]["multiplex_profiles"] is True

    from hermes_cli import gateway_multiplex_mode as mode

    assert mode.explicit_multiplex_flag(home) is True  # what the gateway's loader now reads


@pytest.mark.parametrize("cfg, expected, rewrote", [
    ({"gateway": {"multiplex_profiles": False}}, {"gateway": {"multiplex_profiles": True}}, True),
    ({"multiplex_profiles": False}, {"multiplex_profiles": True}, True),  # top-level spelling
    ({"gateway": {"multiplex_profiles": True}}, {"gateway": {"multiplex_profiles": True}}, False),
    ({"gateway": {}}, {"gateway": {}}, False),  # unset stays upstream's to decide
    ({}, {}, False),
])
def test_only_an_explicit_false_is_normalized(cfg, expected, rewrote):
    assert br.normalize_retired_multiplex_false(cfg) is rewrote
    assert cfg == expected


def test_the_hook_calls_the_module():
    hook = (REPO_ROOT / "docker" / "cont-init.d" / "03-biglobster-config").read_text(encoding="utf-8")
    [call] = [line for line in hook.splitlines() if "-m hermes_cli.fork_ext.boot_reconcile" in line]
    # Without either, the import or HERMES_HOME silently fails and §1+§2 degrade to the
    # hook's `|| echo Warning` fallback on every boot.
    assert 'PYTHONPATH="$INSTALL_DIR"' in call
    assert 'HERMES_HOME="$HERMES_HOME"' in call
    assert 'as_hermes "$PY" -m hermes_cli.fork_ext.boot_reconcile' in call
    assert "overrides = {" not in hook and "inject = [" not in hook


# ── stage 3 step 5: one cron job at a time per named profile ───────────────────


@pytest.mark.parametrize("label", ["biglobster", "grow-shop", "auditor", "bl-shoroban"])
def test_every_named_profile_runs_one_cron_job_at_a_time(label):
    cfg = {"cron": {"max_parallel_jobs": 4}}  # forced, like every other override
    assert br.reconcile_cfg(cfg, label, {}) is True
    assert cfg["cron"]["max_parallel_jobs"] == 1


def test_main_keeps_its_unbounded_cron_pool():
    """Main's plain jobs (backups, the incident watcher) were never on the lane;
    pinning them would queue the hourly watcher behind the nightly backup."""
    cfg = {}
    br.reconcile_cfg(cfg, "main", {}, profiles_src=Path("/nonexistent"))
    assert "max_parallel_jobs" not in (cfg.get("cron") or {})


def test_main_trusts_docker_bridge_proxies_for_forwarded_headers(home):
    """Coolify's Traefik reverse proxy reaches hermes:9119 from the Docker bridge ranges,
    never 127.0.0.1. Reconcile dashboard.trusted_proxies on main so uvicorn honours
    X-Forwarded-Proto (Secure/__Host- cookies) and X-Forwarded-For (real client IP)."""
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    _profile(home, "grow-shop", cfg={})
    br.reconcile_configs(home, {}, profiles_src=home / "none")
    assert _cfg(home / "config.yaml")["dashboard"]["trusted_proxies"] == br.DASHBOARD_TRUSTED_PROXIES
    assert "dashboard" not in _cfg(home / "profiles" / "grow-shop" / "config.yaml")
    seed = yaml.safe_load((REPO_ROOT / "docker" / "config.yaml").read_text(encoding="utf-8"))
    assert seed["dashboard"]["trusted_proxies"] == br.DASHBOARD_TRUSTED_PROXIES


def test_plugin_updates_never_auto_apply(home):
    """Owner, 2026-12-21: upstream v1.0.8 defaults plugins.auto_apply on; production keeps it off."""
    (home / "config.yaml").write_text(yaml.safe_dump({"plugins": {"auto_apply": True}}), encoding="utf-8")
    _profile(home, "bl-shoroban", cfg={})
    br.reconcile_configs(home, {}, profiles_src=home / "none")
    assert _cfg(home / "config.yaml")["plugins"]["auto_apply"] is False
    assert _cfg(home / "profiles" / "bl-shoroban" / "config.yaml")["plugins"]["auto_apply"] is False
    from hermes_cli.plugins_cadence import auto_apply_enabled
    assert auto_apply_enabled(lambda section, key: _cfg(home / "config.yaml")[section][key]) is False


def test_agents_never_propose_jobs_on_their_own(home):
    """Owner, 2026-12-28: upstream v1.1 defaults cron.proactive on; production keeps it off."""
    (home / "config.yaml").write_text(yaml.safe_dump({"cron": {"proactive": True}}), encoding="utf-8")
    _profile(home, "bl-shoroban", cfg={})
    br.reconcile_configs(home, {}, profiles_src=home / "none")
    from cron.suggestions import _PROACTIVE_OFF
    for path in (home / "config.yaml", home / "profiles" / "bl-shoroban" / "config.yaml"):
        assert str(_cfg(path)["cron"]["proactive"]).lower() in _PROACTIVE_OFF


def test_boot_puts_the_control_page_in_the_webapp_and_only_rewrites_a_change(home, capsys):
    import re

    placed = home / "desktop-plugins" / br.APP_PAGE_NAME / "plugin.js"
    br.place_app_page(home)
    source = placed.read_text(encoding="utf-8")
    assert source == br.APP_PAGE_SRC.read_text(encoding="utf-8")
    assert f"id: '{br.APP_PAGE_NAME}'" in source and "src: '/control'" in source
    # The Webapp's loader refuses any other import.
    assert set(re.findall(r"from '([^']+)'", source)) <= {"@hermes/plugin-sdk", "react", "react/jsx-runtime"}
    capsys.readouterr()
    br.place_app_page(home)
    assert capsys.readouterr().out == ""
    placed.write_text("old", encoding="utf-8")
    br.place_app_page(home)
    assert placed.read_text(encoding="utf-8") == source


def test_the_kanban_link_of_the_panel_switch_is_the_one_the_webapp_page_opens():
    repo = br.APP_PAGE_SRC.parents[3]
    link = "app.biglobster.top/?abrir=kanban\""
    assert link in (repo / "ops" / "panel-switch.sh").read_text(encoding="utf-8")
    assert "searchParams.get('abrir') === 'kanban'" in br.APP_PAGE_SRC.read_text(encoding="utf-8")


def test_a_control_page_that_cannot_be_placed_does_not_stop_the_boot(home, capsys):
    br.place_app_page(home, home / "missing.js")
    assert "not placed in the Webapp" in capsys.readouterr().out
