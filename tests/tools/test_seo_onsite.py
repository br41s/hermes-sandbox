"""The rented SEO agent's memory: what the tools record, what they refuse and what the customer reads."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tools import seo_onsite as seo

ENV = {"BL_SITE_URL": "https://a.example", "CUSTOMER_NAME": "Acme", "MAINT_REPORT_EMAIL": "ana@a.example"}
BODY = "Mira el [catálogo](/servicios) y la [tienda](/productos)."


@pytest.fixture
def rental(tmp_path, monkeypatch):
    monkeypatch.setattr(seo, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(seo.hermes_config, "get_env_value", ENV.get)
    monkeypatch.delenv("SEO_CUSTOMER_MAIL", raising=False)
    on(monkeypatch, 2026, 12, 10)
    return tmp_path


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(seo.maintenance_mail, "send",
                        lambda to, subject, body: sent.append((to, subject, body)) or {"sent": True, "error": None})
    monkeypatch.setenv("OPERATOR_EMAIL", "yo@biglobster.example")
    return sent


def on(monkeypatch, *day):
    monkeypatch.setattr(seo, "_now", lambda: datetime(*day, 9, tzinfo=ZoneInfo("Europe/Madrid")))


def read(action, **_args):
    if action == "site_context":
        return json.dumps({"page_servicios_title": "Servicios"})
    return json.dumps({"id": 7, "slug": "guia", "title": "Guía", "content": BODY})


def write(done=None, **args):
    done = [] if done is None else done
    return json.loads(seo.tracked({"author": "onsite-seo", **args},
                                  lambda: done.append(1) or json.dumps({"success": True}), read))


def title(value="Reformas en Lugo", **args):
    return write(action="update_page_text", field="page_servicios_title", value=value, **args)


def ledger(home):
    return json.loads((home / seo.LEDGER_FILE).read_text(encoding="utf-8"))


def test_a_page_text_is_recorded_with_its_before_and_then_rests(rental, monkeypatch):
    assert title()["success"]
    (change,) = ledger(rental)["cambios"]
    assert change == {"id": "c1", "fecha": "2026-12-10", "tipo": "titulo", "clave": "page_servicios_title",
                      "url": "https://a.example/servicios", "antes": "Servicios", "ahora": "Reformas en Lugo"}
    assert json.loads(seo.bl_site_seo({"action": "context"}))["do_not_touch"] == ["page_servicios_title"]
    done = []
    assert "has to rest" in title("Otro", done=done)["error"] and not done
    on(monkeypatch, 2027, 1, 11)
    assert title("Otro")["success"]


def test_other_agents_are_neither_recorded_nor_limited(rental):
    for _ in range(2):
        assert title(author="maintenance")["success"]
    assert not (rental / seo.LEDGER_FILE).exists()


def test_a_failed_write_is_not_recorded(rental):
    seo.tracked({"author": "onsite-seo", "action": "update_page_text", "field": "page_index_title", "value": "x"},
                lambda: json.dumps({"error": "no"}), read)
    assert not (rental / seo.LEDGER_FILE).exists()


def test_a_link_repair_may_change_links_and_nothing_else(rental):
    fixed = BODY.replace("/servicios", "/productos/categoria/papel/")
    assert write(action="update_blog_post", post_id="7", content=fixed)["success"]
    (change,) = ledger(rental)["cambios"]
    assert change["enlaces"] == [["/servicios", "/productos/categoria/papel/"]] and "cuerpo" not in change
    done = []
    for body in (fixed.replace("Mira", "Descubre"), fixed.replace(" y la [tienda](/productos)", "")):
        assert "more than link targets" in write(done, action="update_blog_post", post_id="7", content=body)["error"]
    assert not done


def test_wordpress_writes_are_recorded(rental):
    assert write(action="fix_link", post_id="7", old_url="/a", new_url="/b")["success"]
    assert write(action="set_meta_description", post_id="7", value="Nueva")["success"]
    assert write(action="update_blog_post", post_id="7", title="Guía 2027")["success"]
    assert [c["tipo"] for c in ledger(rental)["cambios"]] == ["enlaces", "descripcion", "titulo"]


def test_a_kind_that_keeps_hurting_is_paused(rental):
    rows = [{"id": f"c{n}", "fecha": "2026-10-01", "tipo": "titulo", "clave": f"k{n}", "url": "u"} for n in range(4)]
    (rental / seo.LEDGER_FILE).write_text(json.dumps({"cambios": rows}), encoding="utf-8")
    (rental / seo.RESULTS_FILE).write_text(json.dumps({"cambios": {
        f"c{n}": {"resultado": "empeora" if n < 3 else "neutral"} for n in range(4)}}), encoding="utf-8")
    assert "paused" in title()["error"]
    assert json.loads(seo.bl_site_seo({"action": "context"}))["paused_kinds"] == ["titulo"]


def test_a_broken_record_stops_the_agent_instead_of_forgetting(rental):
    (rental / seo.LEDGER_FILE).write_text("{", encoding="utf-8")
    assert "does not parse" in title()["error"]
    assert "does not parse" in json.loads(seo.bl_site_seo({"action": "context"}))["error"]


def test_redirects_live_are_changes_and_switched_off_ones_are_the_customers(rental):
    seo.record_redirect(json.dumps({"id": 1, "status": "live", "old_path": "/v", "new_path": "/n"}))
    seo.record_redirect(json.dumps({"status": "pending", "applied": False, "old_path": "/w", "new_path": "/n"}))
    seo.record_redirect(json.dumps({"id": 2, "status": "pending", "old_path": "/bl", "new_path": "/n"}))
    seo.record_redirect(json.dumps({"error": "x"}))
    data = ledger(rental)
    assert [c["antes"] for c in data["cambios"]] == ["/v"]
    assert [r["url"] for r in data["recomendaciones"]] == ["https://a.example/w"]


def recommend(**args):
    return json.loads(seo.bl_site_seo({"action": "recommend", "url": "/contacto", "what": "Título", "current": "Contacto",
                                       "proposed": "Contacta con Acme en Lugo", "why": "Dice quién eres.", **args}))


def test_a_recommendation_is_kept_once_and_only_for_this_site(rental):
    assert recommend()["saved"] is True
    assert recommend()["saved"] is False
    assert "own site" in recommend(url="https://otra.example/x")["error"]
    assert "'proposed'" in recommend(what="Otro", proposed="")["error"]


def test_priorities_are_pages_seen_and_not_opened(rental):
    pages = [{"url": "https://a.example/ok", "impressions": 100, "clicks": 9}, {"url": "https://a.example/mala", "impressions": 90, "clicks": 0},
             {"url": "https://a.example/poca", "impressions": 9, "clicks": 0}]
    assert json.loads(seo.bl_site_seo({"action": "context"}))["priorities"] is None
    (rental / seo.GOOGLE_FILE).write_text(json.dumps({"pages": pages}), encoding="utf-8")
    assert [p["url"] for p in json.loads(seo.bl_site_seo({"action": "context"}))["priorities"]] == ["https://a.example/mala"]


def context():
    return json.loads(seo.bl_site_seo({"action": "context"}))["monthly_mail"]


def test_the_customer_gets_one_mail_a_month_once_google_has_the_whole_month(rental, outbox, monkeypatch):
    monkeypatch.setenv("SEO_CUSTOMER_MAIL", "on")
    title()
    recommend()
    assert context() is None, "no run in November: nothing to report"
    (rental / seo.RESULTS_FILE).write_text(json.dumps({"medido": "2027-01-01", "cambios": {"c1": {"resultado": "sin_datos"}}, "meses": {
        "2026-11": {"impresiones": 900, "clics": 8}, "2026-12": {"impresiones": 1200, "clics": 14}}}), encoding="utf-8")
    for day in (4, 6):
        on(monkeypatch, 2027, 1, day)
        assert context() is None
    results = json.loads((rental / seo.RESULTS_FILE).read_text(encoding="utf-8"))
    (rental / seo.RESULTS_FILE).write_text(json.dumps({**results, "medido": "2027-01-08"}), encoding="utf-8")
    on(monkeypatch, 2027, 1, 11)
    assert context() == {"period": "2026-12", "sent": True, "error": None}
    assert context() is None
    ((to, subject, body),) = outbox
    assert to == "ana@a.example" and subject == "Acme: el SEO de tu web en diciembre"
    for text in ("apareció 1.200 veces", "14 visitas", "900 apariciones", "Antes: Servicios\nAhora: Reformas en Lugo",
                 "1 con muy pocas búsquedas", "Texto propuesto: Contacta con Acme en Lugo", "una vez"):
        assert text in body, text
    assert ledger(rental)["recomendaciones"][0]["enviada"] == "2026-12"


def test_the_switch_off_sends_nothing_and_preview_only_reaches_us(rental, outbox, monkeypatch):
    context()
    on(monkeypatch, 2027, 1, 13)
    assert context() is None and not outbox
    monkeypatch.setenv("SEO_CUSTOMER_MAIL", "preview")
    recommend()
    assert context()["sent"] and context() is None
    ((to, subject, body),) = outbox
    assert to == "yo@biglobster.example" and subject.startswith("[VISTA PREVIA]")
    assert "Nada este mes" in body and "acceso de lectura" in body
    monkeypatch.setenv("SEO_CUSTOMER_MAIL", "on")
    assert context()["sent"] and outbox[1][0] == "ana@a.example" and "Contacta con Acme" in outbox[1][2]


def test_a_rental_without_an_address_uses_its_own_sites_mail(rental, monkeypatch):
    monkeypatch.setenv("SEO_CUSTOMER_MAIL", "on")
    seo.context()
    on(monkeypatch, 2027, 1, 13)
    monkeypatch.setattr(seo.maintenance_mail, "send", lambda *_a: {"sent": False, "error": "no_recipient"})
    sent = []
    assert seo.context(lambda subject, _body: sent.append(subject) or {"sent": True})["monthly_mail"]["sent"]
    assert sent == ["Acme: el SEO de tu web en diciembre"]


def test_english_texts_have_the_same_keys_and_placeholders(rental):
    import re
    assert set(seo.TEXTS["es"]) == set(seo.TEXTS["en"])
    for key, text in seo.TEXTS["es"].items():
        if isinstance(text, str):
            assert sorted(re.findall(r"{\w+}", text)) == sorted(re.findall(r"{\w+}", seo.TEXTS["en"][key])), key


def test_the_two_site_tools_go_through_the_record(rental, monkeypatch):
    from tools import bl_site_publish_tool as publish
    from tools import bl_site_redirect_tool as redirect

    handlers = {}
    ctx = type("Ctx", (), {"register_tool": lambda self, **kw: handlers.update({kw["name"]: kw["handler"]})})()
    publish.register(ctx)
    redirect.register(ctx)
    seen = {}
    monkeypatch.setattr(publish, "bl_site_publish", lambda action, **kw: seen.update(kw) or (
        read(action) if action == "site_context" else json.dumps({"success": True})))
    handlers["bl_site_publish"]({"action": "update_page_text", "field": "page_servicios_title", "value": "N", "author": "onsite-seo"})
    assert seen["value"] == "N" and "evidence" in seen
    monkeypatch.setattr(redirect, "bl_site_redirect",
                        lambda **kw: json.dumps({"status": "live", "old_path": "/v", "new_path": "/n"}))
    handlers["bl_site_redirect"]({"action": "publish", "redirect_id": 1})
    handlers["bl_site_redirect"]({"action": "list"})
    assert [c["tipo"] for c in ledger(rental)["cambios"]] == ["titulo", "redireccion"]
