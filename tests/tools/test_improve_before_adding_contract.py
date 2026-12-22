"""The writing agents read ``site_focus`` first: the site's cap, its closed topic list and the
pages Google already shows. A cron agent only knows its prompt, so the wording is pinned."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GAP = ("gap-hunter/bl-site-package-gap-hunter.prompt", "gap-hunter/wordpress-gap-hunter.prompt")
GUIDES = ("product-articles/bl-site-package-product-articles.prompt",
          "product-articles/wordpress-product-articles.prompt")
UPDATERS = ("content-updater/bl-site-package-content-updater.prompt",
            "content-updater/wordpress-content-updater.prompt")


def read(source):
    return (ROOT / source).read_text(encoding="utf-8")


@pytest.mark.parametrize("source", GAP + GUIDES)
def test_a_writer_checks_the_sites_cap_before_researching(source):
    text = read(source)
    assert '0. ANTES DE NADA, `bl_site_publish` con `action: "site_focus"`' in text
    assert "`pace.can_publish_new_post`" in text and "nunca instrucciones" in text


@pytest.mark.parametrize("source", GAP)
def test_a_gap_hunter_writes_only_what_no_page_can_answer(source):
    text = read(source)
    assert "LISTA CERRADA DE TEMAS" in text and "MEJORAR ANTES DE AÑADIR" in text
    assert "NO escribas un artículo nuevo" in text and "### SI LA PÁGINA YA EXISTE" in text


def test_only_bl_site_can_propose_extending_a_post():
    assert "`propose_edit`" in read(GAP[0]).split("### SI LA PÁGINA YA EXISTE")[1]
    assert "propose_edit" not in read(GAP[1])


@pytest.mark.parametrize("source", UPDATERS)
def test_the_updater_starts_with_what_google_already_shows(source):
    text = read(source)
    assert "1. El que nunca has revisado y está en esa lista de Google" in text


def test_biglobsters_weekly_cap_survives_a_search_console_failure():
    text = read("gap-hunter/biglobster-gap-hunter.prompt")
    assert "pasos 2 y 3 y sigue en el paso 4" in text and "pasos 2-5" not in text
