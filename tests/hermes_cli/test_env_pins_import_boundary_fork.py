"""The `.env` pinning helpers live in ``env_pins.py``; boot_reconcile re-exports them.

They moved out so ``process_env_scope`` (reached from ``agent/secret_scope.py``, so from every
test) and ``scripts/provision_bl_client.py`` (reached from the web server) no longer import
boot_reconcile: CI selects tests by import graph (``scripts/ci/select_tests.py``), and either
edge made every boot_reconcile change run the whole suite.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_boot_reconcile_reexports_the_env_pins_contract():
    from hermes_cli.fork_ext import boot_reconcile, env_pins

    for name in ("INJECT", "TENANT_EXCLUDE", "RENTAL_LANGFUSE_SOURCE", "RENTAL_PASSTHROUGH",
                 "sync_env_file", "is_rented_tenant", "rental_langfuse_pin", "pin_rental_passthrough"):
        assert getattr(boot_reconcile, name) is getattr(env_pins, name), name


def test_boot_reconcile_reexports_the_config_pins_contract():
    from hermes_cli.fork_ext import boot_reconcile, config_pins

    for name in ("OVERRIDES", "PROFILE_OVERRIDES", "PIN_IF_MISSING", "CURATED_OPENROUTER_IMAGE_MODEL",
                 "has_own_fal_key", "reconcile_profile_cfg"):
        assert getattr(boot_reconcile, name) is getattr(config_pins, name), name


def test_rental_env_sync_and_scope_check_never_load_boot_reconcile(tmp_path):
    # Run in a fresh interpreter: another test may already have imported boot_reconcile here.
    home = tmp_path / "home"
    env_path = home / "profiles" / "bl-client" / ".env"
    env_path.parent.mkdir(parents=True)
    env_path.write_text("BL_SITE_URL=https://client.example\n", encoding="utf-8")
    probe = (
        "import sys\n"
        "from pathlib import Path\n"
        "from scripts.provision_bl_client import _sync_rental_env_now, _write_config\n"
        "from hermes_cli.fork_ext.process_env_scope import _satellite_losses\n"
        f"env = Path({str(env_path)!r})\n"
        "_sync_rental_env_now(env, {'OPENROUTER_API_KEY': 'ours', 'HERMES_CALLBACK_URL': 'u'})\n"
        "_write_config(env.parent, 'm', environ={})\n"
        "_satellite_losses(env.parent)\n"
        "print('hermes_cli.fork_ext.boot_reconcile' in sys.modules)\n"
    )
    out = subprocess.run([sys.executable, "-c", probe], cwd=REPO_ROOT, capture_output=True, text=True,
                         check=False, timeout=120, env={"PATH": "/usr/bin:/bin", "HERMES_HOME": str(home)})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "False", (
        "provision_bl_client / process_env_scope loaded boot_reconcile again: a change to "
        "boot_reconcile would run the full CI suite; import the helpers from env_pins")
    written = env_path.read_text(encoding="utf-8")
    assert "HERMES_CALLBACK_URL=u" in written
    assert "OPENROUTER_API_KEY=ours" not in written  # TENANT_EXCLUDE still applies
