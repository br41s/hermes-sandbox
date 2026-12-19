"""``/api/bl/knowledge``: the Chat Assistant's knowledge served by Hermes for non-bl-site sites.

What these pin, in order of blast radius:

1. Auth: the per-client Bearer token is the only boundary of a public route. An unknown
   client, a client without a token, a short token and a wrong token all get the same 401, and
   nothing is read from the customer's site before the token matches.
2. The route is reachable without a dashboard session (public path), and only those two paths.
3. Cache: one build per TTL, rebuilt after it; a failed rebuild serves the last good payload;
   with none the bot gets 502 and escalates. A reconnected site does not get the old payload.
4. ETag: over the content, sent as a header, 304 on ``If-None-Match``.
5. Logs carry no site content.
"""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from hermes_cli.bl_knowledge import routes, service as svc
from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS
from tests.tools.test_site_adapters_knowledge_wordpress_fork import ENV, SITE, blog_site, shop_site

TOKEN = "k" * 40
CLIENT = "bl-tienda"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def world(monkeypatch):
    """A service whose only profile is ``bl-tienda`` on a fake WordPress shop."""
    state = {"envs": {CLIENT: {**ENV, svc.TOKEN_ENV: TOKEN}}, "fake": shop_site(), "clock": Clock(), "rules": {}}

    def transport(*args):
        return state["fake"](*args)

    service = svc.KnowledgeService(env_for=lambda name: state["envs"].get(name), transport=transport,
                                   clock=state["clock"], rules_for=lambda name: state.get("rules", {}).get(name))
    monkeypatch.setattr(routes, "service", service)
    app = FastAPI()
    app.include_router(routes.router)
    state["http"] = TestClient(app)
    return state


def get(world, path="/api/bl/knowledge", token=TOKEN, client=CLIENT, **params):
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return world["http"].get(path, params={"client": client, **params}, headers=headers)


# ── 1. Auth ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("client,token", [
    ("nadie", TOKEN),            # no such profile
    (CLIENT, "x" * 40),          # wrong token
    (CLIENT, None),              # no header
    (CLIENT, ""),                # empty bearer
    ("", TOKEN),                 # no client
])
def test_every_auth_failure_is_the_same_401_and_reads_nothing(world, client, token):
    answer = get(world, client=client, token=token)
    assert answer.status_code == 401 and answer.json() == {"error": "unauthorized"}
    assert world["fake"].calls == []


def test_a_profile_without_a_token_or_with_a_short_one_is_closed(world):
    world["envs"][CLIENT] = dict(ENV)
    assert get(world, token="").status_code == 401
    world["envs"][CLIENT] = {**ENV, svc.TOKEN_ENV: "short"}
    assert get(world, token="short").status_code == 401
    assert world["fake"].calls == []


def test_basic_auth_is_not_a_bearer(world):
    answer = world["http"].get("/api/bl/knowledge", params={"client": CLIENT},
                               headers={"Authorization": f"Basic {TOKEN}"})
    assert answer.status_code == 401


def test_the_search_is_behind_the_same_token(world):
    assert get(world, "/api/bl/knowledge/search", token="x" * 40, q="pluma").status_code == 401
    assert world["fake"].calls == []


def test_a_bl_site_profile_is_told_to_read_its_own_site(world):
    world["envs"][CLIENT] = {"BL_SITE_URL": "https://shoroban.example", svc.TOKEN_ENV: TOKEN}
    answer = get(world)
    assert answer.status_code == 409 and answer.json() == {"error": "unsupported_platform"}


def test_missing_wordpress_credentials_are_a_409(world):
    world["envs"][CLIENT] = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE, svc.TOKEN_ENV: TOKEN}
    assert get(world).json() == {"error": "missing_credentials"}


# ── 2. Public path ──────────────────────────────────────────────────────────

def test_both_routes_and_only_they_are_public():
    assert {"/api/bl/knowledge", "/api/bl/knowledge/search"} <= PUBLIC_API_PATHS
    assert not [p for p in PUBLIC_API_PATHS if p.startswith("/api/bl/knowledge") and p not in (
        "/api/bl/knowledge", "/api/bl/knowledge/search")]


def test_the_dashboard_app_serves_it_without_a_session(monkeypatch):
    from hermes_cli import web_server

    monkeypatch.setattr(routes, "service", svc.KnowledgeService(env_for=lambda name: None))
    monkeypatch.setattr(web_server.app.state, "auth_required", True, raising=False)
    monkeypatch.setattr(web_server.app.state, "bound_host", None, raising=False)
    answer = TestClient(web_server.app).get("/api/bl/knowledge", params={"client": CLIENT},
                                            headers={"Authorization": f"Bearer {TOKEN}"})
    assert answer.status_code == 401 and answer.json() == {"error": "unauthorized"}, (
        "the handler answered (its own 401), not the dashboard's session gate")


# ── 3. Cache ────────────────────────────────────────────────────────────────

def test_the_payload_is_built_once_per_ttl(world):
    first = get(world)
    assert first.status_code == 200
    payload = first.json()
    assert payload["catalogue"]["search_path"] == f"/api/bl/knowledge/search?client={CLIENT}"
    built = len(world["fake"].calls)
    world["clock"].now += svc.KNOWLEDGE_TTL - 1
    assert get(world).json() == payload
    assert len(world["fake"].calls) == built
    world["clock"].now += 2
    get(world)
    assert len(world["fake"].calls) > built


def test_a_failed_rebuild_serves_the_last_good_payload(world):
    good = get(world).json()
    world["fake"] = lambda *a: (500, {}, b'{"code":"oops","message":"down"}')
    world["clock"].now += svc.KNOWLEDGE_TTL + 1
    answer = get(world)
    assert answer.status_code == 200 and answer.json() == good


def test_no_payload_at_all_is_a_502(world):
    world["fake"] = lambda *a: (500, {}, b'{"code":"oops","message":"down"}')
    answer = get(world)
    assert answer.status_code == 502 and answer.json() == {"error": "site_unreachable"}


def test_a_reconnected_site_does_not_get_the_old_payload(world):
    get(world)
    world["envs"][CLIENT] = {**world["envs"][CLIENT], "BL_SITE_URL": "https://nueva.example"}
    world["fake"] = blog_site()
    assert get(world).json()["catalogue"] == {}


def test_search_answers_and_is_cached_briefly(world):
    answer = get(world, "/api/bl/knowledge/search", q="pluma", limit="5")
    assert answer.status_code == 200
    assert [p["name"] for p in answer.json()["products"]] == ["Pluma & tinta"]
    calls = len(world["fake"].calls)
    get(world, "/api/bl/knowledge/search", q="pluma", limit="5")
    assert len(world["fake"].calls) == calls
    world["clock"].now += svc.SEARCH_TTL + 1
    get(world, "/api/bl/knowledge/search", q="pluma", limit="5")
    assert len(world["fake"].calls) > calls


@pytest.mark.parametrize("limit", ["999", "-3", "abc"])
def test_a_bad_search_limit_is_clamped(world, limit):
    assert get(world, "/api/bl/knowledge/search", q="pluma", limit=limit).status_code == 200


def test_a_failed_search_is_a_502(world):
    world["fake"] = lambda *a: (500, {}, b"{}")
    assert get(world, "/api/bl/knowledge/search", q="pluma").status_code == 502


# ── 4. ETag ─────────────────────────────────────────────────────────────────

def test_the_etag_is_a_header_and_a_match_is_a_304(world):
    answer = get(world)
    etag = answer.headers["etag"]
    assert etag == answer.json()["etag"] and answer.headers["cache-control"] == "private, no-cache"
    again = world["http"].get("/api/bl/knowledge", params={"client": CLIENT},
                              headers={"Authorization": f"Bearer {TOKEN}", "If-None-Match": etag})
    assert again.status_code == 304 and again.content == b""


# ── 5. Logs ─────────────────────────────────────────────────────────────────

def test_a_failure_logs_the_profile_and_error_class_only(world, caplog):
    world["fake"] = lambda *a: (500, {}, b'{"code":"oops","message":"Calle Secreta 7, 600123456"}')
    with caplog.at_level(logging.WARNING, logger="hermes_cli.bl_knowledge.service"):
        get(world)
    text = caplog.text
    assert CLIENT in text and "WordPressError 500" in text
    assert "Secreta" not in text and "600123456" not in text and TOKEN not in text


# ── 6. Business rules ───────────────────────────────────────────────────────

RULES = {"sells": "Café de especialidad", "takes_orders": True, "orders_how": "Por WhatsApp",
         "payment": "Transferencia", "handoff": "A una persona", "never_promise": "Envío en 1 hora",
         "notes": "Sin gluten"}


def test_no_rules_means_no_business_rules_key(world):
    answer = get(world)
    assert answer.status_code == 200
    assert "business_rules" not in answer.json()


def test_rules_for_the_client_are_served_as_business_rules(world):
    world["rules"][CLIENT] = dict(RULES)
    payload = get(world).json()
    assert payload["business_rules"] == RULES


def test_a_rules_change_shows_on_the_next_request_without_a_rebuild(world):
    world["rules"][CLIENT] = dict(RULES)
    first = get(world)
    built = len(world["fake"].calls)
    world["rules"][CLIENT] = {**RULES, "payment": "Efectivo"}
    second = get(world)
    assert second.json()["business_rules"]["payment"] == "Efectivo"
    assert second.headers["etag"] != first.headers["etag"]
    assert second.headers["etag"] == second.json()["etag"]
    assert len(world["fake"].calls) == built


def test_a_failed_rebuild_serving_the_last_good_payload_still_carries_current_rules(world):
    world["rules"][CLIENT] = dict(RULES)
    assert get(world).status_code == 200
    world["fake"] = lambda *a: (500, {}, b'{"code":"oops","message":"down"}')
    world["clock"].now += svc.KNOWLEDGE_TTL + 1
    world["rules"][CLIENT] = {**RULES, "notes": "Nuevas notas"}
    answer = get(world)
    assert answer.status_code == 200
    assert answer.json()["business_rules"]["notes"] == "Nuevas notas"


def test_a_rules_read_that_raises_serves_the_payload_without_rules_and_logs_only_profile_and_class(world, caplog):
    class Broken:
        def get(self, name):
            raise RuntimeError("Calle Secreta 7, 600123456")

    world["rules"] = Broken()
    with caplog.at_level(logging.WARNING, logger="hermes_cli.bl_knowledge.service"):
        answer = get(world)
    assert answer.status_code == 200 and "business_rules" not in answer.json()
    text = caplog.text
    assert f"chat knowledge: rules unreadable for {CLIENT} (RuntimeError)" in text
    assert "Secreta" not in text and "600123456" not in text and TOKEN not in text


# ── profile lookup ──────────────────────────────────────────────────────────

def test_profile_env_reads_a_named_profile_and_refuses_the_rest(tmp_path, monkeypatch):
    monkeypatch.setattr("hermes_cli.profiles._get_profiles_root", lambda: tmp_path)
    (tmp_path / CLIENT).mkdir()
    (tmp_path / CLIENT / ".env").write_text(f"{svc.TOKEN_ENV}={TOKEN}\nSITE_PLATFORM=wordpress\n")
    assert svc.profile_env(CLIENT)[svc.TOKEN_ENV] == TOKEN
    for name in ("default", "", "../etc", "BL-TIENDA", "nadie"):
        assert svc.profile_env(name) is None
