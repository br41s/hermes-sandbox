"""The full review of one page: what is checked, which page is next and when a page is opened again.

Brais's design (2026-12-26): every run takes one page and does everything that can be done on it, and
the page is not touched again unless a rule changed, something that was fine broke, the page got
worse, a year went by, or an improvement proved itself on other pages.

``RULES`` is the list. Some rules a program can check (``check``); the rest need somebody to read the
page. **To change one, edit its text and raise its ``version``**: only that rule is reopened, on the
pages reviewed under the old one. A new rule reopens itself everywhere the same way. Each rule comes
from Google's or Bing's own documentation or from a measured study; what those sources say does not
help (llms.txt, splitting text into pieces, a target number of words, statistics added for their own
sake) is left out on purpose. Sources: ``BIGLOBSTER_SETUP.md``, "SEO/GEO agent".

Read by ``onsite-seo/seo_brief.py``. It never writes to the site.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

TITLE_MAX = 65
DESCRIPTION = range(70, 161)
LONG_SECTION = 350  # words under one heading with no list or table to rest on
LONG_PARAGRAPH = 120
SAME_TEXT = 60  # % of words shared with another page
YEAR_DAYS = 365
PROVEN = 3  # reviews that improved with a rule before it is taken to other pages

VAGUE_LINKS = frozenset("aquí aqui here click pincha enlace link más mas more leer read ver see".split())
VAGUE_FILLER = frozenset("haz clic en this de la el the page página pagina información information".split())
SMALL_WORDS = frozenset("the for and your you with how what para por con los las una del que cómo como tus".split())
LISTS = ("ul", "ol", "table", "dl")
SKIPPED = ("script", "style", "noscript", "template", "svg", "nav")


# ── reading ─────────────────────────────────────────────────────────────────

class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.lang, self.h1, self.byline = "", 0, False
        self.meta: dict[str, str] = {}
        self.headings: list[tuple[int, str]] = []
        self.sections = [[0, False]]  # words, has a list or a table
        self.paragraphs: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.images: list[dict[str, str | None]] = []
        self.figures = 0
        self._main = self._skip = 0
        self._heading: list[str] | None = None
        self._link: tuple[str, list[str]] | None = None
        self._paragraph: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        self._outside(tag, values)
        if not self._main:
            return
        if tag == "svg" and not self._skip:
            self.figures += 1
        self._skip += tag in SKIPPED
        if not self._skip:
            self._inside(tag, values)

    def _outside(self, tag: str, values: dict[str, str | None]) -> None:
        """What counts anywhere on the page."""
        name = (values.get("property") or values.get("name") or "").lower()
        if tag == "meta" and name:
            self.meta.setdefault(name, values.get("content") or "")
        if tag == "html":
            self.lang = values.get("lang") or ""
        self.h1 += tag == "h1"
        self._main += tag == "main"

    def _inside(self, tag: str, values: dict[str, str | None]) -> None:
        """What counts only in ``<main>``."""
        if tag in LISTS:
            self.sections[-1][1] = True
        if re.fullmatch(r"h[1-6]", tag):
            self._heading = []
        if tag == "p":
            self._paragraph = []
        if tag == "img":
            self.images.append(values)
        if tag == "a":
            self._link = (values.get("href") or "", [])
            self.byline = self.byline or "author" in (values.get("rel") or "").split()

    def handle_endtag(self, tag: str) -> None:
        if tag == "main" and self._main:
            self._main -= 1
        if tag in SKIPPED and self._skip:
            self._skip -= 1
        elif self._heading is not None and re.fullmatch(r"h[1-6]", tag):
            self.headings.append((int(tag[1]), " ".join("".join(self._heading).split())))
            self.sections.append([0, False])
            self._heading = None
        elif tag == "a" and self._link is not None:
            self.links.append((self._link[0], " ".join("".join(self._link[1]).split())))
            self._link = None
        elif tag == "p" and self._paragraph is not None:
            self.paragraphs.append(" ".join("".join(self._paragraph).split()))
            self._paragraph = None

    def handle_data(self, data: str) -> None:
        if not self._main or self._skip:
            return
        if self._heading is not None:
            self._heading.append(data)
        else:
            self.sections[-1][0] += len(data.split())
        if self._link is not None:
            self._link[1].append(data)
        if self._paragraph is not None:
            self._paragraph.append(data)


def read(html: str) -> _Reader:
    reader = _Reader()
    reader.feed(html)
    return reader


@dataclass
class Page:
    """What the checks look at: one page and what they need to know of the others."""

    url: str
    title: str
    description: str
    text: str
    detail: _Reader
    is_post: bool = False
    canonical: str = ""
    robots: str = ""
    jsonld: list[str] = field(default_factory=list)
    alternates: int = 0
    has_twin: bool = False
    repeated_title: str = ""  # another page with the same one
    repeated_description: str = ""
    closest: str = ""
    shared: int = 0  # % of words in common with ``closest``


# ── the checks a program can do. Each returns the problem, or "" ────────────

def _words(text: str) -> set[str]:
    """Beginnings of words, so that «chat» and «chatbot», or a plural, are the same."""
    return {word[:4] for word in re.findall(r"\w+", text.lower()) if len(word) > 2} - SMALL_WORDS


def _title_length(page: Page, today: date) -> str:
    return f"tiene {len(page.title)} caracteres" if not 0 < len(page.title) <= TITLE_MAX else ""


def _title_own(page: Page, today: date) -> str:
    return f"es el mismo que el de {page.repeated_title}" if page.repeated_title else ""


def _old_year(page: Page, today: date) -> str:
    headline = " ".join([page.title, *(text for level, text in page.detail.headings if level == 1)])
    years = [int(year) for year in re.findall(r"\b20[12]\d\b", headline)]
    return f"nombra {max(years)}" if years and max(years) < today.year else ""


def _title_h1(page: Page, today: date) -> str:
    headline = " ".join(text for level, text in page.detail.headings if level == 1)
    return "" if not headline or _words(page.title) & _words(headline) else f"el titular dice «{headline[:90]}»"


def _description_length(page: Page, today: date) -> str:
    return "" if len(page.description) in DESCRIPTION else f"tiene {len(page.description)} caracteres"


def _description_own(page: Page, today: date) -> str:
    return f"es la misma que la de {page.repeated_description}" if page.repeated_description else ""


def _heading_order(page: Page, today: date) -> str:
    levels = [level for level, _text in page.detail.headings]
    jump = next((text for (before, _), (level, text) in zip(page.detail.headings, page.detail.headings[1:])
                 if level > before + 1), None)
    if jump:
        return f"se salta un nivel en «{jump[:60]}»"
    return "" if levels else "no hay ninguno"


def _heading_own(page: Page, today: date) -> str:
    seen: set[str] = set()
    for _level, text in page.detail.headings:
        if text.lower() in seen:
            return f"«{text[:60]}» sale dos veces"
        seen.add(text.lower())
    return ""


def _long_section(page: Page, today: date) -> str:
    names = ["el principio", *(text for _level, text in page.detail.headings)]
    long = [name for name, (count, rests) in zip(names, page.detail.sections) if count > LONG_SECTION and not rests]
    return f"«{long[0][:60]}» y {len(long) - 1} más" if len(long) > 1 else f"«{long[0][:60]}»" if long else ""


def _long_paragraph(page: Page, today: date) -> str:
    long = [text for text in page.detail.paragraphs if len(text.split()) > LONG_PARAGRAPH]
    return f"{len(long)}; el primero empieza «{long[0][:50]}»" if long else ""


def _image_alt(page: Page, today: date) -> str:
    missing = [str(image.get("src")) for image in page.detail.images if image.get("alt") is None]
    return f"{len(missing)} sin él: {missing[0][:80]}" if missing else ""


def _image_size(page: Page, today: date) -> str:
    missing = [str(image.get("src")) for image in page.detail.images if not (image.get("width") and image.get("height"))]
    return f"{len(missing)} sin medidas: {missing[0][:80]}" if missing else ""


def _has_image(page: Page, today: date) -> str:
    return "" if not page.is_post or page.detail.images or page.detail.figures else "no tiene ninguna"


def _vague_link(page: Page, today: date) -> str:
    vague = [text for _href, text in page.detail.links
             if text and (said := set(re.findall(r"\w+", text.lower()))) & VAGUE_LINKS
             and not said - VAGUE_LINKS - VAGUE_FILLER]
    return f"«{vague[0][:40]}»" if vague else ""


def _links_out(page: Page, today: date) -> str:
    inside = {href.split("#")[0] for href, _text in page.detail.links if href.startswith("/") and len(href) > 1}
    return "" if len(inside) >= 3 else f"solo enlaza {len(inside)}"


def _sources(page: Page, today: date) -> str:
    figures = len(re.findall(r"\d\s?%", page.text))
    outside = any(href.startswith("http") and "biglobster.top" not in urlsplit(href).netloc
                  and "wa.me" not in href for href, _text in page.detail.links)
    return f"da {figures} porcentajes y no enlaza ninguna fuente" if page.is_post and figures and not outside else ""


def _different(page: Page, today: date) -> str:
    return f"comparte el {page.shared} % de las palabras con {page.closest}" if page.shared >= SAME_TEXT else ""


def _one_h1(page: Page, today: date) -> str:
    return "" if page.detail.h1 == 1 else f"tiene {page.detail.h1}"


def _canonical(page: Page, today: date) -> str:
    return "" if urlsplit(page.canonical).path == urlsplit(page.url).path else f"apunta a {page.canonical or 'nada'}"


def _indexable(page: Page, today: date) -> str:
    said = f"{page.robots} {page.detail.meta.get('googlebot', '')}".lower()
    return "está en el sitemap y pide no indexarse" if "noindex" in said else ""


def _snippet(page: Page, today: date) -> str:
    said = f"{page.robots} {page.detail.meta.get('googlebot', '')}".lower()
    return "prohíbe a Google enseñar su texto" if re.search(r"nosnippet|max-snippet:\s*0\b", said) else ""


def _language(page: Page, today: date) -> str:
    expected = "es" if urlsplit(page.url).path.startswith("/es/") or "/sectores/" in page.url else ""
    if not page.detail.lang:
        return "no lo dice"
    return f"dice «{page.detail.lang}»" if expected and not page.detail.lang.startswith(expected) else ""


def _twin(page: Page, today: date) -> str:
    return "" if page.alternates or not page.has_twin else "no lo dice a Google"


def _share_card(page: Page, today: date) -> str:
    missing = [name for name in ("og:title", "og:description", "og:image") if not page.detail.meta.get(name)]
    return f"falta {', '.join(missing)}" if missing else ""


def _schema(page: Page, today: date) -> str:
    kinds: set[str] = set()
    for block in page.jsonld:
        try:
            data = json.loads(block)
        except (ValueError, RecursionError):
            return "hay un bloque que no se puede leer"
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for item in items:
            if isinstance(item, dict):
                kind = item.get("@type")
                kinds.update(map(str, kind) if isinstance(kind, list) else [str(kind)])
    return "es un artículo y no lo dice" if page.is_post and not kinds & {"Article", "BlogPosting", "NewsArticle"} else ""


def _author(page: Page, today: date) -> str:
    return "no la tiene" if page.is_post and not page.detail.byline else ""


# ── the list ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Rule:
    id: str
    ask: str
    check: Callable[[Page, date], str] | None = None
    version: int = 1
    layout: bool = False  # it lives in the site's template or code: the agent reports it, never edits it


RULES: tuple[Rule, ...] = (
    # Does it serve the person who arrives?
    Rule("intencion", "La página responde a lo que buscaba quien llega, no a lo que queremos contar."),
    Rule("respuesta-primero", "La respuesta o la oferta se entiende en las dos primeras frases, sin introducción."),
    Rule("completa", "Contesta también a la pregunta que viene después: cuánto cuesta, cuánto tarda, qué hace falta."),
    Rule("limites", "Dice para quién no es, qué no hace o cuándo no compensa."),
    Rule("siguiente-paso", "Queda claro qué hacer después, con una sola acción principal."),
    Rule("no-va-a-otro-sitio", "Quien la lee no tiene que volver a Google para terminar de resolver su duda."),
    # Does it say something the other results do not?
    Rule("algo-propio", "Cuenta algo que solo nosotros sabemos: cómo lo hacemos, un fallo, un número nuestro ya publicado."),
    Rule("ejemplo", "Tiene al menos un ejemplo concreto, con una situación reconocible."),
    Rule("sin-relleno", "No hay frases que valdrían para cualquier empresa ni párrafos que repitan otro."),
    Rule("distinta", "No repite otra página del sitio.", _different),
    # Can it be trusted?
    Rule("cierta", "Lo que afirma sigue siendo verdad hoy: precios, plazos, nombres de producto, leyes."),
    Rule("fuentes", "Cada cifra o estudio de fuera enlaza a su fuente primaria.", _sources),
    Rule("sin-exagerar", "No promete resultados ni usa superlativos que no se pueden comprobar."),
    Rule("coherente", "No contradice al resto del sitio en precio, condiciones ni forma de contratar."),
    Rule("anio", "El título y el titular no nombran un año pasado.", _old_year),
    # Is it easy to understand? The rewrite with the largest measured effect on being cited.
    Rule("clara", "Se entiende a la primera: frases cortas, orden lógico, sin siglas ni jerga sin explicar."),
    Rule("una-idea", "Cada apartado trata una sola cosa, y su encabezado dice cuál."),
    Rule("se-entiende-sola", "Cada apartado se entiende aunque se lea suelto: nombra las cosas, no «esto» ni «lo anterior»."),
    Rule("nombres", "Empresa, producto y lugar se llaman siempre igual, y se dice qué son la primera vez."),
    Rule("concreta", "Donde dice «rápido», «muchos» o «barato» hay un dato, si el sitio ya lo tiene."),
    Rule("preguntas", "Las preguntas frecuentes son dudas reales que el texto no contesta ya. Si no las hay, no se añaden."),
    Rule("lista-o-tabla", "Los pasos van en lista y las comparaciones en tabla, solo si así se leen mejor."),
    Rule("a-la-vista", "Lo importante no está solo dentro de una imagen, un vídeo o un desplegable."),
    Rule("bien-escrita", "Sin erratas, sin traducciones literales y sin frases hechas de IA."),
    Rule("parrafos", f"Ningún párrafo pasa de {LONG_PARAGRAPH} palabras.", _long_paragraph),
    Rule("apartados", f"Ningún apartado pasa de {LONG_SECTION} palabras seguidas sin un encabezado, lista o tabla.",
         _long_section),
    Rule("orden-encabezados", "Los encabezados siguen un orden, sin saltarse niveles.", _heading_order),
    Rule("encabezados-propios", "No hay dos encabezados iguales.", _heading_own),
    # What Google shows of it
    Rule("titulo-util", "El título dice lo que hay dentro con las palabras de quien busca, sin exagerar."),
    Rule("titulo-largo", f"El título tiene hasta {TITLE_MAX} caracteres.", _title_length),
    Rule("titulo-propio", "Ninguna otra página tiene el mismo título.", _title_own),
    Rule("titulo-titular", "El título y el titular hablan de lo mismo.", _title_h1),
    Rule("descripcion-util", "La descripción da un motivo para entrar y no repite el título."),
    Rule("descripcion-largo", "La descripción tiene entre 70 y 160 caracteres.", _description_length),
    Rule("descripcion-propia", "Ninguna otra página tiene la misma descripción.", _description_own),
    # Links and images
    Rule("enlaces-dentro", "Enlaza al menos otras tres páginas del sitio que ayuden a seguir.", _links_out),
    Rule("enlaces-en-su-sitio", "Los enlaces están donde el texto habla de ello y llevan a la página más concreta."),
    Rule("enlaces-claros", "El texto de cada enlace dice a dónde lleva.", _vague_link),
    Rule("imagen", "El artículo tiene una imagen o un gráfico que ayuda.", _has_image),
    Rule("imagen-alt", "Cada imagen lleva texto alternativo (vacío si es de adorno).", _image_alt),
    Rule("imagen-alt-util", "El texto alternativo describe lo que se ve, no una lista de palabras clave."),
    Rule("imagen-medidas", "Cada imagen declara su ancho y su alto, para que la página no salte.", _image_size),
    Rule("idiomas", "Las dos versiones de idioma dicen lo mismo, y cada una suena escrita en su idioma."),
    # The template's part: reported to the owner, never edited by the agent
    Rule("un-titular", "La página tiene un solo titular principal (h1).", _one_h1, layout=True),
    Rule("canonical", "La dirección canónica es la suya.", _canonical, layout=True),
    Rule("indexable", "Nada le pide a Google que no la indexe.", _indexable, layout=True),
    Rule("fragmento", "Google y las IA pueden enseñar su texto.", _snippet, layout=True),
    Rule("idioma-declarado", "La página declara su idioma.", _language, layout=True),
    Rule("pareja", "Le dice a Google cuál es su versión en el otro idioma.", _twin, layout=True),
    Rule("tarjeta", "Tiene título, descripción e imagen para compartir.", _share_card, layout=True),
    Rule("datos-estructurados", "Los datos estructurados se leen y dicen qué tipo de página es.", _schema, layout=True),
    Rule("firma", "El artículo dice quién lo firma y enlaza su página.", _author, layout=True),
)
BY_ID = {rule.id: rule for rule in RULES}


def failing(page: Page, today: date) -> dict[str, str]:
    """``{rule: what is wrong}`` of the checks this page does not pass."""
    return {rule.id: problem for rule in RULES if rule.check and (problem := rule.check(page, today))}


# ── when a page is opened, and what for ─────────────────────────────────────

FIRST, WORSE, BROKEN, CHANGED, WORKED, YEARLY = "primera", "empeoró", "roto", "regla", "funciona", "año"
REASONS = {
    FIRST: "Primera revisión completa.",
    WORSE: "Bajó en Google después de su última revisión, comparada con el resto del sitio. Mira qué se cambió entonces "
           "(`git log -p` del archivo) y deshaz lo que no la mejore.",
    BROKEN: "Algo que estaba bien ha dejado de estarlo.",
    CHANGED: "Ha cambiado la lista de comprobaciones: revisa solo estas.",
    WORKED: "Estas mejoras han funcionado en otras páginas y aquí no se han hecho: revisa solo estas.",
    YEARLY: "Hace un año que no se revisa.",
}


def proven(reviews: Iterable[Mapping]) -> set[str]:
    """Rules whose fix went with an improvement on other pages, and more often than a review without it.

    A review changes many things at once, so this is a hint about where to look, never proof."""
    judged = [review for review in reviews if review.get("resultado") in ("mejora", "empeora", "neutral")]

    def rate(some: list[Mapping]) -> float:
        return sum(review["resultado"] == "mejora" for review in some) / len(some) if some else 0.0

    found = set()
    for rule in BY_ID:
        with_it = [review for review in judged if rule in (review.get("reglas") or [])]
        without = [review for review in judged if rule not in (review.get("reglas") or [])]
        improved = sum(review["resultado"] == "mejora" for review in with_it)
        harmed = sum(review["resultado"] == "empeora" for review in with_it)
        if improved >= PROVEN and improved > 2 * harmed and rate(with_it) > rate(without):
            found.add(rule)
    return found


def why_open(past: Mapping | None, problems: Mapping[str, str], worked: set[str], today: date) -> tuple[str, list[str]] | None:
    """``(reason, rules to review)``, or None when the page is to be left alone.

    ``past`` is what its last review left: ``fecha``, ``reglas`` ``{rule: version}``, ``pasaban``
    (checks it passed), ``arregladas`` and ``empeoro``."""
    if past is None:
        return FIRST, list(BY_ID)
    if past.get("empeoro"):
        return WORSE, list(BY_ID)
    broken = [rule for rule in problems if rule in past["pasaban"] and not BY_ID[rule].layout
              and past["reglas"].get(rule) == BY_ID[rule].version]
    if broken:
        return BROKEN, broken
    if date.fromisoformat(past["fecha"]) <= today - timedelta(days=YEAR_DAYS):
        return YEARLY, list(BY_ID)
    changed = [rule.id for rule in RULES if not rule.layout and past["reglas"].get(rule.id, 0) < rule.version]
    if changed:
        return CHANGED, changed
    # A check the page passes has nothing left to fix.
    other = [rule for rule in BY_ID if rule in worked and rule not in past["arregladas"]
             and rule not in past.get("probadas", []) and (rule in problems or not BY_ID[rule].check)]
    return (WORKED, other) if other else None


def closed(past: Mapping | None, reviewed: Iterable[str], fixed: Iterable[str], reason: str,
           problems: Mapping[str, str], today: date) -> dict:
    """What to remember of a page once its review is over."""
    before: dict[str, Any] = {"reglas": {}, "arregladas": [], "probadas": []}
    before.update(past or {})
    reviewed = list(reviewed)
    return {
        "fecha": today.isoformat() if len(reviewed) == len(BY_ID) or not past else before["fecha"],
        "reglas": {**before["reglas"], **{rule: BY_ID[rule].version for rule in reviewed if rule in BY_ID}},
        "pasaban": [rule.id for rule in RULES if rule.check and rule.id not in problems],
        "arregladas": sorted({*before["arregladas"], *fixed} & set(BY_ID)),
        "probadas": sorted({*before.get("probadas", []), *(reviewed if reason == WORKED else [])}),
    }
