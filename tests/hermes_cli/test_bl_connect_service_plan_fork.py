"""«Mi servicio» on a Site Launch site (hermes_cli/bl_connect/service_plan.py).

What Hermes writes into the panel's service_plan key after provisioning. The panel API is faked.
"""

import json

from hermes_cli.bl_connect import chat, domain, service_plan


def test_pack_lists_agents_with_their_names_and_is_annual():
    plan = service_plan.plan_for({"agents": ["site-setup", "maintenance", "gap-hunter", "chat-assistant",
                                             "gap-hunter", "some-new-agent"]})
    assert plan["billing"] == "annual"
    assert plan["website"] is True
    keys = [a["key"] for a in plan["agents"]]
    assert keys == ["maintenance", "gap-hunter", "chat-assistant", "some-new-agent"]
    names = {a["key"]: a["name"] for a in plan["agents"]}
    assert names["gap-hunter"] == "Content Gap Hunter"
    assert names["some-new-agent"] == "Some New Agent"
    assert all(0 < len(a["name"]) <= 80 for a in plan["agents"])


def test_site_launch_alone_names_no_plan():
    plan = service_plan.plan_for({"agents": ["site-setup"]})
    assert plan == {"billing": "", "website": True, "agents": []}


def test_push_writes_the_key_with_the_panel_token(monkeypatch):
    calls = []
    monkeypatch.setattr(chat, "_site_url", lambda rec: rec["site_url"])
    monkeypatch.setattr(chat, "_panel_token", lambda rec, url, pw: ("tok", ""))

    def fake_call(method, url, body=None, headers=None):
        calls.append((method, url, body, headers))
        return 200, {"success": True}

    monkeypatch.setattr(domain, "_json_call", fake_call)
    problem = service_plan.push({"agents": ["maintenance"]},
                                {"profile": "bl-x", "site_url": "https://s.example", "panel_password": "pw"})
    assert problem is None
    method, url, body, headers = calls[0]
    assert (method, url) == ("POST", "https://s.example/api/site/texts")
    assert headers == {"Authorization": "Bearer tok"}
    assert json.loads(body["service_plan"])["agents"][0]["key"] == "maintenance"


def test_push_never_raises(monkeypatch):
    monkeypatch.setattr(chat, "_site_url", lambda rec: (_ for _ in ()).throw(OSError("boom")))
    problem = service_plan.push({"agents": []}, {"profile": "bl-x", "site_url": "https://s.example"})
    assert problem and "boom" in problem
    assert service_plan.push({}, {}) == "no profile or site in the provisioning result"
