"""Contract test: every boot puts each profile's images on the OpenRouter plugin, model from env.

A rented client pays for its own images, only through its own OpenRouter key; FAL is dropped
for rentals (Brais, 2026-12-16). So the boot forces ``image_gen.provider: openrouter`` on main
and on every profile, rented or not, and writes no image model anywhere: the plugin reads the
service env's ``OPENROUTER_IMAGE_MODEL`` before any config key, inside a tenant's secret scope
too (``tests/plugins/image_gen/test_openrouter_tenant_key_fork.py``), so a per-profile
``image_gen.model`` / ``image_gen.openrouter.model`` is dead config. Boot drops both: until
2026-12-16 it wrote the curated OpenRouter model into every profile, five profiles still carried
``x-ai/grok-imagine-image-quality``, and ``bl-shoroban`` carried a FAL model as
``image_gen.model``.

History, for whoever finds an old FAL tenant: on 2026-09-15 the override rerouted
``bl-shoroban`` off its own FAL key onto ours (issue #174 in a second guise), and the fix kept
FAL tenants on FAL (``byok_images``). That exception is gone; the billing rule it protected is
now held by the plugin itself, which signs with the tenant scope's key and never the launch
key. A tenant's ``FAL_KEY`` line in ``.env`` is left alone: boot does not touch it.
"""
from __future__ import annotations

from pathlib import Path

import hermes_yaml as yaml

from hermes_cli.fork_ext import boot_reconcile as br

FAL_MODEL = "fal-ai/bytedance/seedream/v4/text-to-image"
STALE_PIN = "x-ai/grok-imagine-image-quality"


def _replay(cfg: dict, label: str = "bl-shoroban", is_rented: bool = True) -> bool:
    return br.reconcile_cfg(cfg, label, {}, is_rented=is_rented, served=None)


def test_every_profile_is_forced_onto_the_openrouter_image_plugin() -> None:
    assert br.OVERRIDES[("image_gen", "provider")] == "openrouter"


def test_a_tenants_fal_image_model_is_dropped() -> None:
    """The bl-shoroban case: its config still names a FAL model, which no rental has a path to."""
    cfg = {"image_gen": {"model": FAL_MODEL}, "model": {"default": "deepseek/deepseek-v4.1-flash"}}
    assert _replay(cfg) is True
    assert cfg["image_gen"] == {"provider": "openrouter"}
    assert cfg["model"]["default"] == "deepseek/deepseek-v4.1-flash"


def test_a_per_profile_openrouter_image_model_is_dropped_everywhere() -> None:
    for label, rented in (("main", False), ("biglobster", False), ("bl-shoroban", True)):
        cfg = {"image_gen": {"provider": "openrouter", "openrouter": {"model": STALE_PIN}}}
        assert _replay(cfg, label, rented) is True, label
        assert cfg["image_gen"] == {"provider": "openrouter"}, label


def test_no_image_model_is_written_into_a_fresh_profile() -> None:
    cfg: dict = {}
    assert _replay(cfg) is True
    assert cfg["image_gen"] == {"provider": "openrouter"}


def test_a_reconciled_profile_is_left_alone_on_the_next_boot() -> None:
    # A needless save churns the volume on every restart.
    cfg = {"image_gen": {"model": FAL_MODEL, "openrouter": {"model": STALE_PIN}}}
    _replay(cfg)
    assert _replay(cfg) is False


def test_other_image_gen_keys_survive() -> None:
    cfg = {"image_gen": {"provider": "fal", "size": "1024x1024",
                         "openrouter": {"model": STALE_PIN, "timeout": 90}}}
    _replay(cfg)
    assert cfg["image_gen"] == {"provider": "openrouter", "size": "1024x1024", "openrouter": {"timeout": 90}}


def _volume(tmp_path: Path, envs: dict[str, str]) -> Path:
    home = tmp_path / "data"
    for name, env in envs.items():
        prof = home / "profiles" / name
        prof.mkdir(parents=True)
        (prof / "SOUL.md").write_text("soul", encoding="utf-8")
        (prof / ".env").write_text(env, encoding="utf-8")
        (prof / "config.yaml").write_text(
            yaml.safe_dump({"image_gen": {"model": FAL_MODEL, "openrouter": {"model": STALE_PIN}}}),
            encoding="utf-8")
    return home


def test_a_fal_key_changes_nothing_and_stays_in_the_env(tmp_path) -> None:
    envs = {
        "rental-fal": "BL_SITE_URL=https://a\nFAL_KEY=fk\n",
        "rental-empty-fal": "BL_SITE_URL=https://b\nFAL_KEY=\n",
        "rental-no-fal": "BL_SITE_URL=https://c\n",
        "own-with-fal": "FAL_KEY=fk\n",
    }
    home = _volume(tmp_path, envs)
    br.reconcile_configs(home, {}, profiles_src=tmp_path / "none", served=set())

    for name, env in envs.items():
        prof = home / "profiles" / name
        assert yaml.safe_load((prof / "config.yaml").read_text())["image_gen"] == {"provider": "openrouter"}, name
        assert (prof / ".env").read_text() == env, name
