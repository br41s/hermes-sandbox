"""The daily figures of ``/control/metricas``: counted right, never a person's data, never a made-up 0."""
import hashlib
import hmac
import json
import time
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cron.fork_ext.run_days import DAY_ZONE
from hermes_cli import bl_chat_registry, bl_control_metrics as page, bl_control_project as one, bl_rental_webhook
from hermes_cli.bl_metrics import chats, collect, counter, figures, sources, store, visits

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
TODAY = date(2026, 12, 28)
SECRET = "s" * 40


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(bl_chat_registry.SECRET_ENV_VAR, SECRET)
    monkeypatch.setenv(bl_rental_webhook.SECRET_ENV_VAR, SECRET)
    for name in ("META_PAGE_ID", "META_PAGE_ACCESS_TOKEN", "META_IG_USER_ID",
                 "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN",
                 "GSC_SERVICE_ACCOUNT_B64", "GSC_SERVICE_ACCOUNT_JSON"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _customer(home, profile="bl-uno", url="https://www.uno.example", **env):
    folder = home / "profiles" / profile
    folder.mkdir(parents=True)
    lines = {"BL_SITE_URL": url, "CUSTOMER_NAME": "Uno S.L.", **env}
    (folder / ".env").write_text("".join(f"{k}={v}\n" for k, v in lines.items()), encoding="utf-8")


def _days(count, value, last=TODAY):
    return {(last - timedelta(days=n)).isoformat(): value for n in range(count)}


def _account(rows, seen=None):
    """Search Console for one site: ``rows`` for the days, and what each table asks goes to ``seen``."""
    def answer(_request, _prop, start, end, dimensions, limit, page=""):
        if dimensions == ["date"]:
            return rows
        if seen is not None:
            seen.append((dimensions[0], start.isoformat(), end.isoformat(), page))
        return {"query": [{"keys": ["mesas"], "clicks": 1, "impressions": 10, "position": 4.0}],
                "page": [{"keys": ["https://www.uno.example/blog/mesas/"], "clicks": 2, "impressions": 10, "position": 3.0},
                         {"keys": ["https://uno.example/blog/mesas"], "clicks": 1, "impressions": 30, "position": 7.0}]}.get(dimensions[0], [])

    return collect.Account(None, "sc-domain:x", answer)


def _write(home, host, series=None, followers=None, **noted):
    store.save(store.path(home, host), {"series": series or {}, "followers": followers or {}, "sources": noted})


# ── the store ───────────────────────────────────────────────────────────────

def test_a_deleted_message_does_not_lower_a_day_and_old_days_go():
    data, drop = {}, store.oldest("uno.example", TODAY)
    old = (TODAY - timedelta(days=store.KEEP_DAYS)).isoformat()
    store.add(data, "series", {"forms": {"2026-12-27": 3, old: 9}}, drop)
    store.add(data, "series", {"forms": {"2026-12-27": 1, "2026-12-28": 0}}, drop, keep_highest=True)
    assert data["series"]["forms"] == {"2026-12-27": 3, "2026-12-28": 0}
    store.add(data, "series", {"forms": {"2026-12-27": 1}}, drop)
    assert data["series"]["forms"]["2026-12-27"] == 1


@pytest.mark.parametrize("host", ["", "../x", "a/b", "A.example"])
def test_a_host_never_names_another_folder(home, host):
    with pytest.raises(ValueError):
        store.path(home, host)


# ── the sources ─────────────────────────────────────────────────────────────

def test_a_site_gives_counts_by_madrid_day_and_nothing_of_its_visitors():
    answers = {
        "/api/contact": {"messages": [
            {"id": 1, "name": "Ana", "email": "ana@x.example", "message": "hola", "created_at": "2026-12-27 23:30:00"},
            {"id": 2, "name": "Eva", "created_at": "2026-12-27 10:00:00"}, {"id": 3, "created_at": None}]},
        "/api/reservations": {"reservations": [{"total_cents": 1250, "created_at": "2026-12-28 09:00:00", "email": "ana@x.example"},
                                               {"total_cents": None, "created_at": "2026-12-28 09:00:00"}]}}
    found = sources.site(answers.__getitem__, TODAY)
    assert found["forms"]["2026-12-28"] == 1 and found["forms"]["2026-12-27"] == 1 and found["forms"]["2026-12-26"] == 0
    assert found["orders"]["2026-12-28"] == 2 and found["sales_eur"]["2026-12-28"] == 12.5
    assert len(found["forms"]) == sources.BACK_DAYS + 1
    assert "ana" not in json.dumps(found).lower()


def test_our_history_has_no_end_and_a_customers_does():
    long_ago = {"visits": {"2020-01-01": 1, "2026-12-28": 2}}
    for host, days in (("biglobster.top", 2), ("uno.example", 1)):
        data, drop = {}, store.oldest(host, TODAY)
        store.add(data, "series", long_ago, drop)
        for month in ("2020-01", "2026-12", store.RECENT):
            store.add_table(data, "pages", month, [["/", 1]], drop)
        assert (len(data["series"]["visits"]), len(data["tables"]["pages"])) == (days, days + 1), host


def test_a_month_is_added_up_while_its_days_are_kept_and_then_stays():
    data = {}
    store.add_daily(data, "pages", {"2026-11-01": {"/": [2]}, "2026-11-30": {"/": [3], "/a": [9]}, "2026-12-01": {"/": [1]}}, TODAY, "")
    assert data["tables"]["pages"] == {"2026-11": [["/a", 9], ["/", 5]], "2026-12": [["/", 1]]}
    store.add_daily(data, "pages", {"2027-01-20": {"/": [4]}}, date(2027, 1, 20), "")
    assert "2026-11-01" not in data["daily"]["pages"] and "2026-11-30" in data["daily"]["pages"]
    assert data["tables"]["pages"]["2026-11"] == [["/a", 9], ["/", 5]]


def test_the_products_of_each_order_are_read_once(home, monkeypatch):
    orders = [{"id": n, "created_at": "2026-12-27 10:00:00", "total_cents": 100, "status": "cancelled" if n == 1 else "pending"} for n in (1, 2)]
    asked = []

    def get(path):
        asked.append(path)
        item = {"product_name": "Mesa", "quantity": 2, "unit_price_cents": 4500}
        return {"/api/reservations": {"reservations": orders}, "/api/contact": {"messages": []}}.get(path) or {"customer_name": "Ana", "items": [item]}

    project = collect.Project(home, "uno.example", TODAY, NOW)
    for _ in range(2):
        project.products(get)
    assert project.data["daily"]["products"] == {"2026-12-27": {"Mesa": [4, 18000]}}
    assert sorted(path for path in asked if path[-1].isdigit()) == ["/api/reservations/1", "/api/reservations/2"]
    assert "Ana" not in json.dumps(project.data)
    assert sources.site(get, TODAY)["orders_cancelled"]["2026-12-27"] == 1


def test_googles_tables_ask_a_whole_month_only_once(home):
    seen, clicks = [], [{"keys": [day], "clicks": 3, "impressions": 40, "position": 6.0} for day in ("2026-11-20", "2026-12-25")]
    collect.Project(home, "uno.example", TODAY, NOW).google(_account(clicks, seen))
    project = collect.Project(home, "uno.example", TODAY, NOW)
    project.google(_account(clicks, seen))
    assert {(start, end) for _d, start, end, _p in seen} == {("2026-11-26", "2026-12-25"), ("2026-11-01", "2026-11-30"), ("2026-12-01", "2026-12-25")}
    tables = project.data["tables"]
    assert tables["google_articles"]["recent"] == [["/blog/mesas", 3, 40, 6.0]]  # one page, however Google writes it
    assert tables["google_queries"]["2026-12"] == [["mesas", 1, 10, 4.0]]
    before = len(seen)
    project.google(_account(clicks, seen))
    assert len(seen) == before  # once a day
    project.now = NOW + timedelta(days=1)
    project.google(_account(clicks, seen))
    assert "2026-11-01" not in {start for _d, start, _e, _p in seen[before:]}


def test_articles_come_from_the_site_and_ours_from_its_feeds():
    posts = [{"title": "Mesas", "slug": "mesas", "url": "/blog/mesas/", "status": "published", "created_at": "2026-12-26 10:00:00"},
             {"title": "Tables", "slug": "tables", "url": "/en/blog/tables/", "status": "published", "created_at": "2026-12-26 10:00:00", "translation_of": 1},
             {"title": "Borrador", "slug": "b", "url": None, "status": "draft", "created_at": "2026-12-26 10:00:00"}]
    found, series = sources.site_articles(lambda _path: {"posts": posts}, TODAY)
    assert found == {"/blog/mesas": {"titulo": "Mesas", "fecha": "2026-12-26"}}
    assert series == {"articles": {"2026-12-26": 1, "2026-12-27": 0, "2026-12-28": 0}}
    feed = ("<rss><channel><item><title>A &amp; B</title><link>https://biglobster.top{}/blog/a.html</link>"
            "<pubDate>Sat, 26 Dec 2026 00:00:00 GMT</pubDate></item></channel></rss>")
    ours, series = sources.own_articles(lambda url: feed.format("/es" if "/es/" in url else "").encode(), TODAY)
    assert set(ours) == {"/blog/a", "/es/blog/a"} and ours["/blog/a"]["titulo"] == "A & B"
    assert series["articles"]["2026-12-26"] == 2


def test_what_the_watcher_saw_goes_to_whose_it_is():
    days = {date(2026, 12, 27): {"sites": {"Uno": {"checked": 24, "down": 2, "host": "uno.example"}, "Dos": {"checked": 24, "down": 0, "host": "dos.example"}},
                                 "spend": {"main": 1.5, "auditor": 0.5, "bl-uno": 0.3}},
            date(2026, 12, 26): {"runs": {}}}
    assert sources.watched(days, "uno.example", lambda holder: holder == "bl-uno") == {
        "web_checked": {"2026-12-27": 24}, "web_down": {"2026-12-27": 2}, "ai_spend": {"2026-12-27": 0.3}}
    assert sources.watched(days, "biglobster.top", lambda holder: holder != "bl-uno") == {"ai_spend": {"2026-12-27": 2.0}}
    with pytest.raises(sources.NotCounted):
        sources.watched(days, "tres.example", lambda _holder: False)


def test_a_post_too_old_to_read_again_keeps_its_figures(home):
    project = collect.Project(home, "biglobster.top", TODAY, NOW)
    project.posts({"https://i/1": {"red": "instagram", "vistas": 5}, "https://i/2": {"red": "instagram", "vistas": 1}})
    project.posts({"https://i/2": {"red": "instagram", "vistas": 9}})
    assert [row["vistas"] for row in project.data["posts"].values()] == [5, 9]


def test_a_site_that_answers_something_else_is_a_failure_not_a_zero():
    with pytest.raises(sources.SourceError):
        sources.site(lambda path: {"error": "x"}, TODAY)


def test_google_stops_at_its_last_day_and_starts_at_its_first():
    rows = [{"keys": ["2026-12-20"], "clicks": 2, "impressions": 30}, {"keys": ["2026-12-25"], "clicks": 1, "impressions": 9}]
    found = sources.google(None, "sc-domain:x", TODAY, lambda *args: rows)
    assert found["google_clicks"] == {**_days(6, 0, date(2026, 12, 25)), "2026-12-20": 2, "2026-12-25": 1}
    assert sources.google(None, "sc-domain:x", TODAY, lambda *args: []) == {}


class Mailbox:
    """Gmail, as far as we use it."""

    def __init__(self, mails):
        self.mails, self.selected, self.fetched = mails, None, []

    def __call__(self, host, port, timeout):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def login(self, user, password):
        return "OK", []

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/Todos"']

    def select(self, folder, readonly):
        assert readonly
        self.selected = folder
        return "OK", []

    def search(self, _charset, *words):
        wanted = words[words.index("SUBJECT") + 1].strip('"')
        return "OK", [b" ".join(str(n).encode() for n, m in enumerate(self.mails) if wanted in m[1])]

    def fetch(self, ids, what):
        assert "BODY.PEEK[HEADER.FIELDS (SUBJECT FROM)]" in what  # never a body, never marked as read
        out = []
        for n in map(int, ids.split(",")):
            day, subject, sender = self.mails[n]
            out += [(f'{n} (INTERNALDATE "{day} +0000" BODY[] {{9}}'.encode(), f"Subject: {subject}\r\nFrom: {sender}\r\n\r\n".encode()), b")"]
        return "OK", out


OURS = "BigLobster <hola@biglobster.top>"
TEST = "TEST: el formulario funciona — BigLobster".replace("—", "-")


def test_our_own_notices_are_counted_from_their_subjects():
    box = Mailbox([
        ("20-Dec-2026 09:00:00", TEST, OURS), (" 5-Dec-2026 09:00:00", TEST, OURS), ("28-Dec-2026 09:00:00", TEST, OURS),
        ("27-Dec-2026 23:30:00", "Nuevo mensaje de contacto - Ana", OURS),
        ("27-Dec-2026 10:00:00", "Alta pagada - 129.99 EUR - ana@x.example", OURS),
        ("27-Dec-2026 11:00:00", "Alta pagada - 34.99 USD - eva@x.example", OURS),
        ("27-Dec-2026 12:00:00", "Re: Nuevo mensaje de contacto - Ana", OURS),
        ("27-Dec-2026 12:00:00", "Alta pagada - 999.00 EUR - x", "Otro <otro@x.example>"),
    ])
    found = sources.own_notices("u", "p", TODAY, box)
    assert box.selected == '"[Gmail]/Todos"'
    assert min(found["forms"]) == "2026-12-05"
    assert found["forms"]["2026-12-28"] == 1 and sum(found["forms"].values()) == 1
    assert found["orders"]["2026-12-27"] == 2
    assert found["sales_eur"]["2026-12-27"] == 129.99 and found["sales_usd"]["2026-12-27"] == 34.99
    assert "example" not in json.dumps(found)


def test_a_mailbox_our_web_does_not_write_to_never_reads_as_no_orders():
    box = Mailbox([("20-Dec-2026 09:00:00", TEST, OURS)])
    with pytest.raises(sources.SourceError, match="no llegan"):
        sources.own_notices("u", "p", TODAY, box)


def test_a_sites_own_counter_keeps_the_days_it_was_off_unknown():
    answer = {"enabled": True, "days": [{"day": "2026-12-20", "visits": 4, "pageviews": 9}, {"day": "2026-12-28", "visits": 0, "pageviews": 0}]}
    assert sources.visits({"/api/visits": answer}.get) == {
        "2026-12-20": ({"visits": 4, "pageviews": 9}, {}), "2026-12-28": ({"visits": 0, "pageviews": 0}, {})}


def test_a_site_without_the_counter_is_not_a_broken_one(home, monkeypatch):
    def older(_path):
        raise RuntimeError("HTTP 404 from https://uno.example/api/visits: <html>")

    for get in (older, lambda _path: {"enabled": False, "days": []}):
        with pytest.raises(sources.NotCounted):
            sources.visits(get)

    def down(_path):
        raise RuntimeError("HTTP 502 from https://uno.example/api/visits: ")

    with pytest.raises(RuntimeError, match="502"):
        sources.visits(down)

    _customer(home, BL_SITE_PANEL_PASSWORD="x")
    monkeypatch.setattr(collect, "_google", lambda _home: {})
    lists = {"/api/contact": {"messages": []}, "/api/reservations": {"reservations": []}}
    monkeypatch.setattr(collect, "_site_reader", lambda *_a: lambda path: lists[path] if path in lists else older(path))
    collect.collect(home, NOW)
    data = store.load(home, "uno.example")
    assert data["sources"]["site"] == {"at": NOW.isoformat(), "error": ""}  # orders and forms go on
    assert "visits" not in data["sources"]
    customer = page.render(NOW.timestamp(), home).split("Uno S.L.")[1]
    assert "no tiene encendido el contador" in _tile(customer, "Visitas a la web")


# ── the collection ──────────────────────────────────────────────────────────

def test_one_source_down_costs_only_its_own_figures(home, monkeypatch):
    _customer(home, BL_SITE_PANEL_PASSWORD="x")
    _customer(home, "bl-dos", "https://dos.example")  # WordPress: no panel of ours
    monkeypatch.setattr(collect, "_google", lambda _home: {host: _account([{"keys": ["2026-12-25"], "clicks": 5}])
                                                           for host in ("uno.example", "exclient.example")})

    def broken(*_args):
        raise RuntimeError("401 for https://uno.example?token=secret")

    monkeypatch.setattr(collect, "_site_reader", broken)
    collect.collect(home, NOW)
    data = store.load(home, "uno.example")
    assert data["series"]["google_clicks"] == {"2026-12-25": 5}
    assert data["sources"]["site"] == {"error": "RuntimeError"}  # the cause, never the text
    assert data["sources"]["google"] == {"at": NOW.isoformat(), "error": ""}
    assert store.load(home, "dos.example")["sources"] == {}
    assert store.hosts(home) == ["biglobster.top", "dos.example", "uno.example"]  # not the site of one who left


def test_a_site_two_profiles_claim_gets_no_file(home, monkeypatch):
    _customer(home)
    _customer(home, "bl-dos", "https://uno.example")
    monkeypatch.setattr(collect, "_google", lambda _home: {})
    collect.collect(home, NOW)
    assert store.hosts(home) == ["biglobster.top"]


def test_it_works_once_every_six_hours(home, monkeypatch):
    runs = []
    monkeypatch.setattr(collect, "collect", lambda *args: runs.append(1))
    for _ in range(2):
        assert collect.main(["--if-due"]) == 0
    assert len(runs) == 1
    assert collect.due(home, time.time() + 6 * 3600)
    collect.main([])
    assert len(runs) == 2


@pytest.mark.parametrize("url", ["http://uno.example", "https://127.0.0.1", "https://localhost"])
def test_a_rental_cannot_point_us_inside(url):
    with pytest.raises(sources.SourceError):
        collect._site_reader(url, "p", "k")


# ── the chats ───────────────────────────────────────────────────────────────

def _post(body, secret=SECRET, signed=None):
    app = FastAPI()
    app.include_router(chats.router)
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    stamp = int(time.time())
    message = f"{stamp}.POST.{chats.STATS_PATH}.{hashlib.sha256(signed or raw).hexdigest()}"
    digest = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    return TestClient(app).post(chats.STATS_PATH, content=raw, headers={bl_chat_registry.SIGNATURE_HEADER: f"t={stamp},v1={digest}"})


def test_the_bot_reports_and_a_quiet_day_is_a_zero(home):
    today = datetime.now(UTC).date().isoformat()
    body = {"accounts": [{"site": "https://www.uno.example/", "days": {today: {"web": 2, "whatsapp": 1}}}]}
    assert _post(body).status_code == 200
    series = store.load(home, "uno.example")["series"]
    assert series["chats_web"] == {today: 2} and series["chats_instagram"] == {today: 0}


def test_only_the_bot_may_report(home):
    body = {"accounts": []}
    assert _post(body, secret="x" * 40).status_code == 401
    assert _post(body, signed=b"another body").status_code == 401
    assert not (home / store.FOLDER).exists()


@pytest.mark.parametrize("body", [
    b"no", [], {"accounts": [{"site": "../../etc", "days": {}}]}, {"accounts": [{"site": "https://a.example", "days": {"ayer": {}}}]},
    {"accounts": [{"site": "https://a.example", "days": {"2026-12-28": {"web": -1}}}]},
    {"accounts": [{"site": "https://a.example", "days": {"2026-12-28": {"web": True}}}]},
])
def test_a_report_that_makes_no_sense_stores_nothing(home, body):
    assert _post(body).status_code == 400
    assert not (home / store.FOLDER).exists()


# ── the visits of our own web ───────────────────────────────────────────────

ONE, TWO = "a" * 16, "b" * 16


def _report(instance, days, secret=SECRET, signed=None):
    app = FastAPI()
    app.include_router(visits.router)
    raw = json.dumps({"instance": instance, "days": days}).encode()
    stamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), f"{stamp}.".encode() + (signed or raw), hashlib.sha256).hexdigest()
    return TestClient(app).post(visits.VISITS_PATH, content=raw, headers={"X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={digest}"}).status_code


def _seen(count, pages=9):
    return {"visits": count, "pageviews": pages}


def test_a_repeated_report_never_counts_twice_and_a_restart_adds_up(home):
    today = datetime.now(UTC).astimezone(DAY_ZONE).date().isoformat()
    for instance, count in ((ONE, 3), (ONE, 5), (ONE, 5), (TWO, 0), (TWO, 2)):
        assert _report(instance, {today: _seen(count)}) == 200
    data = store.load(home, "biglobster.top")
    assert data["series"] == {"visits": {today: 7}, "pageviews": {today: 18}}
    assert data["sources"]["visits"]["error"] == ""


def test_where_visits_come_from_and_which_pages_add_up_too(home):
    today = datetime.now(UTC).astimezone(DAY_ZONE).date().isoformat()
    day = {**_seen(3), "sources": {"google": 2, "direct": 1}, "devices": {"mobile": 3}, "pages": {"/": 5, "/a": 1}}
    for instance in (ONE, ONE, TWO):
        assert _report(instance, {today: day}) == 200
    data = store.load(home, "biglobster.top")
    assert data["series"]["from_google"] == {today: 4} and data["series"]["from_ai"] == {today: 0} and data["series"]["device_mobile"] == {today: 6}
    assert data["tables"]["pages"] == {today[:7]: [["/", 10], ["/a", 2]]}


def test_a_closed_day_keeps_its_sum(home):
    first, later = datetime(2026, 12, 1, 12, tzinfo=UTC), datetime(2026, 12, 20, 12, tzinfo=UTC)
    def seen(count):
        return counter.read_day(_seen(count))

    visits._store(ONE, {"2026-12-01": seen(4)}, first)
    visits._store(TWO, {"2026-12-01": seen(1), "2026-12-20": seen(2), "2027-01-01": seen(8)}, later)
    assert store.load(home, "biglobster.top")["series"]["visits"] == {"2026-12-01": 4, "2026-12-20": 2}
    assert set(store.read(store.path(home, "biglobster.top", store.VISITS))["instances"]) == {"2026-12-20"}


def test_only_our_web_may_report_visits(home, monkeypatch):
    assert _report(ONE, {}, secret="x" * 40) == 401
    assert _report(ONE, {}, signed=b"another body") == 401
    monkeypatch.delenv(bl_rental_webhook.SECRET_ENV_VAR)
    assert _report(ONE, {}, secret="") == 401
    assert not (home / store.FOLDER).exists()


@pytest.mark.parametrize(("instance", "days"), [
    ("../x", {}), (None, {}), (ONE, []), (ONE, {"hoy": _seen(1)}), (ONE, {"2026-12-28": _seen(-1)}), (ONE, {"2026-12-28": _seen(True)}),
    (ONE, {"2026-12-28": {"visits": 1}}), (ONE, {"2026-12-28": {**_seen(1), "sources": {"google": -1}}}), (ONE, {"2026-12-28": {**_seen(1), "sources": []}}),
    (ONE, {"2026-12-28": {**_seen(1), "pages": {"javascript:x": 1}}}), (ONE, {"2026-12-28": {**_seen(1), "pages": ["/"]}}), (ONE, {f"2026-12-{n:02}": _seen(1) for n in range(1, 12)}),
])
def test_a_visits_report_that_makes_no_sense_stores_nothing(home, instance, days):
    assert _report(instance, days) == 400
    assert not (home / store.FOLDER).exists()


# ── the page ────────────────────────────────────────────────────────────────

FRESH = {"at": NOW.isoformat(), "error": ""}


def _tile(html, title):
    return next(part for part in html.split('<a class="tile') if f"<span>{title}</span>" in part)


def test_each_project_shows_its_month_against_the_one_before(home):
    _customer(home)
    _write(home, "uno.example", {"orders": _days(30, 2) | _days(30, 1, TODAY - timedelta(days=30)), "sales_eur": _days(30, 41.15),
                                 "forms": _days(5, 0)}, site=FRESH)
    html = page.render(NOW.timestamp(), home)
    assert "BigLobster" in html and "Uno S.L." in html
    orders = _tile(html, "Pedidos").split("</a>")[0]
    customer = html.split("Uno S.L.")[1]
    orders = _tile(customer, "Pedidos")
    assert "<b>60</b>" in orders and "1.234,50 €" in orders and "+100 % · antes 30" in orders
    assert "<b>0</b>" in _tile(customer, "Contactos por correo") and "antes" not in _tile(customer, "Contactos por correo")


def test_what_nobody_counts_says_why_and_is_never_a_zero(home):
    _customer(home)
    html = page.render(NOW.timestamp(), home)
    assert "Aún no se ha recogido ninguna cifra" in html
    assert "<b>0</b>" not in html
    ours, theirs = html.split("Uno S.L.")
    assert "aún no ha enviado cifras" in _tile(ours, "Visitas a la web")
    assert "no tiene encendido el contador" in _tile(theirs, "Visitas a la web")
    assert "no están conectadas" in _tile(theirs, "Redes sociales")


def test_a_source_that_broke_or_stopped_is_said_beside_its_old_figure(home):
    _customer(home)
    _write(home, "uno.example", {"google_clicks": _days(40, 1), "orders": _days(40, 1), "forms": _days(40, 1)},
           google={"at": "2026-12-20T10:00:00+00:00", "error": ""}, site={"at": "2026-12-27T10:00:00+00:00", "error": "<b>malo"})
    html = page.render(NOW.timestamp(), home).split("Uno S.L.")[1]
    assert "sin actualizar desde el 20/12" in _tile(html, "Clics desde Google")
    assert "no se pudo leer (&lt;b&gt;malo)" in _tile(html, "Pedidos") and "<b>30</b>" in _tile(html, "Pedidos")


def test_figures_that_come_late_are_counted_up_to_their_last_day(home):
    found = figures.total(figures.Project("x", "x", {"series": {"google_clicks": _days(60, 1, date(2026, 12, 25))}}), ("google_clicks",), figures.lately(TODAY))
    assert (found.value, found.before, found.days) == (30, 30, 30)
    old = figures.Project("x", "x", {"series": {"google_clicks": _days(5, 1, date(2026, 10, 1))}})
    assert figures.total(old, ("google_clicks",), figures.lately(TODAY)).value is None


def test_the_page_of_a_project_draws_each_day_and_its_networks(home):
    _write(home, "biglobster.top", {"visits": _days(10, 7), "instagram_reach": _days(28, 100)},
           {"instagram": {"2026-12-27": 1200, "2026-12-28": 1234}, "youtube": {"2026-12-28": 50}}, visits=FRESH, meta=FRESH, youtube=FRESH)
    html = one.render(NOW.timestamp(), home, "biglobster.top")
    visits = html.split('id="visits"')[1].split("<h2")[0]
    assert visits.count('class="none"') == 20 and visits.count("/control/dia?fecha=") == 30
    assert "<b>70</b> en 30 días · solo 10 días con datos" in visits
    assert "<h3>Instagram</h3><p><b>1.234</b> · +34 desde el 27/12</p>" in html
    assert "1.284" in _tile(page.render(NOW.timestamp(), home), "Seguidores en redes")
    assert one.render(NOW.timestamp(), home, "otro.example") is None


def test_an_unreadable_file_is_said_and_does_not_break_the_page(home):
    _customer(home)
    store.save(store.path(home, "uno.example"), {})
    store.path(home, "uno.example").write_text("{", encoding="utf-8")
    assert "no se pueden leer sus datos" in page.render(NOW.timestamp(), home)


def test_a_project_shows_everything_it_has_and_escapes_it(home):
    _customer(home)
    data = {"series": {"visits": _days(30, 10), "pageviews": _days(30, 25), "from_google": _days(3, 2), "from_direct": _days(3, 2), "device_mobile": _days(3, 4),
                       "google_clicks": _days(30, 2), "google_impressions": _days(30, 100), "google_rank": _days(30, 730),
                       "orders": _days(30, 1), "orders_cancelled": _days(3, 1), "sales_eur": _days(30, 50), "forms": _days(30, 0),
                       "articles": _days(2, 1), "ai_spend": _days(2, 0.25), "web_checked": _days(30, 24), "web_down": {**_days(30, 0), "2026-12-20": 6}},
            "tables": {"google_queries": {"recent": [["<b>mesas", 4, 90, 7.2]]}, "google_countries": {"recent": [["prt", 1, 9, 3.0], ["zzz", 0, 1, 80.0]]},
                       "google_articles": {"recent": [["/blog/a", 3, 40, 6.0]], "2026-11": [["/blog/a", 5, 9, 6.0]], "2026-12": [["/blog/a", 3, 9, 6.0]]}},
            "daily": {"pages": {"2026-12-28": {"/caf%C3%A9": [7]}, "2026-10-01": {"/vieja": [70]}}, "products": {"2026-12-01": {"Mesa <i>": [2, 9000]}}},
            "articles": {"/blog/a": {"titulo": "A <script>", "fecha": "2026-11-02"}, "/blog/b": {"titulo": "B", "fecha": "2026-12-02"}},
            "sources": {name: FRESH for name in ("google", "site", "visits", "articles", "watch")}}
    store.save(store.path(home, "uno.example"), data)
    html = one.render(NOW.timestamp(), home, "uno.example")
    for words in ("750 páginas vistas", "2,5 páginas por visita", "pulsan el 2 %", "posición media 7,3", "50,00 € por pedido", "cancelados: 3",
                  "10 pedidos por cada 100 visitas", "&lt;b&gt;mesas", "Portugal", "ZZZ", "/café", "Mesa &lt;i&gt;", "90,00 €", "A &lt;script&gt;",
                  "En total: 2; 1 aún sin ningún clic", "0,50 $", "1 día con alguna caída", "contestó el 99,1 % de las veces", "6 · 50 %"):
        assert words in html, words
    assert "vieja" not in html and "<script" not in html
    assert '<td>02/11/2026</td><td>3</td><td>8</td>' in html


def test_a_month_and_the_view_by_months(home):
    _write(home, "biglobster.top", {"visits": _days(40, 2), "sales_eur": _days(40, 1.5), "orders": _days(40, 1)}, visits=FRESH, notices=FRESH)
    html = one.render(NOW.timestamp(), home, "biglobster.top", "2026-11")
    assert "<b>24</b> en noviembre de 2026 · solo 12 días con datos" in html
    assert html.count('class="none"') >= 18 and "Diciembre de 2026</a>" in html
    months = one.render(NOW.timestamp(), home, "biglobster.top", view="meses")
    assert "noviembre de 2026: 24 (solo 12 días con datos)" in months and "diciembre de 2026: 42,00 €" in months
    assert "proyecto=biglobster.top&amp;mes=2026-11#orders" in months
    for wrong in ("2027-01", "2026-13", "x", "2026-1"):
        assert one.render(NOW.timestamp(), home, "biglobster.top", wrong) is None


def test_the_networks_show_each_post_and_the_followers(home):
    posts = {"https://i/1": {"red": "instagram", "fecha": "2026-12-20", "texto": "Hola <b>", "alcance": 90, "vistas": 120, "likes": 3, "comentarios": 0},
             "https://y/2": {"red": "youtube", "fecha": "2026-12-21", "texto": "Vídeo", "vistas": 50, "segundos": 21, "porcentaje": 60.5},
             "https://i/3": {"red": "instagram", "fecha": "2026-10-01", "texto": "Antigua", "vistas": 1}}
    store.save(store.path(home, "biglobster.top"), {
        "series": {"youtube_views": _days(5, 10), "youtube_seconds": _days(5, 250), "youtube_percent": _days(5, 505)},
        "followers": {"instagram": {"2026-12-27": 12, "2026-12-28": 10}}, "posts": posts, "sources": {"meta": FRESH, "youtube": FRESH}})
    html = one.render(NOW.timestamp(), home, "biglobster.top")
    assert "25 segundos de media" in html and "ven el 50,5 % del vídeo" in html and "−2 desde el 27/12" in html
    assert "Hola &lt;b&gt;</a></td><td>20/12/2026</td><td>90</td><td>120</td><td>3</td><td>—</td><td>0</td><td>—</td>" in html
    assert "Antigua" not in html and "Antigua" in one.render(NOW.timestamp(), home, "biglobster.top", "2026-10")
