"""The weekly Search Console watch: what counts as a drop, and what a rental may receive."""

import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("search_console_watch", ROOT / "maintenance" / "search_console_watch.py")
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)

TODAY = date(2026, 12, 21)
END = TODAY - timedelta(days=watch.LAG_DAYS)


class FakeGoogle:
    """Search Console with ``sites`` = {property: (impressions a day before, this week)}."""

    def __init__(self, sites, broken=()):
        self.sites, self.broken, self.asked = sites, broken, []

    def __call__(self, method, path, body=None):
        if path == "/sites":
            return {"siteEntry": [{"siteUrl": prop, "permissionLevel": "siteRestrictedUser"} for prop in self.sites]}
        prop = unquote(path.split("/")[2])
        self.asked.append(prop)
        if prop in self.broken:
            raise RuntimeError("GSC API error 403: secret details")
        before, now = self.sites[prop]
        if body["dimensions"] == ["date"]:
            first = date.fromisoformat(body["startDate"])
            days = [first + timedelta(days=i) for i in range((date.fromisoformat(body["endDate"]) - first).days + 1)]
            return {"rows": [{"keys": [d.isoformat()], "clicks": 1,
                              "impressions": now if d > END - timedelta(days=7) else before} for d in days]}
        if body["dimensions"] == ["page"]:
            return {"rows": [{"keys": ["https://a.example/x"], "impressions": 90, "clicks": 2}]}
        return {"rows": [{"keys": ["https://a.example/x", f"búsqueda {i}"]} for i in range(9)]}


def _run(google, root, today):
    return watch.run([("google", lambda: google, "")], root, today)


def rental(root, name, url):
    home = root / "profiles" / name
    home.mkdir(parents=True)
    (home / ".env").write_text(f"OPENROUTER_API_KEY=k\nBL_SITE_URL={url}\n", encoding="utf-8")
    return home


@pytest.mark.parametrize(("before", "now", "alert"), [(100, 50, True), (100, 51, False), (5, 0, False)])
def test_half_or_less_of_the_usual_week_is_a_drop_and_a_tiny_site_never_is(tmp_path, before, now, alert):
    message = _run(FakeGoogle({"sc-domain:a.example": (before, now)}), tmp_path, TODAY)
    assert ("🔻" in message) is alert
    if alert:
        assert "a.example: 350 impresiones" in message and "700 de media (−50 %)" in message
    if before == 5:
        assert "muy pocos datos para comparar: a.example" in message


def test_a_quiet_week_still_says_so(tmp_path):
    assert _run(FakeGoogle({"https://a.example/": (100, 100)}), tmp_path, TODAY).startswith("✅")


def test_a_site_with_no_impressions_left_is_an_alert_not_an_error(tmp_path):
    assert "−100 %" in _run(FakeGoogle({"sc-domain:a.example": (100, 0)}), tmp_path, TODAY)


def test_one_unreadable_site_does_not_hide_the_others_nor_leak_the_answer(tmp_path):
    google = FakeGoogle({"sc-domain:a.example": (100, 10), "sc-domain:b.example": (100, 100)}, ["sc-domain:b.example"])
    message = _run(google, tmp_path, TODAY)
    assert "🔻" in message and "No se pudo leer: b.example (error 403)" in message and "secret" not in message


def test_each_rental_gets_its_own_pages_and_the_first_snapshot_is_kept(tmp_path):
    home = rental(tmp_path, "bl-a", "https://www.a.example")
    google = FakeGoogle({"sc-domain:a.example": (100, 100), "https://a.example/": (100, 100)})
    assert "Primera medición guardada: a.example" in _run(google, tmp_path, TODAY)
    assert set(google.asked) == {"sc-domain:a.example"}, "one property per site, the domain one"
    given = json.loads((home / watch.GOOGLE_FILE).read_text(encoding="utf-8"))
    (page,) = given["pages"]
    assert page["impressions"] == 90 and len(page["searches"]) == watch.MAX_QUERIES
    assert "Primera medición" not in _run(google, tmp_path, TODAY + timedelta(days=7))
    record = json.loads((tmp_path / "search-console" / "a.example.json").read_text(encoding="utf-8"))
    assert record["first"]["week_end"] == END.isoformat() and record["first"]["pages"]["pages"]
    assert len(record["weeks"]) == 2


def test_a_host_two_profiles_claim_gets_no_list(tmp_path):
    homes = [rental(tmp_path, name, "https://a.example") for name in ("bl-a", "bl-impostor")]
    message = _run(FakeGoogle({"sc-domain:a.example": (100, 100)}), tmp_path, TODAY)
    assert "más de un perfil" in message
    assert not any((home / watch.GOOGLE_FILE).exists() for home in homes)


def test_a_planted_symlink_is_replaced_not_followed(tmp_path):
    home = rental(tmp_path, "bl-a", "https://a.example")
    victim = tmp_path / "victim"
    victim.write_text("intacto", encoding="utf-8")
    (home / watch.GOOGLE_FILE).symlink_to(victim)
    _run(FakeGoogle({"sc-domain:a.example": (100, 100)}), tmp_path, TODAY)
    assert victim.read_text(encoding="utf-8") == "intacto" and not (home / watch.GOOGLE_FILE).is_symlink()


def test_a_client_we_cannot_see_is_named(tmp_path):
    rental(tmp_path, "bl-b", "https://b.example")
    assert "sin acceso a Search Console: b.example" in _run(FakeGoogle({}), tmp_path, TODAY)


def _broken():
    raise watch.access.AccessError("withdrawn")


def test_a_customers_account_is_read_for_their_own_site_only(tmp_path):
    rental(tmp_path, "bl-a", "https://a.example")
    theirs = FakeGoogle({"sc-domain:a.example": (100, 100), "sc-domain:otra.example": (100, 10)})
    message = watch.run([("ours", lambda: FakeGoogle({}), ""), ("a.example", lambda: theirs, "a.example")],
                        tmp_path, TODAY)
    assert theirs.asked and set(theirs.asked) == {"sc-domain:a.example"} and "otra.example" not in message


def test_a_site_two_accounts_see_is_read_once_by_ours(tmp_path):
    service, owner = (FakeGoogle({"sc-domain:a.example": (100, 100)}) for _ in range(2))
    watch.run([("service", lambda: service, ""), ("owner", lambda: owner, ""), ("a.example", _broken, "a.example")],
              tmp_path, TODAY)
    assert service.asked and not owner.asked


def test_a_withdrawn_permission_is_named_and_the_rest_still_runs(tmp_path):
    ours = FakeGoogle({"sc-domain:a.example": (100, 100)})
    message = watch.run([("ours", lambda: ours, ""), ("tu cuenta de Google", _broken, "")], tmp_path, TODAY)
    assert message.startswith("✅") and "tu cuenta de Google (permiso retirado o caducado)" in message
    with pytest.raises(RuntimeError):
        watch.run([("tu cuenta de Google", _broken, "")], tmp_path, TODAY)


def test_who_the_watch_reads_as(tmp_path, monkeypatch):
    monkeypatch.setenv("GSC_SERVICE_ACCOUNT_B64", "clave")
    names = lambda: [(name, only) for name, _, only in watch.sources(tmp_path, ["a.example", "b.example"])]
    assert names() == [("cuenta de servicio", "")]
    watch.access.save(tmp_path, watch.access.OWNER, "r1")
    watch.access.save(tmp_path, "a.example", "r2")
    watch.access.save(tmp_path, "ya-no-es-cliente.example", "r3")
    watch.access.save(tmp_path, "owner-10", "r4")
    watch.access.save(tmp_path, "owner-2", "r5")
    assert names() == [("cuenta de servicio", ""), ("tu cuenta de Google", ""), ("tu cuenta de Google 2", ""),
                       ("tu cuenta de Google 10", ""), ("a.example", "a.example")]


def test_the_boot_script_ships_the_watch():
    boot = (ROOT / "docker" / "cont-init.d" / "03-biglobster-config").read_text(encoding="utf-8")
    assert "exec .venv/bin/python maintenance/search_console_watch.py" in boot


def test_the_key_reaches_the_cron_script_even_though_config_declares_it(tmp_path, monkeypatch):
    """The scheduler strips credentials from a script's env; this one names its own in config.yaml
    (mcp_servers.gsc), which must not make it one of those."""
    from hermes_cli.fork_ext.config_pins import GSC_SERVER
    from terminal_backends.local import build_subprocess_env

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("GSC_SERVICE_ACCOUNT_B64", "clave")
    (tmp_path / "config.yaml").write_text(json.dumps({"mcp_servers": {"gsc": GSC_SERVER}}), encoding="utf-8")
    assert build_subprocess_env(strip_launch_profile=True).get("GSC_SERVICE_ACCOUNT_B64") == "clave"


def test_without_a_key_the_run_fails_in_one_plain_line(tmp_path, monkeypatch, capsys):
    """Loads the real server module, so a rename there breaks this and not the Monday run."""
    for name in ("GSC_SERVICE_ACCOUNT_B64", "GSC_SERVICE_ACCOUNT_JSON"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert watch.main() == 1
    assert "no pudo empezar" in capsys.readouterr().out


def test_without_one_measurable_site_the_week_is_not_called_in_order(tmp_path):
    message = _run(FakeGoogle({"sc-domain:a.example": (1, 1)}), tmp_path, TODAY)
    assert "en orden" not in message and "ninguna web tiene todavía visibilidad" in message


def _changed(home, days_ago, url="https://a.example/servicios", number="c1", kind="titulo"):
    row = {"id": number, "fecha": (TODAY - timedelta(days=days_ago)).isoformat(), "url": url, "tipo": kind}
    path = home / watch.LEDGER_FILE
    rows = json.loads(path.read_text(encoding="utf-8"))["cambios"] if path.exists() else []
    path.write_text(json.dumps({"cambios": [*rows, row]}), encoding="utf-8")


class Raised(FakeGoogle):
    """A page that doubles from ``changed`` on while the rest of the site stays flat."""

    def __init__(self, changed):
        super().__init__({"sc-domain:a.example": (100, 100)})
        self.changed, self.filters = changed, []

    def __call__(self, method, path, body=None):
        answer = super().__call__(method, path, body)
        if body and body.get("dimensionFilterGroups") and body["dimensions"] == ["date"]:
            self.filters.append(body["dimensionFilterGroups"][0]["filters"][0]["expression"])
            for row in answer["rows"]:
                row["impressions"] = 40 if date.fromisoformat(row["keys"][0]) >= self.changed else 10
        return answer


def test_a_rentals_change_is_judged_once_by_us_and_reported(tmp_path):
    home = rental(tmp_path, "bl-a", "https://a.example")
    _changed(home, 40)
    _changed(home, 5, number="c2")
    _changed(home, 40, url="https://otro.example/x", number="c3")
    google = Raised(TODAY - timedelta(days=40))
    message = _run(google, tmp_path, TODAY)
    results = json.loads((home / watch.RESULTS_FILE).read_text(encoding="utf-8"))
    assert list(results["cambios"]) == ["c1"] and results["cambios"]["c1"]["resultado"] == "mejora"
    assert set(results["meses"]) == {"2026-09", "2026-10", "2026-11", "2026-12"}
    assert results["meses"]["2026-11"] == {"impresiones": 3000, "clics": 30}
    assert google.filters == [r"^https?://(www\.)?a\.example/servicios/?$"]
    assert "a.example: 1 cambios en 28 días. Medidos: 1 a mejor" in message
    _run(google, tmp_path, TODAY + timedelta(days=1))
    assert len(google.filters) == 1, "a verdict is final"


def test_a_planted_ledger_symlink_is_not_read(tmp_path):
    home = rental(tmp_path, "bl-a", "https://a.example")
    other = tmp_path / "otro.json"
    other.write_text(json.dumps({"cambios": [{"id": "c1", "fecha": "2026-11-01", "url": "https://a.example/", "tipo": "titulo"}]}),
                     encoding="utf-8")
    (home / watch.LEDGER_FILE).symlink_to(other)
    _run(FakeGoogle({"sc-domain:a.example": (100, 100)}), tmp_path, TODAY)
    assert not (home / watch.RESULTS_FILE).exists()


def test_a_planted_fifo_does_not_block_the_watch(tmp_path):
    home = rental(tmp_path, "bl-a", "https://a.example")
    watch.os.mkfifo(home / watch.LEDGER_FILE)
    assert watch.seo_changes(home) == []


def test_a_catalogue_rental_gets_the_products_google_shows_by_impressions(tmp_path):
    home = rental(tmp_path, "bl-a", "https://a.example")

    class Shop(FakeGoogle):
        def __call__(self, method, path, body=None):
            if body and body.get("dimensionFilterGroups"):
                pages = [("7-boli", 5), ("9-mapa", 40), ("7-boli.html", 50), ("343/", 900)]
                return {"rows": [{"keys": [f"https://a.example/productos/{p}"], "impressions": n} for p, n in pages]}
            return super().__call__(method, path, body)

    _run(Shop({"sc-domain:a.example": (100, 100)}), tmp_path, TODAY)
    assert json.loads((home / watch.PRODUCTS_FILE).read_text(encoding="utf-8"))["skus"] == ["7", "9"]
    assert "skus" not in json.loads((home / watch.GOOGLE_FILE).read_text(encoding="utf-8"))


def test_a_site_without_a_catalogue_gets_no_product_list(tmp_path):
    home = rental(tmp_path, "bl-a", "https://a.example")
    _run(FakeGoogle({"sc-domain:a.example": (100, 100)}), tmp_path, TODAY)
    assert (home / watch.GOOGLE_FILE).exists() and not (home / watch.PRODUCTS_FILE).exists()
