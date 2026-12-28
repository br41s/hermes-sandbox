"""BigLobster's SEO brief: what counts as work, what is left alone, and what the week's report says."""

import importlib.util
import json
import subprocess
import sys
from contextlib import nullcontext
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("seo_brief", ROOT / "onsite-seo" / "seo_brief.py")
brief = importlib.util.module_from_spec(spec)
sys.modules["seo_brief"] = brief
spec.loader.exec_module(brief)
learning, page_review = brief.learning, brief.page_review

TODAY = date(2026, 12, 26)
SITE = brief.SITE
SELL, POST, HUB = f"{SITE}/agents/chat.html", f"{SITE}/blog/chat.html", f"{SITE}/pricing.html"


def days_ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def page(title="Un title propio", text="", links=(), description="Una descripción", words=600):
    raw = {"links": [(link, "", "") for link in links], "alternates": []}
    return {"title": title, "description": description, "main_text": text, "main_words": words,
            "internal": set(links), "raw": raw, "canonical": "", "robots": "", "jsonld": [], "alternates": [],
            "detail": page_review.read(f"<html lang=en><main><h1>{title}</h1><p>{text}</p></main>")}


def make_site(**changes):
    pages = {SELL: page("Chat"), POST: page("Artículo", links=[HUB]), HUB: page("Precios", links=[SELL, POST])}
    sources = {SELL: brief.Source("site/en/agents/chat.html", "en"),
               POST: brief.Source("site/en/blog/chat.html", "en", "P3"),
               HUB: brief.Source("site/en/pricing.html", "en")}
    pages[SELL]["main_text"], pages[POST]["main_text"] = "Un chat para tu web", "Cómo elegir un chat"
    return brief.Site(**{"pages": pages, "sources": sources, "hubs": {HUB: "P5"}, "index": {}, **changes})


def outside(state="Crawled - currently not indexed"):
    return {"dentro": False, "estado": state, "visto": days_ago(0), "cambios": [[days_ago(40), False]]}


def record(url, days, kind=brief.CONTENIDO, **more):
    return {"id": f"{url}{days}", "fecha": days_ago(days), "tipo": kind, "url": url, "editada": url,
            "texto": "seo(contenido): explica los límites del chat", **more}


# ── reading the repo ────────────────────────────────────────────────────────

@pytest.mark.parametrize(("patch", "expected"), [
    ('-  "title": "Viejo",\n+  "title": "Nuevo",', brief.TITULO),
    ('-  "description": "Vieja",\n+  "description": "Nueva",', brief.DESCRIPCION),
    ('-<p>Mira el chat</p>\n+<p>Mira el <a href="/agents/chat.html">chat</a></p>', brief.ENLACES),
    ("+<p>Cuando el chat no sabe la respuesta avisa a una persona.</p>", brief.CONTENIDO),
    ('-<img src="/a.jpg">\n+<img src="/a.jpg" fetchpriority="high">', brief.TECNICO),
    ('-  "title": "Viejo",\n+  "title": "Nuevo",\n+<p>Texto nuevo.</p>', brief.MIXTO),
    ('-  "dateModified": "2026-01-01",\n+  "dateModified": "2026-02-01",', brief.TECNICO),
])
def test_the_diff_says_what_kind_of_change_it_was(patch, expected):
    assert brief.read_patch(f"a/site/x.html b/site/x.html\n--- a/x\n+++ b/x\n{patch}")[0] == expected


def test_many_words_around_a_link_are_new_content():
    text = "palabra " * 60
    assert brief.read_patch(f'+<p>{text}<a href="/x.html">x</a></p>')[0] == brief.CONTENIDO


@pytest.fixture
def repo(tmp_path):
    """A clone of biglobster whose own files are behind ``origin/main``, as the shared checkout is."""
    origin, clone = tmp_path / "origin", tmp_path / "clone"

    def git(where, *args, author="Persona <p@example.com>"):
        name, email = author[:-1].split(" <")
        subprocess.run(["git", "-C", str(where), "-c", f"user.name={name}", "-c", f"user.email={email}", *args],
                       check=True, capture_output=True)

    def write(path, permalink, body, **meta):
        target = origin / path
        target.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps({"permalink": permalink, **meta}, indent=2)
        target.write_text(f"---json\n{data}\n---\n{body}\n", encoding="utf-8")

    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    write("site/en/agents/chat.html", "/agents/chat.html", "<p>Chat</p>", title="Chat")
    write("site/en/blog/chat.html", "/blog/chat.html", "<p>Mira el chat</p>", title="Art", pillar="P3")
    write("site/old.html", False, "<p>x</p>")
    (origin / "site/_data").mkdir()
    (origin / "site/_data/topics.json").write_text(
        json.dumps({"pillars": [{"id": "P5", "hubs": {"en": ["/pricing.html"], "es": []}}]}), encoding="utf-8")
    (origin / "site/_data/langmap.json").write_text(
        json.dumps({"enToEs": {"/blog/chat.html": "/es/blog/chat.html"}}), encoding="utf-8")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "seo(todo): commit de una persona")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    write("site/en/blog/chat.html", "/blog/chat.html", '<p>Mira el <a href="/agents/chat.html">chat</a></p>',
          title="Art", pillar="P3")
    git(origin, "commit", "-qam", "seo(enlaces): enlaza el chat", author="Hermes <hermes@agent.local>")
    write("site/en/agents/chat.html", "/agents/chat.html", "<p>Chat con infografía</p>", title="Chat")
    git(origin, "commit", "-qam", "feat(infographic): x", author="Hermes <hermes@agent.local>")
    write("site/en/agents/chat.html", "/agents/chat.html", '<p>Otro <a href="/blog/chat.html">chat</a></p>', title="Nuevo")
    git(origin, "commit", "-qam", "seo(revision): di qué pasa de noche\n\nReglas: clara, ejemplo",
        author="Hermes <hermes@agent.local>")
    return clone


def test_only_the_seo_agents_commits_count_and_a_link_is_credited_to_its_target(repo, monkeypatch):
    # The fixture's origin is a folder; production allows network transports only.
    subprocess.run(["git", "-C", str(repo), "fetch", "-q", "origin"], check=True)
    with brief.fresh_copy(repo) as (copy, current):
        sources = brief.read_sources(copy)
        assert brief.read_hubs(copy) == {HUB: "P5"}
        assert brief.read_twins(copy)[f"{SITE}/es/blog/chat.html"] == POST
    assert not current, "a transport outside https/ssh is refused, and the last fetched copy is used"
    assert set(sources) == {SELL, POST} and sources[POST].pillar == "P3" and sources[SELL].lang == "en"
    assert set(brief.last_edits(repo, sources, date(2020, 1, 1))) == {SELL, POST}
    change, review = brief.read_changes(repo, sources, date(2020, 1, 1))
    assert (review["tipo"], review["url"], review["reglas"]) == (brief.REVISION, SELL, ["clara", "ejemplo"])
    assert "reglas" not in change
    assert (change["tipo"], change["url"], change["editada"]) == (brief.ENLACES, SELL, POST)


# ── choosing ────────────────────────────────────────────────────────────────

def test_a_page_google_never_read_needs_links_and_one_it_read_needs_something_to_say():
    unread = make_site(index={SELL: outside("URL is unknown to Google")})
    (task,) = brief.index_tasks(unread)
    assert task.kind == brief.ENLACES and POST in task.facts[0], "it is offered a page that does not link to it yet"
    pages = {f"{SITE}/blog/{n}.html": page(links=[SELL]) for n in range(brief.WELL_LINKED)}
    sources = {url: brief.Source("x", "en") for url in pages}
    base = make_site()
    read = make_site(pages={**base.pages, **pages}, sources={**base.sources, **sources}, index={SELL: outside()})
    (task,) = brief.index_tasks(read)
    assert task.kind == brief.CONTENIDO


def test_a_link_is_offered_from_pages_about_the_subject_not_from_passing_mentions():
    guide, about, passing = (f"{SITE}/blog/{name}.html" for name in ("whatsapp-leads-guide", "whatsapp-price", "seo"))
    pages = {guide: page("WhatsApp leads guide"), about: page("WhatsApp price change", "whatsapp price " * 40),
             passing: page("SEO", "google search results " * 100 + "whatsapp"), HUB: page("Pricing", "plans " * 300)}
    site = make_site(pages=pages, sources={url: brief.Source("x", "en") for url in pages})
    assert brief.link_sources(site, guide) == [about]
    site.pages[passing]["main_text"] = "guide " * 40
    assert brief.link_sources(site, guide) == [about], "a generic word of the title is not the subject"


def test_a_page_edited_since_google_read_it_waits_for_google():
    pages = {f"{SITE}/blog/{n}.html": page(links=[SELL]) for n in range(brief.WELL_LINKED)}
    base = make_site()
    read = make_site(pages={**base.pages, **pages}, sources={**base.sources, **{u: brief.Source("x", "en") for u in pages}},
                     index={SELL: {**outside(), "leida": days_ago(4)}})
    assert brief.index_tasks(read)
    read.edited = {SELL: days_ago(2)}
    assert brief.index_tasks(read) == []
    few = make_site(index={SELL: {**outside(), "leida": days_ago(4)}}, edited=read.edited)
    assert [task.kind for task in brief.index_tasks(few)] == [brief.ENLACES], "links to it do not wait"


def test_a_change_to_the_whole_site_is_not_an_edit_of_each_page(repo, monkeypatch):
    subprocess.run(["git", "-C", str(repo), "fetch", "-q", "origin"], check=True)
    with brief.fresh_copy(repo) as (copy, _current):
        sources = brief.read_sources(copy)
    monkeypatch.setattr(brief, "WIDE_COMMIT", 1)
    assert set(brief.last_edits(repo, sources, date(2020, 1, 1))) == {SELL, POST}
    monkeypatch.setattr(brief, "WIDE_COMMIT", 0)
    assert brief.last_edits(repo, sources, date(2020, 1, 1)) == {}


def test_the_report_shows_a_fall_that_two_bad_months_would_hide():
    state = {"meses": {"2026-10": 1053, "2026-11": 36}, "totales": {"impresiones": 55}}
    assert "1053 veces en octubre, 55 en los últimos 28 días (−95 %)" in brief.fall(state)
    assert brief.fall({**state, "totales": {"impresiones": 900}}) is None
    assert brief.fall({"meses": {"2026-10": 40}, "totales": {"impresiones": 3}}) is None


def test_only_whole_months_are_compared():
    rows = [{"keys": [days_ago(n)], "impressions": 1} for n in range(3, 3 + brief.MONTHS_DAYS)]
    months = brief.Google(lambda *_a: {"rows": rows}, TODAY).months()
    assert months["2026-11"] == 30 and "2026-12" not in months and min(months) == "2026-07"


@pytest.mark.parametrize("entry", [
    {"dentro": True, "estado": "Submitted and indexed", "cambios": []},
    outside("Excluded by 'noindex' tag"),
])
def test_a_page_in_google_or_left_out_on_purpose_is_not_work(entry):
    assert brief.index_tasks(make_site(index={SELL: entry})) == []


def test_a_search_is_work_only_when_the_page_does_not_answer_it():
    def tasks(query, text, position=18.0):
        site = make_site(queries=[{"url": POST, "query": query, "impressions": 30, "clicks": 0, "position": position}])
        site.pages[POST]["main_text"] = text
        return brief.query_tasks(site)

    (task,) = tasks("cuánto cuesta un chat `web`", "Un chat para tu web")
    assert "cuesta" in task.facts[0] and "`" not in task.reason
    assert tasks("chat web", "Un chat para tu web") == []
    assert tasks("precio biglobster", "Un chat") == []
    assert tasks("cuánto cuesta un chat", "Un chat", position=2.0) == []


def test_a_first_page_result_nobody_clicks_needs_a_title():
    def tasks(clicks, position=2.0):
        row = {"impressions": 200, "clicks": clicks, "position": position}
        return brief.title_tasks(make_site(traffic={POST: row}))

    assert [task.kind for task in tasks(1)] == [brief.TITULO]
    assert tasks(20) == [] and tasks(0, position=30.0) == []


def test_a_dead_address_is_work_only_with_a_clear_destination():
    site = make_site(dead=[{"url": f"{SITE}/a.html", "impressions": 9, "destino": SELL},
                           {"url": f"{SITE}/b.html", "impressions": 9, "destino": None}])
    assert [task.url for task in brief.dead_tasks(site)] == [f"{SITE}/a.html"]


def test_a_page_being_measured_is_left_alone_but_a_broken_link_is_not():
    records = {"1": record(SELL, 10)}
    tasks = [brief.Task(brief.CONTENIDO, SELL, "", "", 80), brief.Task(brief.TITULO, HUB, "", "", 40),
             brief.Task(brief.TECNICO, SELL, "", "", 100, always=True)]
    assert [t.url for t in brief.choose(tasks[:2], records, {}, TODAY)] == [HUB]
    assert [t.kind for t in brief.choose(tasks, records, {}, TODAY)] == [brief.TECNICO, brief.TITULO]
    assert [t.url for t in brief.choose(tasks[:2], {"1": record(SELL, 40)}, {}, TODAY)] == [SELL, HUB]


def test_at_most_two_tasks_one_per_page_and_an_ignored_one_rests():
    tasks = [brief.Task(brief.CONTENIDO, url, "", "", score) for url, score in ((SELL, 9), (SELL, 8), (POST, 7), (HUB, 6))]
    assert [t.url for t in brief.choose(tasks, {}, {}, TODAY)] == [SELL, POST]
    twice = {f"{brief.CONTENIDO}:{SELL}": [days_ago(2), days_ago(1)]}
    assert [t.url for t in brief.choose(tasks, {}, twice, TODAY)] == [POST, HUB]


def test_what_was_learned_changes_what_is_proposed():
    tasks = [brief.Task(brief.TITULO, SELL, "", "", 60), brief.Task(brief.CONTENIDO, HUB, "", "", 55)]
    assert [t.kind for t in brief.choose(tasks, {}, {}, TODAY)] == [brief.TITULO, brief.CONTENIDO]
    bad = {str(n): record(f"{POST}{n}", 60 + n, brief.TITULO, resultado=learning.EMPEORA) for n in range(4)}
    assert [t.kind for t in brief.choose(tasks, bad, {}, TODAY)] == [brief.CONTENIDO]
    good = {str(n): record(f"{POST}{n}", 60 + n, resultado=learning.MEJORA) for n in range(2)}
    assert brief.choose(tasks, good, {}, TODAY)[0].kind == brief.CONTENIDO


# ── judging ─────────────────────────────────────────────────────────────────

def judge(index, others=()):
    records = {"1": record(SELL, 40)}
    index = {SELL: index, **{f"{SITE}/{n}.html": entry for n, entry in enumerate(others)}}
    brief.judge_changes(records, [], {}, index, TODAY)
    return records["1"]["resultado"]


def moves(*states):
    return {"cambios": [[days_ago(day), state] for day, state in states]}


def test_without_visits_the_index_decides_and_only_if_we_knew_it_before():
    entered, still_out = moves((60, False), (20, True)), moves((60, False))
    assert judge(entered) == learning.MEJORA
    assert judge(entered, [still_out, still_out, still_out]) == learning.MEJORA
    assert judge(entered, [entered, entered, still_out]) == learning.NEUTRAL, "Google was taking everything in"
    assert judge(still_out) == learning.NEUTRAL
    assert judge(moves((60, True), (20, False))) == learning.EMPEORA
    assert judge(moves((20, True))) == learning.SIN_DATOS, "nobody had asked Google before the change"


def test_each_change_is_judged_once_and_never_early():
    records = {"1": record(SELL, 20), "2": record(POST, 40, brief.TECNICO)}
    assert brief.judge_changes(records, [], {}, {}, TODAY) == []
    records = {"1": record(SELL, 40)}
    assert len(brief.judge_changes(records, [], {}, {}, TODAY)) == 1
    assert brief.judge_changes(records, [record(SELL, 40) | {"id": "1"}], {}, {}, TODAY) == []


def test_google_is_asked_about_the_oldest_answers_first_and_a_refusal_keeps_what_we_had(monkeypatch):
    monkeypatch.setattr(brief, "INSPECT_PER_RUN", 2)
    asked = []

    class Google:
        def inspect(self, url):
            asked.append(url)
            return {"dentro": True, "estado": "Submitted and indexed"}

    index = {SELL: {**outside(), "visto": days_ago(9)}, f"{SITE}/gone.html": outside()}
    assert brief.update_index(index, [SELL, POST, HUB], {HUB}, Google(), TODAY)
    assert asked == [HUB, POST] and f"{SITE}/gone.html" not in index
    assert brief.update_index(index, [SELL, POST, HUB], set(), Google(), TODAY)
    assert index[SELL]["cambios"] == [[days_ago(40), False], [days_ago(0), True]]

    def refuse(_url):
        raise RuntimeError("429")

    monkeypatch.setattr(Google, "inspect", lambda self, url: refuse(url))
    assert not brief.update_index(index, [SELL], set(), Google(), TODAY)
    assert index[SELL]["dentro"]


# ── what comes out ──────────────────────────────────────────────────────────

def test_the_weekly_report_gives_real_figures_and_admits_what_it_cannot_know():
    state = {"indice": {SELL: outside(), POST: {**outside(), "dentro": True}}, "muertas": [], "semanas": [], "revisiones": {},
             "cambios": {"1": record(SELL, 3), "2": record(POST, 50, resultado=learning.SIN_DATOS)},
             "totales": {"impresiones": 151, "clics": 2, "impresiones_antes": 106, "clics_antes": 4}}
    text = brief.weekly(make_site(index=state["indice"]), state, [], ["Soft 404: /x", "Sin title: /y"], TODAY)
    assert "1 de las 2 páginas consultadas" in text and "151 veces y tuvimos 2 clics; en los 28 anteriores, 106 y 4" in text
    assert "demasiado pequeña para significar nada" in text and "%" not in text
    assert "• explica los límites del chat (/agents/chat.html)" in text and "1 cambio sin visitas suficientes" in text
    assert SELL in text.split("Necesito de ti:")[1] and "sin resolver: 2\n• Soft 404: /x\n• Sin title: /y" in text
    assert state["semanas"][0]["dentro"] == 1


def test_the_pages_google_never_read_are_asked_for_first():
    state = {"indice": {HUB: outside(), SELL: outside("URL is unknown to Google")}, "muertas": [], "semanas": [], "revisiones": {},
             "cambios": {}}
    text = brief.weekly(make_site(index=state["indice"]), state, [], [], TODAY)
    assert text.index(SELL) < text.index(HUB)


def test_a_page_already_asked_for_rests_four_weeks():
    out = [f"{SITE}/{name}.html" for name in "abcdefg"]
    state = {}
    assert brief.to_request(state, out, TODAY) == out[:5]
    assert brief.to_request(state, out, TODAY) == out[:5], "the same day gives the same list"
    assert brief.to_request(state, out, TODAY + timedelta(days=7)) == out[5:]
    assert brief.to_request(state, out, TODAY + timedelta(days=28)) == out[:5]


def test_the_weekly_list_starts_with_the_reviews_and_the_newest():
    records = [record(SELL, day, texto=f"seo(enlaces): enlace {day}") for day in range(8)]
    records.append(record(POST, 6, tipo=brief.REVISION, texto="seo(revision): con un ejemplo"))
    lines = brief.done_lines(records)
    assert lines[0].startswith("• con un ejemplo") and lines[1].startswith("• enlace 0")
    assert lines[-1] == "• y 3 cambios más"


def test_the_open_technical_findings_come_with_their_text(tmp_path, monkeypatch):
    path = tmp_path / "estado.json"
    path.write_text('{"hallazgos": {"a": {"texto": "Soft 404: /x"}, "b": {}}}', encoding="utf-8")
    monkeypatch.setenv("SEO_TECH_STATE", str(path))
    assert brief.open_findings() == ["Soft 404: /x", "b"]


class Site404:
    """The live site: every page answers but the ones in ``gone``."""

    def __init__(self, pages):
        self.pages = pages

    def get(self, url):
        text = self.pages.get(url.removeprefix(SITE))
        return type("Response", (), {"status_code": 200 if text else 404, "headers": {}, "text": text or ""})()


def test_a_whole_run_finds_the_broken_link_and_a_quiet_one_does_not_wake_the_model(repo, tmp_path, monkeypatch, capsys):
    def html(body):
        return (f'<title>{body[:9]}</title><meta name="description" content="d"><main>{body}'
                '<a href="/agents/chat.html?a=1#x">a</a><a href="/blog/chat.html">b</a></main>')

    urls = "".join(f"<url><loc>{url}</loc></url>" for url in (SELL, POST))
    live = {"/robots.txt": "Sitemap: https://biglobster.top/sitemap.xml", "/sitemap.xml": f"<urlset>{urls}</urlset>",
            "/agents/chat.html": html("Chat para tu web"), "/blog/chat.html": html("Otro <a href='/roto.html'>r</a>")}
    monkeypatch.setattr(brief.httpx, "Client", lambda **_kw: nullcontext(Site404(live)))
    monkeypatch.delenv("GSC_SERVICE_ACCOUNT_B64", raising=False)
    monkeypatch.delenv("GSC_SERVICE_ACCOUNT_JSON", raising=False)
    args = ["--repo", str(repo), "--state", str(tmp_path / "seo")]
    assert brief.main(args) == 0
    out = capsys.readouterr().out
    assert "TECNICO · https://biglobster.top/roto.html" in out and "site/en/blog/chat.html" in out
    assert "Search Console no respondió" in out
    assert "## PÁGINA DE HOY" in out and "FALLA descripcion-largo" in out and "- clara: " in out
    live["/blog/chat.html"] = html("Otro")
    assert brief.main(args) == 0
    out = capsys.readouterr().out
    assert "TECNICO" not in out and "PÁGINA DE HOY" in out, "the page of the day is offered again until its commit"
    assert brief.main(args) == 0
    assert SELL not in capsys.readouterr().out.split("PÁGINA DE HOY")[1].split("Archivo")[0], "put off after two tries"
    for _ in range(2):
        assert brief.main(args) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"wakeAgent": False}


def test_an_unreadable_state_stops_the_run_instead_of_forgetting_every_result(tmp_path):
    (tmp_path / "estado.json").write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        brief.load_state(tmp_path / "estado.json")


# ── the page of the day ─────────────────────────────────────────────────────

def fresh(**more):
    return {"revisiones": {}, "aplazadas": {}, "revision": None, "cambios": {}, **more}


def problems_of(site):
    return {url: page_review.failing(page, TODAY) for url, page in brief.review_pages(site).items()}


def test_the_page_of_the_day_takes_its_twin_and_is_remembered_with_what_was_fixed():
    twin = f"{SITE}/es/agentes/chat.html"
    base = make_site()
    site = make_site(pages={**base.pages, twin: page("Chat en tu web")}, twins={SELL: twin, twin: SELL},
                     sources={**base.sources, twin: brief.Source("site/agentes/chat.html", "es")},
                     index={SELL: outside()})
    state, problems = fresh(), problems_of(site)
    offer = brief.pick_page(site, state, problems, [], TODAY)
    assert offer["urls"] == [SELL, twin] and offer["motivo"] == page_review.FIRST
    assert "descripcion-largo" in offer["fallaban"][SELL]
    done = record(SELL, 0, brief.REVISION, reglas=["clara", "inventada"])
    state["cambios"] = {done["id"]: done}
    del problems[SELL]["descripcion-largo"]
    brief.settle_review(state, problems, TODAY)
    past = state["revisiones"][SELL]
    assert past["arregladas"] == ["clara", "descripcion-largo"] and past["cambio"] == done["id"]
    assert state["revision"] is None and twin in state["revisiones"]
    assert brief.pick_page(site, state, problems, [], TODAY)["urls"] == [HUB]


def test_a_page_being_measured_is_not_the_page_of_the_day():
    site = make_site()
    state = fresh(cambios={str(n): record(url, 5) for n, url in enumerate((SELL, POST, HUB))})
    assert brief.pick_page(site, state, problems_of(site), [], TODAY) is None


def test_a_page_that_got_worse_after_its_review_comes_back_once():
    site = make_site()
    problems = problems_of(site)
    done = record(POST, 40, brief.REVISION, resultado=learning.EMPEORA)
    past = page_review.closed(None, page_review.BY_ID, [], page_review.FIRST, problems[POST], TODAY)
    state = fresh(cambios={done["id"]: done}, revisiones={POST: {**past, "cambio": done["id"]}})
    brief.settle_review(state, problems, TODAY)
    offer = brief.pick_page(site, state, problems, [], TODAY)
    assert (offer["urls"], offer["motivo"]) == ([POST], page_review.WORSE)


def test_google_news_is_only_what_was_not_there_last_time():
    def feed(*titles):
        items = "".join(f"<item><title>{t}</title><link>https://developers.google.com/{t}</link></item>" for t in titles)
        body = f"<rss><channel>{items}</channel></rss>"
        return type("Client", (), {"get": lambda self, _url: type("R", (), {"status_code": 200, "text": body})()})()

    broken = type("C", (), {"get": lambda self, _u: type("R", (), {"status_code": 200, "text": "<"})()})()
    state, tomorrow = {}, TODAY + timedelta(days=1)
    assert brief.google_news(feed("a"), state, TODAY) == []
    assert brief.google_news(feed("b", "a"), state, TODAY) == ["b · https://developers.google.com/b"]
    assert brief.google_news(broken, state, TODAY) == []
    assert len(brief.google_news(feed("b", "a"), state, tomorrow)) == 1, "a failed run does not lose it"
    assert brief.google_news(feed("b", "a"), state, tomorrow + timedelta(days=1)) == []
