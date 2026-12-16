"""scripts/onboard-profile.sh refuses a rented tenant (2026-12-16).

Rentals are provisioned by scripts/provision_bl_client.py. Run on one, this
script's step 3 wrote BigLobster's GitHub PAT into the tenant's home, step 7
copied the PAT and the /api/delegate secret into its .env, and step 6 rewrote
its SOUL.md. Executed for real, unprivileged, with a stand-in venv.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "onboard-profile.sh"


def _run(tmp_path: Path, profile: str, env_text: str, answers: str, registry: str = ""):
    if not shutil.which("sh"):
        pytest.skip("needs sh")
    install = tmp_path / "install"
    py = install / ".venv" / "bin" / "python3"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    py.chmod(0o755)
    script = tmp_path / "onboard.sh"
    script.write_text(SCRIPT.read_text(encoding="utf-8").replace(
        'INSTALL_DIR="/opt/hermes"', f'INSTALL_DIR="{install}"', 1), encoding="utf-8")
    home = tmp_path / "data"
    prof = home / "profiles" / profile
    prof.mkdir(parents=True, exist_ok=True)
    (prof / ".env").write_text(env_text, encoding="utf-8")
    if registry:
        (home / "tenant_profiles").write_text(registry, encoding="utf-8")
    proc = subprocess.run(["sh", str(script)], input=answers, capture_output=True, text=True,
                          timeout=30, check=False, env={"PATH": os.environ["PATH"], "HERMES_HOME": str(home)})
    return proc, prof


def test_a_rented_tenant_is_refused_before_anything_is_written(tmp_path) -> None:
    proc, prof = _run(tmp_path, "bl-client", "BL_SITE_URL=https://client.example\n", "bl-client\n")
    assert proc.returncode == 1
    assert "rented tenant" in proc.stderr and "provision_bl_client.py" in proc.stderr
    assert sorted(p.name for p in prof.iterdir()) == [".env"]
    assert (prof / ".env").read_text(encoding="utf-8") == "BL_SITE_URL=https://client.example\n"


def test_a_tenant_that_dropped_its_marker_is_still_refused(tmp_path) -> None:
    """A tenant can edit its own .env; the sandbox's registry, outside every home, cannot."""
    proc, prof = _run(tmp_path, "bl-client", "OPENROUTER_API_KEY=sk-or-CLIENT\n", "bl-client\n",
                      registry="bl-other\nbl-client\n")
    assert proc.returncode == 1 and "rented tenant" in proc.stderr
    assert sorted(p.name for p in prof.iterdir()) == [".env"]


def test_our_own_existing_profile_still_reaches_the_overwrite_prompt(tmp_path) -> None:
    proc, _ = _run(tmp_path, "finview", "A=1\n", "finview\nn\n", registry="bl-finview\n")
    assert proc.returncode == 0
    assert "Profile already exists" in proc.stderr and "Aborted." in proc.stdout


@pytest.mark.parametrize("typed", ["./bl-client", "bl-client/", "-bl-client", "BL-CLIENT"])
def test_a_name_that_is_not_a_profile_id_is_refused(tmp_path, typed) -> None:
    """The registry is matched exactly, so another spelling of the same folder must not pass."""
    proc, prof = _run(tmp_path, "bl-client", "A=1\n", typed + "\n", registry="bl-client\n")
    assert proc.returncode == 1 and "invalid profile name" in proc.stderr
    assert sorted(p.name for p in prof.iterdir()) == [".env"]


def test_an_unreadable_registry_stops_the_script(tmp_path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads any file")
    registry = tmp_path / "data" / "tenant_profiles"
    registry.parent.mkdir(parents=True)
    registry.write_text("bl-other\n", encoding="utf-8")
    registry.chmod(0)
    try:
        proc, _ = _run(tmp_path, "finview", "A=1\n", "finview\nn\n")
    finally:
        registry.chmod(0o600)
    assert proc.returncode == 1 and "cannot read" in proc.stderr
