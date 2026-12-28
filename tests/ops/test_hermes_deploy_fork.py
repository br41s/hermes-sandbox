"""The host program behind ``/control/desplegar``, against a fake server: what it stops, starts and refuses."""
import importlib.util
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_control_deploy as page
from hermes_cli import bl_control_pages

SPEC = importlib.util.spec_from_file_location("hermes_deploy", Path(__file__).parents[2] / "ops" / "hermes-deploy.py")
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)

OLD, NEW, OLDER = "a" * 40, "b" * 40, "c" * 40
SAME = {"sec-fetch-site": "same-origin"}


class Server:
    """Docker, Coolify, GitHub and Telegram as far as the program sees them. Its clock only moves by sleeping."""

    def __init__(self):
        self.now = time.time()
        self.up, self.tag = OLD[:9], OLD[:9]
        self.broken, self.queue, self.jobs = set(), [], []
        self.calls, self.told, self.models = [], [], ""
        self.lost_reply = self.dies_at_start = False

    def sleep(self, seconds):
        self.now += seconds

    def coolify(self, method, path, body=None):
        self.calls.append((method, path.rsplit("/", 1)[-1], self.up))
        if path == "/deployments":
            return [self.queue.pop()] if self.queue else []
        if path.endswith("/stop"):
            self.up = ""
        elif path.endswith("/start"):
            if self.dies_at_start:
                raise KeyboardInterrupt
            assert not self.up, "two containers on one bot token"
            self.up = "" if self.tag in self.broken else self.tag
            if self.lost_reply:
                raise OSError("timed out")
            return {"deployment_uuid": "x"}
        elif method == "PATCH" and "docker_registry_image_tag" in body:
            assert not self.up, "the tag moved under a running container"
            self.tag = body["docker_registry_image_tag"].removeprefix("sha-")
        elif method == "PATCH":
            self.calls[-1] += (body["key"],)
        return {}

    def inside(self, *command, timeout=60):
        if not self.up:
            return None
        text = " ".join(command)
        if "hermes_build_sha" in text:
            return self.up + "\n"
        if "executions" in text:
            return "\n".join([*(self.jobs.pop() if self.jobs else []), "__in_flight_check_ok__"])
        if "gateway_state" in text:
            stamp = deploy.datetime.fromtimestamp(self.now, tz=deploy.datetime.now().astimezone().tzinfo).isoformat()
            return json.dumps({"platforms": {"telegram": {"state": "connected", "updated_at": stamp}}})
        return self.models if "queue-env" in text else "value"

    def compare(self, old, new):
        line = [OLDER, OLD, NEW]
        full = {**{s[:9]: s for s in line}, **{s: s for s in line}, "main": NEW}
        if old not in full or new not in full:
            return {"status": "diverged"}
        steps = line.index(full[new]) - line.index(full[old])
        return {"status": "ahead" if steps > 0 else "identical" if not steps else "behind", "total_commits": steps,
                "commits": [{"commit": {"message": "fix: <b>uno</b>\n\ndetalle"}}]}


@pytest.fixture
def server(tmp_path, monkeypatch):
    fake = Server()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    for name, value in {"DATA": str(tmp_path / "data"), "STATE": str(tmp_path / "root" / "state.json"), "LOCK": str(tmp_path / "lock"),
                        "SITES_LOCK": str(tmp_path / "sites"), "HERMES_UID": os.getuid(), "coolify": fake.coolify, "inside": fake.inside,
                        "containers": lambda: ["hermes"] if fake.up else [], "compare": fake.compare, "main_commit": lambda: NEW,
                        "published": lambda short: True, "tell": lambda token, text: fake.told.append(text)}.items():
        monkeypatch.setattr(deploy, name, value)
    monkeypatch.setattr(deploy.os, "chown", lambda *a, **k: None)
    monkeypatch.setattr(deploy.os, "fchown", lambda *a, **k: None)
    monkeypatch.setattr(deploy.time, "sleep", fake.sleep)
    monkeypatch.setattr(deploy.time, "time", lambda: fake.now)
    monkeypatch.setattr(deploy.sys, "argv", ["hermes-deploy.py"])
    monkeypatch.setattr(deploy.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    return fake


def ask(server, tmp_path, action="deploy", sha=NEW, **more):
    folder = tmp_path / "data" / "deploy"
    folder.mkdir(exist_ok=True)
    (folder / "request.json").write_text(json.dumps(
        {"id": os.urandom(16).hex(), "action": action, "sha": sha, "at": server.now, **more}), encoding="utf-8")


def status(tmp_path):
    return json.loads((tmp_path / "data" / "deploy" / "status.json").read_text(encoding="utf-8"))


def steps(server):
    return [c[1] for c in server.calls if c[0] != "GET"]


def test_the_button_deploys_what_the_owner_saw_and_can_be_undone(server, tmp_path):
    app = FastAPI()
    app.include_router(bl_control_pages.router)
    client = TestClient(app, follow_redirects=False)
    assert "no contesta" in client.get(page.PATH).text
    deploy.main()
    shown = client.get(page.PATH).text
    assert "fix: &lt;b&gt;uno&lt;/b&gt;" in shown and ">Desplegar</button>" in shown and "Volver a la anterior" not in shown
    form = {"que": "deploy", "version": NEW}
    assert "Sí, desplegar" in client.post(page.CONFIRM, data=form, headers=SAME).text
    assert not (tmp_path / "data/deploy/request.json").exists()  # asking changes nothing
    assert client.post(page.SEND, data=form, headers=SAME).status_code == 303
    server.now += 1
    assert "Petición enviada" in client.get(page.PATH).text
    assert client.post(page.SEND, data=form, headers=SAME).status_code == 409  # not twice
    deploy.main()
    assert server.up == NEW[:9] and steps(server) == ["stop", deploy.APP, "start"]
    done = client.get(page.PATH).text
    assert "Telegram estuvo" in done and "No hay nada nuevo" in done and "Volver a la anterior" in done
    assert len(server.told) == 2
    deploy.main()
    assert steps(server) == ["stop", deploy.APP, "start"]  # a request is used once
    assert client.post(page.SEND, data={"que": "back", "version": OLD[:9]}, headers=SAME).status_code == 303
    deploy.main()
    assert server.up == OLD[:9]


@pytest.mark.parametrize("headers", [{}, {"sec-fetch-site": "cross-site"}])
def test_another_site_cannot_press_the_button(server, tmp_path, headers):
    deploy.main()
    app = FastAPI()
    app.include_router(page.router)
    assert TestClient(app).post(page.SEND, data={"que": "deploy", "version": NEW}, headers=headers).status_code == 403
    assert not (tmp_path / "data/deploy/request.json").exists()


@pytest.mark.parametrize("change", [
    {"sha": OLDER}, {"sha": OLD}, {"sha": "d" * 40}, {"sha": "main"}, {"sha": None}, {"action": "rm"},
    {"action": "back", "sha": OLDER[:9]}, {"action": "back", "sha": ""}])
def test_a_forged_request_stops_nothing(server, tmp_path, change):
    deploy.main()
    ask(server, tmp_path, **change)
    deploy.main()
    assert server.up == OLD[:9] and not steps(server) and not status(tmp_path)["last"]["ok"]


@pytest.mark.parametrize("change", [{"at": 0}, {"at": "x"}, {"id": "../x"}, {"id": None}])
def test_an_old_or_malformed_request_is_ignored(server, tmp_path, change):
    ask(server, tmp_path, **change)
    deploy.main()
    assert not steps(server) and not server.told


def test_an_unpublished_image_and_the_daily_limit_stop_nothing(server, tmp_path, monkeypatch):
    monkeypatch.setattr(deploy, "published", lambda short: False)
    ask(server, tmp_path)
    deploy.main()
    assert "publicada" in status(tmp_path)["last"]["words"]
    monkeypatch.setattr(deploy, "published", lambda short: True)
    deploy.save_state({**deploy.load_state(), "restarts": [server.now] * deploy.MAX_A_DAY})
    ask(server, tmp_path)
    deploy.main()
    assert "máximo" in status(tmp_path)["last"]["words"] and not steps(server)


def test_hermes_stays_up_while_agents_or_coolify_are_busy(server, tmp_path):
    server.jobs, server.queue = [["job1", "job2"], ["job1"]], ["another site", "another site"]
    ask(server, tmp_path)
    deploy.main()
    assert all(up for method, path, up, *_ in server.calls if path == "deployments")
    assert not server.queue and not server.jobs and server.up == NEW[:9]


def test_it_gives_up_without_stopping_when_the_wait_never_ends(server, tmp_path):
    server.jobs = [["job1"]] * 500
    ask(server, tmp_path)
    deploy.main()
    assert server.up == OLD[:9] and not steps(server) and "No he parado Hermes" in status(tmp_path)["last"]["words"]
    ask(server, tmp_path, cut=True)
    deploy.main()
    assert server.up == NEW[:9]


def test_only_model_names_are_set_and_only_while_stopped(server, tmp_path):
    server.models = "HERMES_DEFAULT_MODEL=deepseek/x-1\nTELEGRAM_ALLOWED_USERS=1\nHERMES_DEFAULT_MODEL=x; rm\n"
    ask(server, tmp_path)
    deploy.main()
    assert [c for c in server.calls if c[1] == "envs"] == [("PATCH", "envs", "", "HERMES_DEFAULT_MODEL")]


def test_a_version_that_does_not_start_is_taken_back(server, tmp_path):
    server.broken = {NEW[:9]}
    ask(server, tmp_path)
    deploy.main()
    last = status(tmp_path)["last"]
    assert server.up == OLD[:9] and not last["ok"] and "He vuelto a poner" in last["words"] and "stopped_for" not in deploy.load_state()


def test_a_lost_answer_to_the_start_never_starts_twice(server, tmp_path):
    server.lost_reply = True
    ask(server, tmp_path)
    deploy.main()
    assert server.up == NEW[:9] and steps(server).count("start") == 1


def test_a_run_killed_with_hermes_stopped_is_finished_by_the_next(server, tmp_path):
    server.dies_at_start = True
    ask(server, tmp_path)
    with pytest.raises(KeyboardInterrupt):
        deploy.main()
    assert not server.up
    server.dies_at_start = False
    deploy.main()
    assert server.up == NEW[:9] and "Hermes está en marcha" in server.told[-1]
    count = len(steps(server))
    deploy.main()
    assert len(steps(server)) == count


def test_a_stop_that_does_nothing_leaves_hermes_and_says_so(server, tmp_path, monkeypatch):
    real = server.coolify
    monkeypatch.setattr(deploy, "coolify", lambda m, p, b=None: {} if p.endswith("/stop") else real(m, p, b))
    ask(server, tmp_path)
    deploy.main()
    assert server.up == OLD[:9] and "start" not in steps(server) and "sigue" in status(tmp_path)["last"]["words"]
    deploy.main()
    assert "stopped_for" not in deploy.load_state()


def test_links_planted_in_the_volume_are_not_followed(server, tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (tmp_path / "data" / "deploy").symlink_to(victim)
    deploy.main()
    assert not list(victim.iterdir())
    (tmp_path / "data" / "deploy").unlink()
    folder = tmp_path / "data" / "deploy"
    folder.mkdir()
    (victim / "file").write_text("mine", encoding="utf-8")
    (folder / "status.json").symlink_to(victim / "file")
    (folder / "request.json").symlink_to(victim / "file")
    deploy.main()
    assert (victim / "file").read_text(encoding="utf-8") == "mine" and not (folder / "status.json").is_symlink()


def test_the_bot_token_never_reaches_the_log(monkeypatch, capsys):
    def refuse(url, *a, **k):
        raise deploy.urllib.error.URLError(f"cannot reach {url}")
    monkeypatch.setattr(deploy.urllib.request, "urlopen", refuse)
    deploy.tell(("123:secret", "1", "2"), "hola")
    assert "secret" not in capsys.readouterr().out


def test_both_ways_to_deploy_agree_on_app_image_and_models():
    script = (Path(__file__).parents[2] / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    assert f'APP_UUID="{deploy.APP}"' in script and f'IMAGE="{deploy.IMAGE}"' in script
    assert deploy.MODEL_RE.pattern.split(")=")[0] in script.replace("\n", "")


def test_the_notice_reaches_the_owners_group_whatever_hermes_says(monkeypatch):
    """The container's env has no chat, and an agent can edit the .env that does."""
    sent = []
    monkeypatch.setattr(deploy, "inside", lambda *command, **_: "123:abc\n" if command[-1] == "TELEGRAM_BOT_TOKEN" else None)
    monkeypatch.setattr(deploy.urllib.request, "urlopen",
                        lambda url, data, timeout: sent.append((url, deploy.urllib.parse.parse_qs(data.decode()))) or SimpleNamespace(close=lambda: None))
    deploy.tell(deploy.telegram_token(), "Hola")
    assert sent == [("https://api.telegram.org/bot123:abc/sendMessage",
                     {"chat_id": [deploy.CHAT], "text": ["Hola"]})]
