"""The owner's single page ``/control``: read-only, local files, framed only by the panel."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_control, bl_house_rules_page, bl_offboarding_page, bl_status, web_server_dashboard
from hermes_cli.dashboard_auth import public_paths
from hermes_cli.plugins import get_bundled_plugins_dir

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC).timestamp()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for name, *_rest in bl_control.SWITCHES + bl_control.LIMITS:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _at(hours_ago):
    return (datetime.fromtimestamp(NOW, UTC) - timedelta(hours=hours_ago)).isoformat()


def _store(folder, jobs, runs=()):
    (folder / "cron").mkdir(parents=True)
    (folder / "cron" / "jobs.json").write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
    con = sqlite3.connect(folder / "cron" / "executions.db")
    con.execute("CREATE TABLE executions (job_id TEXT, status TEXT, claimed_at TEXT)")
    con.executemany("INSERT INTO executions VALUES (?,?,?)", runs)
    con.commit()
    con.close()


def _sweep(home, **extra):
    (home / "incidents").mkdir()
    (home / "incidents" / "last-sweep.json").write_text(
        json.dumps({"at": _at(0.2), "incidents": [], "dependency_alerts": 0, **extra}), encoding="utf-8")


def _row(page, text):
    return next(row for row in page.split("<tr") if text in row)


def test_an_empty_home_renders_and_says_what_is_missing(home):
    page = bl_control.render(NOW, home)
    assert "todavía no ha pasado" in page and "Sin incidencias" not in page
    assert "Aún no hay datos" in page


def test_a_stale_watcher_never_reads_as_all_clear(home):
    _sweep(home, at=_at(5))
    page = bl_control.render(NOW, home)
    assert "no pasa desde" in page and "Sin incidencias" not in page


def test_switches_follow_the_code_that_acts_on_them(home, monkeypatch):
    monkeypatch.setenv("META_PUBLISH_MODE", "live")
    monkeypatch.setenv("SHORTS_PUBLISH_MODE", "live")
    monkeypatch.setenv("SEO_CUSTOMER_MAIL", "preview")
    (home / ".env").write_text("SHORTS_PUBLISH_MODE=shadow\nSEO_CUSTOMER_MAIL=on\n", encoding="utf-8")
    page = bl_control.render(NOW, home)
    assert "Encendido" in _row(page, "META_PUBLISH_MODE")
    assert "En pruebas" in _row(page, "SHORTS_PUBLISH_MODE")  # a job's scope: .env wins
    assert "solo te llega a ti" in _row(page, "SEO_CUSTOMER_MAIL")  # os.environ only
    assert "En pruebas" in _row(page, "SOCIAL_REPLY_MODE")  # unset is shadow


@pytest.mark.parametrize("value, words", [
    ("", "Apagado"), ("on", "Encendido para todos"), ("messages", "Mensajes para todos"),
    ("cs_1, cs_2", "Solo para 2 pedido(s)"), ("messages cs_1", "mensajes y llamadas para 1 pedido(s)"),
])
def test_whatsapp_reads_as_the_connect_page_does(value, words):
    assert words in bl_control._whatsapp(value)[1]


def test_agents_put_the_failing_first_and_count_their_week(home):
    key = "sk-or-v1-" + "a" * 48
    _store(home, [
        {"id": "ok1", "name": "Copia", "enabled": True, "last_status": "ok", "last_run_at": _at(1)},
        {"id": "off", "name": "Rutina redes", "enabled": False, "state": "paused", "paused_reason": "la paró Brais"},
    ], [("ok1", "completed", _at(1)), ("ok1", "completed", _at(24 * 9))])
    _store(home / "profiles" / "auditor", [
        {"id": "bad", "name": "Revisión <b>", "enabled": True, "last_status": "error", "last_run_at": _at(2),
         "last_error": f"402 <script> {key}"},
    ], [("bad", "failed", _at(2)), ("bad", "completed", _at(3))])
    first = bl_control.render(NOW, home)
    assert "Revisión" in first and "Copia" not in first and 'href="/control/agentes"' in first
    assert "Activos: 2 · Con problemas en su última ejecución: 1 · En pausa: 1" in first
    page = bl_control.render_agents(NOW, home)
    assert "Revisión &lt;b&gt;" in page
    assert "1 bien, 1 mal" in _row(page, "Revisión")
    assert "1 bien, 0 mal" in _row(page, "Copia")  # nine days ago is out of the week
    assert "la paró Brais" in page
    assert key not in page + first and "<script>" not in page + first


def test_a_run_in_flight_says_so(home):
    _store(home, [{"id": "a", "name": "Uno", "enabled": True, "last_error": "viejo"},
                  {"id": "b", "name": "Dos", "enabled": True}],
           [("a", "running", _at(1)), ("b", "claimed", _at(1))])
    page = bl_control.render_agents(NOW, home)
    assert "Trabajando" in _row(page, "Uno") and "En cola" in _row(page, "Dos")


def test_a_store_that_cannot_be_read_is_not_shown_as_empty(home):
    _store(home, [{"id": "a", "name": "Uno", "enabled": True}])
    (home / "cron" / "executions.db").write_bytes(b"not a database" * 100)
    broken = home / "profiles" / "auditor" / "cron"
    broken.mkdir(parents=True)
    (broken / "jobs.json").write_text("{", encoding="utf-8")
    assert "No he podido leer los agentes de auditor" in bl_control.render(NOW, home)
    page = bl_control.render_agents(NOW, home)
    assert "No he podido leer los agentes de auditor" in page
    assert "no se puede leer" in _row(page, "Uno")


def test_customers_show_how_they_publish_and_no_secret(home):
    tenant = home / "profiles" / "bl-uno"
    _store(tenant, [{"id": "a", "name": "Gap", "enabled": True, "last_status": "error", "last_error": "x"}])
    (tenant / ".env").write_text(
        "BL_SITE_URL=https://uno.example\nBL_SITE_PASSWORD=hunter2secret\nSITE_PUBLISH_MODE=draft\n"
        "SITE_POSTS_PER_WEEK=5\nSITE_START_DATE=2026-12-01\n", encoding="utf-8")
    (home / "profiles" / "team").mkdir()
    (home / "profiles" / "team" / ".env").write_text("X=1\n", encoding="utf-8")
    section = bl_control._section_customers(home, NOW, bl_control.agents(home, NOW)[0])
    assert "https://uno.example" in section and "En borrador" in section
    assert "2 hasta el 29/01, luego 5" in section
    assert "1 con problemas" in section
    assert "team" not in section and "hunter2secret" not in section


def test_spend_tells_low_refused_and_silent_keys_apart(home):
    _sweep(home, openrouter=[
        {"holders": ["main", "team"], "answered": True, "limit": 40, "limit_remaining": 30.5,
         "limit_reset": "weekly", "usage_daily": 1, "usage_weekly": 9.5, "usage_monthly": 20},
        {"holders": ["auditor"], "answered": True, "limit": 4, "limit_remaining": 0, "limit_reset": "weekly"},
        {"holders": ["bl-uno"], "answered": False, "refused": 401},
        {"holders": ["bl-dos"], "answered": False},
        {"holders": ["bl-tres"], "answered": True, "limit": None},
    ])
    page = bl_control.render(NOW, home)
    assert "Quedan 30.50 $" in _row(page, "principal, team") and "40.00 $ a la semana" in page
    assert 'tag bad">Quedan 0.00 $' in _row(page, ">auditor<")
    assert "rechaza la clave" in _row(page, "bl-uno")
    assert "No contestó" in _row(page, "bl-dos")
    assert "Sin tope" in _row(page, "bl-tres")


OWNER_PAGES = ("/control", "/control/agentes", "/estado", "/reglas", "/bajas")


def _client(surface=None):
    app = FastAPI()
    for module in (bl_control, bl_status, bl_house_rules_page, bl_offboarding_page):
        app.include_router(module.router)
    app.state.ui_surface = surface
    return TestClient(app)


@pytest.mark.parametrize("path", OWNER_PAGES)
def test_only_our_own_menus_may_frame_the_owner_pages_and_none_is_public(home, path):
    answer = _client().get(path)
    assert answer.status_code == 200
    assert answer.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in answer.headers["content-security-policy"]
    assert answer.headers["referrer-policy"] == "same-origin"  # else a form arrives with Origin: null
    assert path not in public_paths.PUBLIC_API_PATHS


@pytest.mark.parametrize("surface, href", [("webapp", "/#/cron"), ("dashboard", "/cron")])
def test_the_scheduled_tasks_link_opens_the_app_around_the_frame(home, surface, href):
    page = _client(surface).get("/control/agentes").text
    assert f'<a href="{href}" target="_top">' in page
    assert "<base" not in page  # the other links stay in the frame


def test_the_menu_has_its_tab_and_the_pages_link_each_other(home, monkeypatch):
    plugin = next(p for p in web_server_dashboard._discover_dashboard_plugins(
        [(get_bundled_plugins_dir(), "bundled")]) if p["name"] == "control")
    assert plugin["tab"]["path"] == "/panel-control" and plugin["has_api"] is False
    bundle = (get_bundled_plugins_dir() / "control" / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
    assert 'src: "/control"' in bundle
    links = bl_status.nav("/estado")
    assert "<b>Estado</b>" in links
    assert all(f'href="{path}"' in links for path in OWNER_PAGES if path != "/estado")


def test_the_defaults_shown_are_the_ones_the_code_uses(home):
    from cron.fork_ext import max_runtime
    from plugins.shorts import critic, flow_inbox, flow_packs
    from plugins.social import inbox

    shown = {name: default for name, _what, default in bl_control.LIMITS}
    assert shown["FLOW_MAX_PER_DAY"] == str(flow_inbox.max_per_day())
    assert shown["FLOW_PACK_LANGS"] == ",".join(flow_packs._langs())
    assert shown["SHORTS_CRITIC_MIN"] == str(critic.config()["min"]) and critic.config()["enabled"]
    assert shown["SOCIAL_REPLIES_MAX_PER_DAY"] == str(inbox._max_replies_per_day())
    assert shown["SOCIAL_DMS_MAX_PER_DAY"] == str(inbox._max_dms_per_day())
    assert shown["HERMES_CRON_MAX_RUNTIME"] == str(int(max_runtime.max_runtime_seconds()))


def test_a_limit_set_by_hand_replaces_the_default(home, monkeypatch):
    monkeypatch.setenv("FLOW_MAX_PER_DAY", "4")
    page = bl_control.render(NOW, home)
    assert "<td>4</td>" in _row(page, "FLOW_MAX_PER_DAY")
    assert "el de fábrica" in _row(page, "SOCIAL_DMS_MAX_PER_DAY")


def test_models_by_profile(home):
    (home / "config.yaml").write_text("model:\n  default: uno/a\nfallback_model:\n  model: dos/b\n", encoding="utf-8")
    (home / "profiles" / "team").mkdir(parents=True)
    (home / "profiles" / "team" / "config.yaml").write_text("model: [", encoding="utf-8")
    section = bl_control._section_models(home)
    assert "uno/a" in _row(section, "principal") and "dos/b" in _row(section, "principal")
    assert "no se puede leer" in _row(section, ">team<")


def test_customer_services_show_their_state_and_no_secret(home):
    (home / "bl_chat_setup.json").write_text(json.dumps({"chats": {"cs_1": {
        "company_name": "Uno", "status": "live", "openrouter_key": "sk-secreta"}}}), encoding="utf-8")
    (home / "bl_voice_setup.json").write_text(json.dumps({"voices": {"cs_1": {
        "company_name": "Uno", "status": "needs_number", "voice_webhook_secret": "tampoco"}}}), encoding="utf-8")
    (home / "bl_whatsapp_setup.json").write_text("{", encoding="utf-8")
    section = bl_control._section_services(home)
    assert "En marcha" in section and "Falta su número" in section
    assert "No he podido leer los datos de WhatsApp" in section
    assert "sk-secreta" not in section and "tampoco" not in section


def test_agents_are_listed_under_the_customer_they_work_for(home):
    job = {"id": "a", "enabled": True, "last_status": "ok", "last_run_at": _at(1)}
    _store(home, [{**job, "name": "Copia"}])
    _store(home / "profiles" / "bl-uno", [{**job, "name": "Escritor", "last_status": "error"}])
    (home / "profiles" / "bl-uno" / ".env").write_text(
        "BL_SITE_URL=https://uno.example\nCUSTOMER_NAME=Tienda Uno\n", encoding="utf-8")
    page = bl_control.render_agents(NOW, home)
    order = [page.index(text) for text in ("<h2>Tienda Uno", "Escritor", "<h2>Perfil principal", "Copia")]
    assert order == sorted(order)
    assert "ejecución: 1 ·" in page and "ejecución: 0 ·" in page
