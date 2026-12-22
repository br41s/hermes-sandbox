"""The e-mails a rental's customer gets about their articles, on every platform (fork-owned).

Owner's decision, 2026-12-22: the customer hears about a draft that waits for them. A rental's
jobs deliver ``local`` only, so nothing an agent writes in its report reaches the customer; what
they must know has to be sent. Two things qualify:

* **a draft is ready** (:func:`draft_ready`): the customer chose to review new posts
  (``SITE_PUBLISH_MODE=draft``), or their WordPress user may not publish. Without this mail the
  article waits unseen in their panel.
* **a live article was changed** (:func:`article_updated`): the Content Updater rewrites
  published prose with nobody reading it first, and what protects the customer is the undo,
  which is worth nothing if they do not know there was a change.

Both are sent by ``bl_site_publish`` right after the write, never by a prompt, and worded here
in code; the only model-written words are the article's own title and text. They leave like every
other customer mail: BigLobster's account to the profile's ``MAINT_REPORT_EMAIL``
(``tools/maintenance_mail.py``), and on bl-site, when that could not even start, the site's own
``/api/site/notify`` (the caller's ``fallback``). Nothing here raises: the write already happened.
"""

from __future__ import annotations

import html
import re
from difflib import SequenceMatcher
from typing import Callable, Optional
from urllib.parse import urlparse

from hermes_cli import config as hermes_config
from tools import maintenance_mail, maintenance_report

# (subject, body) -> {"sent", "error", ...}
Fallback = Callable[[str, str], dict]

# The authors whose edit of a live article is announced. Link repairs, infographics and
# translation reviews are left out: they do not change what the article says.
ANNOUNCED_AUTHORS = ("content-updater",)
MAX_CHANGES = 6
MAX_TEXT = 400
MAX_TITLE = 120

LANGUAGES = {"es": {"es": "español", "en": "inglés", "de": "alemán", "fr": "francés"},
             "en": {"es": "Spanish", "en": "English", "de": "German", "fr": "French"}}

TEXTS = {
    "es": {
        "draft_subject": "Borrador listo para revisar: «{title}»",
        "draft": ("Hola:\n\nHay un artículo nuevo para la web de {name}, guardado como borrador: «{title}».\n\n"
                  "No se publica hasta que tú lo decidas."),
        "draft_bl": ("CÓMO REVISARLO\n1. Entra en tu panel: {url}\n2. Abre Blog y pulsa Editar en el artículo.\n"
                     "3. Cambia lo que quieras, elige «Publicado» en Estado y pulsa «Guardar artículo»."),
        "draft_wp": ("CÓMO REVISARLO\n1. Ábrelo en tu WordPress: {url}\n"
                     "2. Cambia lo que quieras y pulsa «Publicar»."),
        "translations": ("También está en {languages}. Cada idioma es un borrador aparte en la misma lista: "
                         "publica también los que quieras tener en la web."),
        "discard": "Si no te convence, bórralo o déjalo como está: no aparece en tu web.",
        "updated_subject": "Hemos actualizado un artículo de tu web: «{title}»",
        "updated": ("Hola:\n\nHemos repasado «{title}», en la web de {name}, y hemos corregido lo que se había "
                    "quedado antiguo. El cambio ya está publicado."),
        "article": "El artículo: {url}",
        "changes": "QUÉ HA CAMBIADO", "before": "Antes", "after": "Ahora",
        "added": "Añadido", "removed": "Quitado", "more": "Y {n} cambios más.",
        "undo_bl": ("SI PREFIERES CÓMO ESTABA\nEntra en tu panel ({url}), abre Blog, pulsa Historial en el "
                    "artículo y recupera la versión anterior."),
        "undo_wp": ("SI PREFIERES CÓMO ESTABA\nEn tu WordPress, abre el artículo en Entradas y entra en "
                    "Revisiones para recuperar la versión anterior: {url}"),
        "signature": "— BigLobster",
    },
    "en": {
        "draft_subject": "Draft ready to review: “{title}”",
        "draft": ("Hi,\n\nThere is a new article for {name}'s website, saved as a draft: “{title}”.\n\n"
                  "It is not published until you decide."),
        "draft_bl": ("HOW TO REVIEW IT\n1. Open your panel: {url}\n2. Go to Blog and press Editar (edit) on the "
                     "article.\n3. Change anything you like, choose «Publicado» (published) under Estado (status) "
                     "and press «Guardar artículo» (save)."),
        "draft_wp": ("HOW TO REVIEW IT\n1. Open it in your WordPress: {url}\n"
                     "2. Change anything you like and press “Publish”."),
        "translations": ("It is also in {languages}. Each language is a separate draft in the same list: publish "
                         "the ones you want on your website too."),
        "discard": "If you don't like it, delete it or leave it there: it does not show on your website.",
        "updated_subject": "We updated an article on your website: “{title}”",
        "updated": ("Hi,\n\nWe went over “{title}”, on {name}'s website, and corrected what was out of date. "
                    "The change is already live."),
        "article": "The article: {url}",
        "changes": "WHAT CHANGED", "before": "Before", "after": "Now",
        "added": "Added", "removed": "Removed", "more": "And {n} more changes.",
        "undo_bl": ("IF YOU PREFER IT AS IT WAS\nOpen your panel ({url}), go to Blog, press Historial (history) "
                    "on the article and restore the previous version."),
        "undo_wp": ("IF YOU PREFER IT AS IT WAS\nIn your WordPress, open the article under Posts and go to "
                    "Revisions to restore the previous version: {url}"),
        "signature": "— BigLobster",
    },
}

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_BLOCK_TAG = re.compile(r"</?(?:p|h[1-6]|li|ul|ol|tr|td|th|table|div|br|blockquote|figure)\b[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_LINE_MARK = re.compile(r"^[\s>|]*(?:#{1,6}\s+|[-+*]\s+)?")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _env(key: str) -> str:
    return (hermes_config.get_env_value(key) or "").strip()


def _language() -> str:
    return "en" if _env("CUSTOMER_LANG").lower().startswith("en") else "es"


def _name(site_url: str) -> str:
    return _env("CUSTOMER_NAME") or (urlparse(site_url).hostname or "").removeprefix("www.") or site_url


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _sentences(body: Optional[str]) -> list[str]:
    """What a reader sees of a body (Markdown or HTML), one sentence per item."""
    text = _BLOCK_TAG.sub("\n", _COMMENT.sub("", body or ""))
    text = html.unescape(_TAG.sub("", _LINK.sub(r"\1", text)))
    out = []
    for line in text.splitlines():
        line = " ".join(_LINE_MARK.sub("", line).replace("**", "").replace("`", "").split())
        out += [s for s in _SENTENCE_END.split(line) if re.search(r"\w", s)]
    return out


def text_changes(before: Optional[str], after: Optional[str]) -> list[tuple[str, str]]:
    """``(old, new)`` for each passage that reads differently; one side is empty when text was
    only added or only removed."""
    old, new = _sentences(before), _sentences(after)
    return [(" ".join(old[i1:i2]), " ".join(new[j1:j2]))
            for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
            if tag != "equal"]


def _changes_section(t: dict, changes: list[tuple[str, str]]) -> str:
    items = []
    for old, new in changes[:MAX_CHANGES]:
        if old and new:
            items.append(f"{t['before']}: {_clip(old, MAX_TEXT)}\n{t['after']}: {_clip(new, MAX_TEXT)}")
        else:
            items.append(f"{t['added'] if new else t['removed']}: {_clip(new or old, MAX_TEXT)}")
    if len(changes) > MAX_CHANGES:
        items.append(t["more"].format(n=len(changes) - MAX_CHANGES))
    return t["changes"] + "\n" + "\n\n".join(items)


def _send(subject: str, parts: list[str], fallback: Optional[Fallback]) -> dict:
    """``{"sent", "channel", "error"}`` for the job's report; no address, no exception."""
    body = "\n\n".join(parts) + "\n"
    result = maintenance_mail.send(maintenance_mail.customer_address(), subject, body)
    if fallback and result["error"] in maintenance_report.NOT_ATTEMPTED:
        # Only when nothing left Hermes: a send that failed midway may have arrived.
        result = {**fallback(subject, body), "channel": "site_notify"}
    return {"sent": bool(result.get("sent")), "channel": result.get("channel"), "error": result.get("error")}


def _admin_url(site_url: str, edit_url: Optional[str]) -> str:
    return edit_url or f"{site_url.rstrip('/')}/panel"


def _language_list(codes: list[str], lang: str) -> str:
    names = [LANGUAGES[lang].get(code, code) for code in codes]
    if len(names) == 1:
        return names[0]
    joiner = "and" if lang == "en" else ("e" if names[-1].startswith("i") else "y")
    return f"{', '.join(names[:-1])} {joiner} {names[-1]}"


def draft_ready(site_url: str, title: str, *, languages: Optional[list[str]] = None,
                edit_url: Optional[str] = None, fallback: Optional[Fallback] = None) -> dict:
    """Tell the customer a new article waits for them.

    ``languages`` are the translations saved beside it; ``edit_url`` is the post's WordPress
    editor (None on bl-site, whose panel has no address per article).
    """
    lang = _language()
    t = TEXTS[lang]
    values = {"name": _name(site_url), "title": _clip(title, MAX_TITLE)}
    parts = [t["draft"].format(**values),
             t["draft_wp" if edit_url else "draft_bl"].format(url=_admin_url(site_url, edit_url))]
    if languages:
        parts.append(t["translations"].format(languages=_language_list(languages, lang)))
    return _send(t["draft_subject"].format(**values), parts + [t["discard"], t["signature"]], fallback)


def article_updated(site_url: str, title: str, before: Optional[str], after: Optional[str], *,
                    article_url: Optional[str] = None, edit_url: Optional[str] = None,
                    fallback: Optional[Fallback] = None) -> dict:
    """Tell the customer a live article was corrected, what it said before and how to undo it."""
    t = TEXTS[_language()]
    values = {"name": _name(site_url), "title": _clip(title, MAX_TITLE)}
    parts = [t["updated"].format(**values)]
    if article_url:
        parts.append(t["article"].format(url=article_url))
    changes = text_changes(before, after) if before is not None and after is not None else []
    if changes:
        parts.append(_changes_section(t, changes))
    parts.append(t["undo_wp" if edit_url else "undo_bl"].format(url=_admin_url(site_url, edit_url)))
    return _send(t["updated_subject"].format(**values), parts + [t["signature"]], fallback)
