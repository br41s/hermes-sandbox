"""ops/panel-switch.sh: hermes.biglobster.top moves to the gateway and back, or stays where it was."""

import os
import re
import subprocess
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS

SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "panel-switch.sh"
GOOD = {
    "app.biglobster.top/api/status": "200 ",
    "hermes.biglobster.top/api/status": "200 ",
    "hermes.biglobster.top/conectar": "403 ",
    "hermes.biglobster.top/api/bl/chat/registry": "401 ",
    "hermes.biglobster.top/control": "302 https://app.biglobster.top/control",
    "hermes.biglobster.top/kanban": "302 https://app.biglobster.top/?abrir=kanban",
}


@pytest.fixture
def server(tmp_path):
    """The server's two folders, and a curl that gives the answers in ``answers``."""
    traefik, data, bin_dir = (tmp_path / name for name in ("traefik", "data", "bin"))
    for folder in (traefik, data, bin_dir):
        folder.mkdir()

    def run(action, answers=GOOD):
        cases = "".join(f"  https://{url}) printf '%s' '{answer}' ;;\n" for url, answer in answers.items())
        curl = bin_dir / "curl"
        curl.write_text(f'#!/bin/sh\nfor url; do :; done\ncase "$url" in\n{cases}  *) exit 7 ;;\nesac\n', encoding="utf-8")
        curl.chmod(0o755)
        done = subprocess.run(["bash", "-s", action], input=SCRIPT.read_text(encoding="utf-8"), text=True, capture_output=True, check=False,
                              env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "TRAEFIK_DIR": str(traefik),
                                   "HERMES_DATA_DIR": str(data), "WAIT_SECONDS": "0"})
        return done, sorted(p.name for folder in (traefik, data) for p in folder.iterdir())
    run.traefik = traefik
    return run


def test_on_moves_the_address_and_off_brings_it_back(server):
    done, files = server("on")
    assert done.returncode == 0, done.stdout + done.stderr
    assert files == ["hermes-panel.yaml", "panel-on-gateway"]
    assert server("check")[0].returncode == 0
    done, files = server("off")
    assert done.returncode == 0 and files == []


@pytest.mark.parametrize("url, wrong", [
    ("hermes.biglobster.top/conectar", "502 "),
    ("hermes.biglobster.top/control", "302 https://hermes.biglobster.top/login?next=%2Fcontrol"),  # still the dashboard
])
def test_a_wrong_answer_undoes_the_move(server, url, wrong):
    done, files = server("on", {**GOOD, url: wrong})
    assert done.returncode == 1 and files == []
    assert "FAIL" in done.stdout and "Undone" in done.stderr


def test_nothing_changes_while_the_gateway_is_not_serving(server):
    done, files = server("on", {**GOOD, "app.biglobster.top/api/status": "502 "})
    assert done.returncode == 1 and files == []


def test_every_public_route_of_ours_stays_on_the_address_and_no_owner_page_does(server):
    server("on")
    http = YAML(typ="safe").load((server.traefik / "hermes-panel.yaml").read_text(encoding="utf-8"))["http"]
    public, owner = http["routers"]["hermes-panel-public"], http["routers"]["hermes-panel-owner"]
    exact = re.findall(r"\bPath\(`([^`]+)`\)", public["rule"])
    prefixes = re.findall(r"\bPathPrefix\(`([^`]+)`\)", public["rule"])

    def kept(path):
        return path in exact or any(path.startswith(p) for p in prefixes)

    ours = [p for p in PUBLIC_API_PATHS if p.startswith(("/conectar", "/api/bl/"))]
    assert len(ours) > 15 and all(map(kept, ours)), [p for p in ours if not kept(p)]
    assert not any(map(kept, ("/control", "/control/ajustes", "/estado", "/reglas", "/bajas", "/", "/login", "/api/config")))
    assert public["priority"] > owner["priority"]
