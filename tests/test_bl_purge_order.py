"""scripts/bl_purge_order.py: a test order's records go, everyone else's stay, the instance is retired."""

import importlib.util
import json
from pathlib import Path

import pytest

from hermes_cli import bl_site_ops

_SPEC = importlib.util.spec_from_file_location("bl_purge_order", Path(__file__).parent.parent / "scripts" / "bl_purge_order.py")
purge = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(purge)

SITE, OTHER = "https://s-abc123.sites.biglobster.top", "https://s-zzz999.sites.biglobster.top"


def _write(home: Path, name: str, data) -> None:
    (home / name).write_text(json.dumps(data), encoding="utf-8")


def _read(home: Path, name: str):
    return json.loads((home / name).read_text(encoding="utf-8"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(purge.os, "geteuid", lambda: 1000)
    _write(tmp_path, "bl_rental_orders.json", {
        "t-1": {"status": "provisioned", "result": {"profile": "bl-test", "site_url": SITE}},
        "real": {"status": "provisioned", "result": {"profile": "bl-real", "site_url": OTHER}}})
    _write(tmp_path, "bl_order_notices.json", {"orders": {"t-1": {}, "real": {}}, "once": {"t-1": ["x"]}})
    _write(tmp_path, "bl_chat_setup.json", {"chats": {"t-1": {"account_id": 7}, "real": {"account_id": 8}}})
    _write(tmp_path, "bl_voice_setup.json", {"voices": {"t-1": {"account_id": 9, "workflow_id": 3}}})
    _write(tmp_path, "bl_connect_sessions.json", {"s1": {"created": 9e12, "order": {"order_id": "t-1"}},
                                                  "s2": {"created": 9e12, "order": {"order_id": "real"}}})
    _write(tmp_path, "bl_chat_registry.json", {"entries": {"7": {"profile": "bl-test", "entry": {}},
                                                           "8": {"profile": "bl-real", "entry": {}}}})
    _write(tmp_path, "bl_site_instances.json", {"instances": [
        {"site_url": SITE, "status": "claimed", "order_id": "t-1", "coolify_uuid": "uuid1"},
        {"site_url": OTHER, "status": "claimed", "order_id": "real"}]})
    (tmp_path / "tenant_profiles").write_text("bl-real\nbl-test\n", encoding="utf-8")
    (tmp_path / "bl-site-backups" / "bl-test").mkdir(parents=True)
    return tmp_path


def test_dry_run_changes_nothing_and_lists_the_manual_steps(home, capsys):
    before = {p.name: p.read_bytes() for p in home.iterdir() if p.is_file()}
    assert purge.main(["--order-id", "t-1"]) == 0
    out = capsys.readouterr().out
    assert f"delete the Coolify app of {SITE}" in out and "Chatwoot: delete account 7" in out
    assert "Chatwoot: delete account 9" in out and "Dograh: delete workflow 3" in out
    assert {p.name: p.read_bytes() for p in home.iterdir() if p.is_file()} == before


def test_apply_removes_only_the_test_order(home):
    assert purge.main(["--order-id", "t-1", "--apply"]) == 0
    assert list(_read(home, "bl_rental_orders.json")) == ["real"]
    assert _read(home, "bl_order_notices.json") == {"orders": {"real": {}}, "once": {}}
    assert list(_read(home, "bl_chat_setup.json")["chats"]) == ["real"]
    assert _read(home, "bl_voice_setup.json")["voices"] == {}
    assert list(_read(home, "bl_connect_sessions.json")) == ["s2"]
    assert list(_read(home, "bl_chat_registry.json")["entries"]) == ["8"]
    test, real = _read(home, "bl_site_instances.json")["instances"]
    assert test["status"] == "retired" and test["delete_app"] is True and "order_id" not in test and real["status"] == "claimed"
    assert (home / "tenant_profiles").read_text(encoding="utf-8") == "bl-real\n"
    assert not (home / "bl-site-backups" / "bl-test").exists()


@pytest.mark.parametrize("record", [{"result": {"profile": "default", "site_url": SITE}},
                                    {"result": {"profile": "bl-x", "site_url": bl_site_ops.REFERENCE_URL}}])
def test_refuses_what_is_not_a_rental_test(home, record):
    _write(home, "bl_rental_orders.json", {"t-2": record})
    with pytest.raises(SystemExit):
        purge.main(["--order-id", "t-2"])


def test_a_customers_daily_figures_go_and_everyone_elses_stay(home):
    for folder in ("project-metrics", "project-metrics/chats"):
        (home / folder).mkdir()
        for url in (SITE, OTHER, "https://biglobster.top"):
            (home / folder / f"{url.removeprefix('https://')}.json").write_text("{}", encoding="utf-8")
    assert purge.main(["--order-id", "t-1", "--apply"]) == 0
    left = {p.name for p in (home / "project-metrics").rglob("*.json")}
    assert left == {f"{OTHER.removeprefix('https://')}.json", "biglobster.top.json"}
