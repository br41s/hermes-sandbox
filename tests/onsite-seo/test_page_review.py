"""The full page review: what a program can check, and when a page that was reviewed is opened again."""

import importlib.util
import re
import sys
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("page_review", ROOT / "onsite-seo" / "page_review.py")
review = importlib.util.module_from_spec(spec)
sys.modules["page_review"] = review
spec.loader.exec_module(review)

TODAY = date(2026, 12, 26)
GOOD = """<html lang="en"><meta property="og:title" content="t"><meta property="og:description" content="d">
<meta property="og:image" content="i"><main><nav><a href="/">here</a></nav><h1>Website chat for shops</h1>
<p>It answers <a href="/a.html">what it costs</a>, <a href="/b.html">how it works</a> and
<a href="/c.html" rel="author">who runs it</a>. 40 % of <a href="https://example.org/s">the shops asked</a>.</p>
<img src="/x.jpg" alt="" width="1" height="1"><h2>Price</h2><h3>Monthly</h3><p>Text.</p></main></html>"""


def failing(html=GOOD, **more):
    page = review.Page(**{"url": "https://biglobster.top/blog/chat.html", "title": "Website chat: what it costs",
                          "description": "d" * 100, "text": "40 % of the shops", "detail": review.read(html),
                          "is_post": True, "canonical": "https://biglobster.top/blog/chat.html",
                          "jsonld": ['{"@type": "Article"}'], **more})
    return review.failing(page, TODAY)


def test_a_good_page_passes_everything():
    assert failing() == {}


@pytest.mark.parametrize(("rule", "html", "more"), [
    ("titulo-largo", GOOD, {"title": "Website chat " * 9}),
    ("titulo-propio", GOOD, {"repeated_title": "https://biglobster.top/x.html"}),
    ("anio", GOOD, {"title": "Website chat in 2025"}),
    ("descripcion-largo", GOOD, {"description": "short"}),
    ("distinta", GOOD, {"shared": 70, "closest": "https://biglobster.top/x.html"}),
    ("orden-encabezados", GOOD.replace("h2>", "h4>"), {}),
    ("encabezados-propios", GOOD.replace("Monthly", "Price"), {}),
    ("parrafos", GOOD.replace("Text.", "word " * 130), {}),
    ("apartados", GOOD.replace("<p>Text.</p>", "<p>" + "word " * 100 + "</p>" + "<p>word " * 300), {}),
    ("enlaces-claros", GOOD.replace("how it works", "click here"), {}),
    ("enlaces-dentro", GOOD.replace("/b.html", "/a.html"), {}),
    ("fuentes", GOOD.replace("https://example.org/s", "https://wa.me/1"), {}),
    ("imagen", GOOD.replace("<img", "<hr"), {}),
    ("imagen-alt", GOOD.replace('alt=""', ""), {}),
    ("imagen-medidas", GOOD.replace('width="1"', ""), {}),
    ("un-titular", GOOD.replace("h2>", "h1>"), {}),
    ("canonical", GOOD, {"canonical": "https://biglobster.top/"}),
    ("indexable", GOOD.replace("<main>", '<meta name="googlebot" content="noindex"><main>'), {}),
    ("fragmento", GOOD, {"robots": "nosnippet"}),
    ("idioma-declarado", GOOD.replace(' lang="en"', ""), {}),
    ("idioma-declarado", GOOD, {"lang": "es"}),
    ("pareja", GOOD, {"has_twin": True}),
    ("tarjeta", GOOD.replace("og:image", "x"), {}),
    ("datos-estructurados", GOOD, {"jsonld": ["{"]}),
    ("datos-estructurados", GOOD, {"jsonld": []}),
    ("firma", GOOD.replace('rel="author"', ""), {}),
])
def test_each_check_sees_its_own_fault(rule, html, more):
    assert rule in failing(html, **more)


def test_a_side_box_keeps_the_heading_its_template_gives_it():
    box = "<aside><h3>Key concepts</h3><p>Text.</p></aside><h2>Price"
    assert "orden-encabezados" not in failing(GOOD.replace("<h2>Price", box))


def test_a_link_with_the_whole_address_counts_as_the_sites_own():
    assert "enlaces-dentro" not in failing(GOOD.replace("/b.html", "https://biglobster.top/b.html"))


def test_a_link_that_names_what_it_shows_is_not_vague():
    assert "enlaces-claros" not in failing(GOOD.replace("how it works", "See the offer"))


def reviewed(days=40, problems=(), **more):
    past = review.closed(None, review.BY_ID, ["clara"], review.FIRST, dict.fromkeys(problems, "x"), TODAY - timedelta(days=days))
    return {**past, **more}


def test_a_reviewed_page_is_left_alone():
    assert review.why_open(reviewed(), {}, set(), TODAY) is None
    assert review.why_open(reviewed(problems=["anio"]), {"anio": "x"}, set(), TODAY) is None, "it was already so"


def test_what_opens_a_page_again(monkeypatch):
    assert review.why_open(None, {}, set(), TODAY) == (review.FIRST, list(review.BY_ID))
    assert review.why_open(reviewed(), {"anio": "nombra 2025"}, set(), TODAY) == (review.BROKEN, ["anio"])
    assert review.why_open(reviewed(empeoro=True), {}, set(), TODAY)[0] == review.WORSE
    assert review.why_open(reviewed(days=366), {}, set(), TODAY)[0] == review.YEARLY
    assert review.why_open(reviewed(), {}, {"clara"}, TODAY) is None, "it was done here"
    past = reviewed()
    assert review.why_open(past, {}, {"ejemplo", "anio"}, TODAY) == (review.WORKED, ["ejemplo"]), "anio already passes"
    past = review.closed(past, ["ejemplo"], [], review.WORKED, {}, TODAY)
    assert review.why_open(past, {}, {"ejemplo"}, TODAY) is None, "looked at once is enough"
    rules = tuple(replace(rule, version=2) if rule.id in ("clara", "canonical") else rule for rule in review.RULES)
    monkeypatch.setattr(review, "RULES", rules)
    monkeypatch.setattr(review, "BY_ID", {rule.id: rule for rule in rules})
    assert review.why_open(past, {}, set(), TODAY) == (review.CHANGED, ["clara"]), "the template is not the agent's"


def test_an_improvement_is_taken_elsewhere_only_when_it_beats_the_reviews_without_it():
    def some(result, count, *rules):
        return [{"resultado": result, "reglas": list(rules)}] * count

    assert review.proven(some("mejora", 2, "clara")) == set()
    assert review.proven(some("mejora", 3, "clara") + some("neutral", 3)) == {"clara"}
    assert review.proven(some("mejora", 3, "clara") + some("mejora", 3)) == set(), "everything went up"
    assert review.proven(some("mejora", 3, "clara") + some("empeora", 2, "clara")) == set()


def test_every_rule_has_its_own_name_and_the_agent_can_write_it():
    assert len(review.BY_ID) == len(review.RULES)
    assert all(re.fullmatch(r"[a-z0-9-]+", rule) for rule in review.BY_ID)
    assert all(rule.check for rule in review.RULES if rule.layout)
