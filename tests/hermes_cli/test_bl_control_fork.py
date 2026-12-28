"""The owner's single page ``/control``: read-only, local files, framed only by the panel."""
import html
import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_control, bl_control_days, bl_control_pages, bl_house_rules_page, bl_offboarding_page, bl_status, web_server_dashboard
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
    con.execute("CREATE TABLE executions (job_id, status, claimed_at, started_at, finished_at, error)")
    con.executemany("INSERT INTO executions VALUES (?,?,?,?,?,?)",
                    [(job, status, at, at, at, error[0] if error else None) for job, status, at, *error in runs])
    con.commit()
    con.close()


def _sweep(home, **extra):
    (home / "incidents").mkdir()
    (home / "incidents" / "last-sweep.json").write_text(
        json.dumps({"at": _at(0.2), "incidents": [], "dependency_alerts": 0, **extra}), encoding="utf-8")


def _row(page, text):
    return next(row for row in page.split("<tr") if text in row)


def test_an_empty_home_renders_and_says_what_is_missing(home):
    page = bl_control_pages.render(NOW, home)
    assert "todavía no ha pasado" in page and "Todo en orden" not in page
    assert "Sin saber" in page  # never «0 incidencias» from a watcher that has not looked
    assert "Aún no hay datos" in bl_control_pages.render_spend(NOW, home)


def test_a_stale_watcher_never_reads_as_all_clear(home):
    _sweep(home, at=_at(5))
    page = bl_control_pages.render(NOW, home)
    assert "no pasa desde" in page and "Todo en orden" not in page


def _settings():
    return _client().get("/control/ajustes").text


def test_switches_follow_the_code_that_acts_on_them(home, monkeypatch):
    monkeypatch.setenv("META_PUBLISH_MODE", "live")
    monkeypatch.setenv("SHORTS_PUBLISH_MODE", "live")
    monkeypatch.setenv("SEO_CUSTOMER_MAIL", "preview")
    (home / ".env").write_text("SHORTS_PUBLISH_MODE=shadow\nSEO_CUSTOMER_MAIL=on\n", encoding="utf-8")
    page = _settings()
    assert "Encendido" in _row(page, "META_PUBLISH_MODE")
    assert "En pruebas" in _row(page, "SHORTS_PUBLISH_MODE")  # a job's scope: .env wins
    assert "solo te llega a ti" in _row(page, "SEO_CUSTOMER_MAIL")  # os.environ only
    assert "En pruebas" in _row(page, "SOCIAL_REPLY_MODE")  # unset is shadow


@pytest.mark.parametrize("value, words", [
    ("", "Apagado"), ("on", "Mensajes y llamadas para todos"), ("messages", "Mensajes para todos"),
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
    first = bl_control_pages.render(NOW, home)
    assert "Revisión" in first and "Copia" not in first and 'href="/control/agentes"' in first
    assert "1 agente con problemas" in first and "1 con problemas · 1 en pausa" in first
    page = bl_control_pages.render_agents(NOW, home)
    assert "Revisión &lt;b&gt;" in page
    assert "1 bien, 1 mal" in _row(page, "Revisión")
    assert "1 bien, 0 mal" in _row(page, "Copia")  # nine days ago is out of the week
    assert "la paró Brais" in page
    assert key not in page + first and "<script>" not in page + first


def test_a_run_in_flight_says_so(home):
    _store(home, [{"id": "a", "name": "Uno", "enabled": True, "last_error": "viejo"},
                  {"id": "b", "name": "Dos", "enabled": True}],
           [("a", "running", _at(1)), ("b", "claimed", _at(1))])
    page = bl_control_pages.render_agents(NOW, home)
    assert "Trabajando" in _row(page, "Uno") and "En cola" in _row(page, "Dos")


def test_a_store_that_cannot_be_read_is_not_shown_as_empty(home):
    _store(home, [{"id": "a", "name": "Uno", "enabled": True}])
    (home / "cron" / "executions.db").write_bytes(b"not a database" * 100)
    broken = home / "profiles" / "auditor" / "cron"
    broken.mkdir(parents=True)
    (broken / "jobs.json").write_text("{", encoding="utf-8")
    assert "No he podido leer los agentes de auditor" in bl_control_pages.render(NOW, home)
    page = bl_control_pages.render_agents(NOW, home)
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
    section = bl_control.section_customers(home, NOW, bl_control.agents(home, NOW)[0])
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
    assert "2 claves de OpenRouter sin saldo o rechazadas" in bl_control_pages.render(NOW, home)
    page = bl_control_pages.render_spend(NOW, home)
    assert "Quedan 30.50 $" in _row(page, "principal, team") and "40.00 $ a la semana" in page
    assert 'tag bad">Quedan 0.00 $' in _row(page, ">auditor<")
    assert "rechaza la clave" in _row(page, "bl-uno")
    assert "No contestó" in _row(page, "bl-dos")
    assert "Sin tope" in _row(page, "bl-tres")


OWNER_PAGES = ("/control", "/control/agentes", "/control/metricas", "/control/webs", "/control/gasto", "/control/ajustes", "/estado", "/reglas", "/bajas")


def _client(surface=None):
    app = FastAPI()
    for module in (bl_control_pages, bl_status, bl_house_rules_page, bl_offboarding_page):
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
    page = _settings()
    assert "<td>4</td>" in _row(page, "FLOW_MAX_PER_DAY")
    assert "el de fábrica" in _row(page, "SOCIAL_DMS_MAX_PER_DAY")


def test_models_by_profile(home):
    (home / "config.yaml").write_text("model:\n  default: uno/a\nfallback_model:\n  model: dos/b\n", encoding="utf-8")
    (home / "profiles" / "team").mkdir(parents=True)
    (home / "profiles" / "team" / "config.yaml").write_text("model: [", encoding="utf-8")
    section = bl_control.section_models(home)
    assert "uno/a" in _row(section, "principal") and "dos/b" in _row(section, "principal")
    assert "no se puede leer" in _row(section, ">team<")


def test_customer_services_show_their_state_and_no_secret(home):
    (home / "bl_chat_setup.json").write_text(json.dumps({"chats": {"cs_1": {
        "company_name": "Uno", "status": "live", "openrouter_key": "sk-secreta"}}}), encoding="utf-8")
    (home / "bl_voice_setup.json").write_text(json.dumps({"voices": {"cs_1": {
        "company_name": "Uno", "status": "needs_number", "voice_webhook_secret": "tampoco"}}}), encoding="utf-8")
    (home / "bl_whatsapp_setup.json").write_text("{", encoding="utf-8")
    section = bl_control.section_services(home)
    assert "En marcha" in section and "Falta su número" in section
    assert "No he podido leer los datos de WhatsApp" in section
    assert "sk-secreta" not in section and "tampoco" not in section


def test_agents_are_listed_under_the_customer_they_work_for(home):
    job = {"id": "a", "enabled": True, "last_status": "ok", "last_run_at": _at(1)}
    _store(home, [{**job, "name": "Copia"}])
    _store(home / "profiles" / "bl-uno", [{**job, "name": "Escritor", "last_status": "error"}])
    (home / "profiles" / "bl-uno" / ".env").write_text(
        "BL_SITE_URL=https://uno.example\nCUSTOMER_NAME=Tienda Uno\n", encoding="utf-8")
    page = bl_control_pages.render_agents(NOW, home)
    order = [page.index(text) for text in ("<h2>Tienda Uno", "Escritor", "<h2>BigLobster", "Copia")]
    assert order == sorted(order)
    assert "ejecución: 1 ·" in page and "ejecución: 0 ·" in page


# ── the bars ────────────────────────────────────────────────────────────────

def _kinds(cells):
    return {cell.day.isoformat(): cell.kind for cell in cells}


def _noted(home, **days):
    (home / "incidents").mkdir(exist_ok=True)
    (home / "incidents" / "history.json").write_text(
        json.dumps({"days": {day.replace("d", "").replace("_", "-"): facts for day, facts in days.items()}}), encoding="utf-8")


def test_a_day_says_how_its_runs_went_and_never_paints_an_unknown_day_green(home):
    _store(home, [{"id": "a", "name": "Uno", "enabled": True}], [
        ("a", "completed", _at(24 * 5)), ("a", "failed", _at(24 * 4)), ("a", "completed", _at(24 * 2)),
        ("a", "completed", _at(24 * 2)), ("a", "unknown", _at(24 * 2)), ("a", "missed", _at(24)), ("a", "running", _at(1))])
    kinds = _kinds(bl_control_days.run_cells(bl_control_days.load(home, NOW), "principal"))
    assert len(kinds) == bl_control_days.DAYS
    assert kinds["2026-12-20"] == "none"  # before the first run we hold: nobody knows
    assert [kinds[f"2026-12-{d}"] for d in (21, 22, 23, 24, 25, 26)] == ["ok", "bad", "idle", "warn", "warn", "ok"]


def test_the_days_a_full_ledger_has_dropped_come_from_the_watcher(home, monkeypatch):
    monkeypatch.setattr("cron.fork_ext.run_days.MAX_TERMINAL_EXECUTIONS", 3)
    _store(home, [{"id": "a", "name": "Uno", "enabled": True}],
           [("a", "completed", _at(24 * 2)), ("a", "completed", _at(24)), ("a", "completed", _at(1))])
    _noted(home, d2026_12_20={"sweeps": 24, "runs": {"principal": {"a": {"completed": 20, "failed": 1}}}},
           d2026_12_24={"sweeps": 24, "runs": {"principal": {"a": {"completed": 9, "failed": 9}}}})
    history = bl_control_days.load(home, NOW)
    cells = {c.day.isoformat(): c for c in bl_control_days.run_cells(history, "principal")}
    assert cells["2026-12-20"].words == "20 bien, 1 mal"
    assert cells["2026-12-24"].words == "9 bien, 9 mal"  # the ledger only has the tail of that day
    assert cells["2026-12-23"].kind == "none" and cells["2026-12-25"].kind == "ok"
    day = bl_control_pages.render_day(NOW, home, cells["2026-12-24"].day)
    assert "9 bien, 9 mal" in day and "Uno" in day


def test_incidents_sites_and_spend_by_day(home):
    _noted(home, d2026_12_25={
        "sweeps": 24, "incidents": {"x": {"kind": "cron", "title": "<b>rota</b>", "sweeps": 3}},
        "sites": {"FlyWell": {"checked": 24, "down": 12}, "FinView": {"checked": 24, "down": 1}}, "spend": {"main": 1.5, "auditor": .25}},
        d2026_12_24={"runs": {}})
    history = bl_control_days.load(home, NOW)
    assert _kinds(bl_control_days.incident_cells(history))["2026-12-25"] == "warn"
    assert _kinds(bl_control_days.incident_cells(history))["2026-12-24"] == "none"  # filled in from the runs, not watched
    assert _kinds(bl_control_days.watched_cells(history, ["FlyWell"]))["2026-12-25"] == "bad"
    assert _kinds(bl_control_days.watched_cells(history, ["FinView"]))["2026-12-25"] == "warn"
    page = bl_control_pages.render_day(NOW, home, next(d for d in history.days if d.isoformat() == "2026-12-25"))
    assert "&lt;b&gt;rota" in page and "12 de 24 revisiones" in page and "1.75 $" in page
    assert "vie 25/12: 1.75 $" in bl_control_pages.render_spend(NOW, home)


def test_a_customers_own_file_cannot_write_on_the_page(home):
    tenant = home / "profiles" / "bl-uno"
    _store(tenant, [])
    (tenant / ".env").write_text("BL_SITE_URL=https://uno.example\n", encoding="utf-8")
    file = tenant / bl_control_days.SITE_FILE
    file.write_text(json.dumps({
        "runs": [{"at": _at(24), "all_up": True}, {"at": _at(48), "all_up": False}, {"at": "<script>"}, 7],
        "daily_tests": [{"date": "2026-12-26", "status": "done", "failed": ["contact_form", "<script>alert(1)"]}]}), encoding="utf-8")
    cells = {c.day.isoformat(): c for c in bl_control_days.site_cells(bl_control_days.load(home, NOW), tenant)}
    assert (cells["2026-12-24"].kind, cells["2026-12-25"].kind, cells["2026-12-23"].kind) == ("bad", "part", "none")
    assert cells["2026-12-26"].words == "falló contact form"
    assert "<script>" not in bl_control_pages.render_profile(NOW, home, "bl-uno")
    file.unlink()
    file.symlink_to(home / "elsewhere.json")
    (home / "elsewhere.json").write_text(json.dumps({"runs": [{"at": _at(24), "all_up": True}]}), encoding="utf-8")
    assert {c.kind for c in bl_control_days.site_cells(bl_control_days.load(home, NOW), tenant)} == {"none"}


def test_every_link_of_the_first_page_opens(home, monkeypatch):
    monkeypatch.setattr(bl_control_pages.time, "time", lambda: NOW)
    monkeypatch.setattr(bl_status.time, "time", lambda: NOW)
    key = "sk-or-v1-" + "a" * 48
    _store(home, [{"id": "a b", "name": "Copia & más", "enabled": True, "last_status": "error"}], [("a b", "failed", _at(2), f"<i>{key}")])
    tenant = home / "profiles" / "bl-uno"
    _store(tenant, [{"id": "g", "name": "Gap", "enabled": True}], [("g", "completed", _at(30))])
    (tenant / ".env").write_text("BL_SITE_URL=https://uno.example\n", encoding="utf-8")
    _sweep(home)
    client = _client()
    todo, seen = ["/control"], set()
    while todo:
        path = todo.pop()
        seen.add(path)
        answer = client.get(path)
        assert answer.status_code == 200, path
        assert key not in answer.text and "<i>sk" not in answer.text
        links = {html.unescape(x).split("#")[0] for x in re.findall(r'href="([^"]+)"', answer.text)}
        todo += [x for x in links if x.startswith("/") and x != "/cron" and x not in seen and x not in todo]
    assert any(p.startswith("/control/dia") for p in seen) and any(p.startswith("/control/agente?") for p in seen)


@pytest.mark.parametrize("path", [
    "/control/dia", "/control/dia?fecha=ayer", "/control/dia?fecha=2020-01-01", "/control/dia?fecha=2026-12-26&perfil=../x",
    "/control/perfil?nombre=..%2F..", "/control/agente?perfil=principal&id=nada"])
def test_a_page_that_is_not_there_says_so(home, monkeypatch, path):
    monkeypatch.setattr(bl_control_pages.time, "time", lambda: NOW)
    answer = _client().get(path)
    assert answer.status_code == 404 and "No lo encuentro" in answer.text


def test_a_month_with_one_failure_is_never_a_hundred_per_cent():
    assert (bl_control_pages._share(299 / 300), bl_control_pages._share(1.0)) == ("99 % bien", "100 % bien")


def test_a_customers_bar_shows_an_outage_the_daily_check_missed(home):
    tenant = home / "profiles" / "bl-shoroban"
    _store(tenant, [])
    (tenant / ".env").write_text("BL_SITE_URL=https://www.shoroban.com\n", encoding="utf-8")
    (tenant / bl_control_days.SITE_FILE).write_text(json.dumps({
        "runs": [{"at": _at(24), "all_up": True}, {"at": _at(48), "all_up": True}, {"at": _at(72), "all_up": False}]}), encoding="utf-8")
    _noted(home, d2026_12_25={"sites": {"Shoroban": {"checked": 24, "down": 1, "host": "shoroban.com"}}},
           d2026_12_23={"sites": {"Shoroban": {"checked": 24, "down": 0}}},
           d2026_12_22={"sites": {"Shoroban": {"checked": 24, "down": 0}}})
    history = bl_control_days.load(home, NOW)
    name = bl_control_days.watched_as(history, "https://www.shoroban.com")
    cells = _kinds(bl_control_days.site_cells(history, tenant, name))
    assert [cells[f"2026-12-{day}"] for day in (25, 24, 23, 22, 21)] == ["warn", "part", "bad", "ok", "none"]
    assert "1 de 24 revisiones sin respuesta" in bl_control_pages.render_sites(NOW, home)


@pytest.mark.parametrize("url", ["http://[", "", "no es una web"])
def test_a_broken_site_address_does_not_break_the_page(home, url):
    tenant = home / "profiles" / "bl-uno"
    _store(tenant, [])
    (tenant / ".env").write_text(f"BL_SITE_URL={url}\nCUSTOMER_NAME=Uno\n", encoding="utf-8")
    _noted(home, d2026_12_25={"sites": {"FlyWell": {"checked": 24, "down": 0}}})
    assert bl_control_days.watched_as(bl_control_days.load(home, NOW), url) == ""
    assert "Webs" in bl_control_pages.render_sites(NOW, home)


# ── whose an agent is, and what it is told ──────────────────────────────────

def test_biglobsters_agents_are_together_whatever_store_they_run_from(home):
    job = {"enabled": True, "last_status": "ok", "last_run_at": _at(1)}
    _store(home, [{**job, "id": "s", "name": "Flow Shorts"}, {**job, "id": "b", "name": "Hermes full backup"}],
           [("s", "completed", _at(1)), ("s", "failed", _at(24)), ("b", "completed", _at(1)), ("gone", "completed", _at(1))])
    _store(home / "profiles" / "biglobster", [{**job, "id": "g", "name": "SEO / GEO"}],
           [("g", "completed", _at(1)), ("g", "completed", _at(24)), ("g", "completed", _at(24 * 3))])
    _store(home / "profiles" / "team", [{**job, "id": "t", "name": "Prospector"}], [("t", "completed", _at(24 * 3))])
    own = bl_control_pages.render_profile(NOW, home, "biglobster")
    assert "Prospector" in own and bl_control_pages.render_profile(NOW, home, "team") is None
    assert "<h1>BigLobster</h1>" in own and "Flow Shorts" in own and "SEO / GEO" in own and "backup" not in own
    inside = bl_control_pages.render_profile(NOW, home, "principal")
    assert "<h1>Hermes por dentro</h1>" in inside and "backup" in inside and "Flow Shorts" not in inside
    f = bl_control_pages.facts(NOW, home)
    cells = {c.day.isoformat(): c for c in bl_control_days.run_cells(f.by_group, "biglobster")}
    assert (cells["2026-12-26"].words, cells["2026-12-25"].words) == ("2 bien, 0 mal", "1 bien, 1 mal")
    # The main store holds nothing that old, so the day is not a whole one.
    assert cells["2026-12-23"].kind == "part" and "faltan los datos" in cells["2026-12-23"].words
    assert _kinds(bl_control_days.run_cells(f.history, "principal", "s"))["2026-12-23"] == "none"
    day = bl_control_pages.render_day(NOW, home, cells["2026-12-26"].day, "biglobster")
    assert "Flow Shorts" in day and "SEO / GEO" in day and "backup" not in day
    assert "un agente que ya no existe" in bl_control_pages.render_day(NOW, home, cells["2026-12-26"].day, "principal")


def test_the_name_on_an_agents_own_page_opens_its_prompt_and_soul(home):
    key = "sk-or-v1-" + "a" * 48
    _store(home, [{"id": "a", "name": "Uno", "enabled": True, "prompt": f"Escribe <b>bien</b> con {key}", "workdir": "/opt/data/checkouts/x"},
                  {"id": "p", "name": "Copia", "enabled": True, "no_agent": True, "script": "copia.sh"}])
    (home / "SOUL.md").write_text("Eres Hermes.", encoding="utf-8")
    href = "/control/instrucciones?perfil=principal&amp;id=a"
    assert f'<a href="{href}">Uno</a>' in bl_control_pages.render_agent(NOW, home, "principal", "a")
    page = bl_control_pages.render_instructions(NOW, home, "principal", "a")
    assert "Escribe &lt;b&gt;bien" in page and "Eres Hermes." in page and "/opt/data/checkouts/x" in page and key not in page
    program = bl_control_pages.render_instructions(NOW, home, "principal", "p")
    assert "copia.sh" in program and "Eres Hermes." not in program


def test_a_customers_soul_is_never_read_through_a_link(home):
    tenant = home / "profiles" / "bl-uno"
    _store(tenant, [{"id": "a", "name": "Uno", "enabled": True, "prompt": "x"}])
    (home / "secreto").write_text("no es suyo", encoding="utf-8")
    (tenant / "SOUL.md").symlink_to(home / "secreto")
    page = bl_control_pages.render_instructions(NOW, home, "bl-uno", "a")
    assert "no es suyo" not in page and "No he podido leer su SOUL.md" in page
