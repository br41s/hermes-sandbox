"""One onboarding screen per service the customer bought, after the connect page's done page.

The done page is the first screen: the website (panel, password, domain) for a Site Launch,
the agents' pace otherwise. It lists every service the order set up, and each gets its own
screen at ``/conectar?g=<key>``: what it does, when and where the first result shows, a link
to its YouTube video when there is one, and «Lo que tienes que hacer»: nothing for most
agents, the steps for the few that need the customer (the chat's code on WordPress, the
receptionist's number, the GEO Scout's sign-ups). Screens chain with «Siguiente» and the last
one goes back to the done page.

Videos are a file, not code, so adding one needs no deploy: ``$HERMES_HOME/bl_connect_guide_videos.json``,
``{"gap-hunter": {"es": "https://youtu.be/…", "en": "…"}}``. Only https YouTube links are
shown, and only as a link (the page's CSP loads nothing from a third party); a service with
no video shows no button.

Pure: no I/O but the videos file, no import of ``pages`` (which imports this).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

VIDEOS_FILENAME = "bl_connect_guide_videos.json"
_VIDEO_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be")

# Display order of the screens; ``site-setup`` is the done page itself, never a screen of its own.
# The user guide to the website and its panel, per language, for a Site Launch customer: on the
# done page and in the panel e-mail. Served by biglobster.top, where the shop's welcome e-mail
# links them too; its user-guides workflow rebuilds both from bl-site-package's
# INSTRUCCIONES-CLIENTE.md and USER-GUIDE.md. Never on the customer's own site.
USER_GUIDE_URLS = {"es": "https://biglobster.top/guia-uso.pdf", "en": "https://biglobster.top/user-guide.pdf"}


def user_guide_url(lang: str) -> str:
    return USER_GUIDE_URLS["en" if lang == "en" else "es"]

ORDER = ("gap-hunter", "product-articles", "onboarding-content", "seo", "infographic", "content-updater",
         "translation-reviewer", "product-sheets", "shorts", "geo-scout", "maintenance", "chat", "voice")

# The agents that write blog posts: their screen says how often and how they are published.
WRITES_POSTS = ("gap-hunter", "product-articles")

# Each service: name, what it does, when/where its first result shows (``{where_blog}`` and
# ``{history}`` are the platform's), and what the customer has to do (None = nothing).
# ``chat`` and ``voice`` take their «what to do» from the live blocks the routes build.
_GUIDES: dict[str, dict[str, tuple[str, str, str, Optional[str]]]] = {
    "gap-hunter": {
        "es": ("Content Gap Hunter",
               "Busca las preguntas que tus clientes hacen en internet y que tu web todavía no responde, y "
               "escribe un artículo para cada una, con sus fuentes.",
               "Los artículos aparecen {where_blog}.", None),
        "en": ("Content Gap Hunter",
               "Finds the questions your customers ask online that your website doesn't answer yet, and writes "
               "an article for each one, with its sources.",
               "The articles show up {where_blog}.", None),
    },
    "product-articles": {
        "es": ("Product Guide Agent",
               "Escribe guías de compra («cómo elegir…», «X o Y») con productos reales de tu tienda, con sus "
               "fotos y un botón para comprar cada uno. El precio lo pone tu web, siempre al día.",
               "Las guías aparecen {where_blog}.", None),
        "en": ("Product Guide Agent",
               "Writes buying guides («how to choose…», «X or Y») with real products from your shop, with their "
               "photos and a button to buy each one. Your website sets the price, always up to date.",
               "The guides show up {where_blog}.", None),
    },
    "onboarding-content": {
        "es": ("Onboarding Content Agent",
               "Trabaja una sola vez, al empezar: escribe los primeros artículos de tu blog y mejora los textos "
               "de tus páginas a partir de lo que ya cuenta tu web.",
               "Empieza a los pocos minutos de la puesta en marcha. Lo que escribe aparece {where_blog}.", None),
        "en": ("Onboarding Content Agent",
               "Works once, at the start: writes your blog's first articles and improves your pages' text from "
               "what your website already says.",
               "It starts a few minutes after setup. What it writes shows up {where_blog}.", None),
    },
    "seo": {
        "es": ("SEO/GEO On-Site",
               "Revisa los títulos, descripciones y enlaces de tus páginas para que Google y los asistentes de "
               "IA las entiendan mejor, y arregla los enlaces rotos.",
               "No escribe artículos: mejora lo que ya tienes. {history}", None),
        "en": ("SEO/GEO On-Site",
               "Reviews your pages' titles, descriptions and links so Google and AI assistants understand them "
               "better, and fixes broken links.",
               "It doesn't write articles: it improves what you already have. {history}", None),
    },
    "infographic": {
        "es": ("Infographic Engineer",
               "Añade a tus artículos un gráfico o una tabla que resume lo importante, pensado para leerse bien "
               "en el móvil. Uno por artículo.",
               "Empieza por los artículos que ya tienes; cuando todos tienen el suyo, espera a los nuevos.", None),
        "en": ("Infographic Engineer",
               "Adds a chart or a table to your articles that sums up what matters, made to read well on a "
               "phone. One per article.",
               "It starts with the articles you already have; once each has one, it waits for new ones.", None),
    },
    "content-updater": {
        "es": ("Content Updater",
               "Repasa tus artículos antiguos, uno cada vez, y corrige los datos que han cambiado (precios, "
               "normas, plazos) con una fuente oficial. Si no la encuentra, quita el dato en vez de inventarlo.",
               "Cada artículo se revisa como mucho una vez al año. Cuando cambia uno, te escribe con lo que "
               "decía antes y lo que dice ahora. {history}", None),
        "en": ("Content Updater",
               "Goes over your older articles, one at a time, and corrects facts that have changed (prices, "
               "rules, deadlines) from an official source. If it finds none, it removes the fact rather than "
               "make one up.",
               "Each article is reviewed at most once a year. When it changes one, it e-mails you what it "
               "said before and what it says now. {history}", None),
    },
    "translation-reviewer": {
        "es": ("Translation Reviewer",
               "Tu web traduce sola tus artículos a tus otros idiomas. Este agente repasa esas traducciones, "
               "una cada vez, y las reescribe para que suenen naturales.",
               "Trabaja cuando tu web tiene más de un idioma activo. {history}", None),
        "en": ("Translation Reviewer",
               "Your website translates your articles into your other languages by itself. This agent goes "
               "over those translations, one at a time, and rewrites them to sound natural.",
               "It works once your website has more than one language live. {history}", None),
    },
    "product-sheets": {
        "es": ("Product Sheet Writer",
               "Escribe las fichas de producto que el catálogo de tu distribuidor trae incompletas, a partir de "
               "sus datos técnicos, su código de barras y sus documentos.",
               "Prepara unas cuantas cada día. Las ves en tu panel, en Productos.", None),
        "en": ("Product Sheet Writer",
               "Writes the product sheets your distributor's catalogue leaves incomplete, from its technical "
               "data, barcode and documents.",
               "It prepares a few every day. You see them in your panel, under Productos.", None),
    },
    "shorts": {
        "es": ("Social Shorts",
               "Convierte tus artículos en vídeos verticales cortos para Instagram Reels y TikTok, cada uno con "
               "su texto para publicarlo.",
               "Prepara de 3 a 5 vídeos a partir de cada artículo.",
               "Publica tú los vídeos en tus redes: así salen desde tu propia cuenta. Cada vídeo va con el "
               "texto que conviene poner al subirlo."),
        "en": ("Social Shorts",
               "Turns your articles into short vertical videos for Instagram Reels and TikTok, each with its "
               "text for posting.",
               "It makes 3 to 5 videos from each article.",
               "Post the videos on your networks yourself: that way they come from your own account. Each video "
               "comes with the text to use when you upload it."),
    },
    "geo-scout": {
        "es": ("Off-Site GEO Scout",
               "Busca fuera de tu web los sitios donde conviene que aparezca tu negocio (directorios, guías, "
               "foros, medios del sector) para que los asistentes de IA lo conozcan y lo recomienden.",
               "Te escribe por correo una vez por semana con lo que ha encontrado.",
               "Lee el correo semanal y date de alta en los sitios que te propone, empezando por los primeros "
               "de la lista. Esas altas las haces tú porque son cuentas a nombre de tu negocio: el correo te "
               "dice dónde y qué poner."),
        "en": ("Off-Site GEO Scout",
               "Looks outside your website for the places your business should appear (directories, guides, "
               "forums, trade media) so AI assistants know it and recommend it.",
               "It e-mails you once a week with what it found.",
               "Read the weekly e-mail and sign up on the places it suggests, starting with the first ones on "
               "the list. You do those sign-ups yourself because they are accounts in your business's name: "
               "the e-mail tells you where and what to enter."),
    },
    "maintenance": {
        "es": ("Website Maintenance",
               "{maintenance_what}",
               "Cada mañana te escribe con el resultado de la revisión, y el día 1 de cada mes te manda un "
               "resumen.{maintenance_extra}", None),
        "en": ("Website Maintenance",
               "{maintenance_what}",
               "Every morning it e-mails you the result of the check, and on the 1st of each month it sends "
               "you a summary.{maintenance_extra}", None),
    },
    "chat": {
        "es": ("Chat Assistant",
               "Atiende a quien escribe en el chat de tu web con lo que cuenta tu web y las reglas que tú le "
               "des, y te pasa la conversación cuando hace falta una persona.",
               "Contesta desde el primer mensaje, a cualquier hora.", None),
        "en": ("Chat Assistant",
               "Answers whoever writes in your website's chat with what your website says and the rules you "
               "give it, and hands you the conversation when a person is needed.",
               "It answers from the first message, at any hour.", None),
    },
    "voice": {
        "es": ("Recepcionista telefónica",
               "Contesta las llamadas de tu negocio con una voz natural, con lo que cuenta tu web y las reglas "
               "que tú le des, y te pasa el recado.",
               "Empieza a contestar en cuanto tus llamadas le lleguen.", None),
        "en": ("Phone receptionist",
               "Answers your business's calls in a natural voice, with what your website says and the rules "
               "you give it, and passes the message on to you.",
               "It starts answering as soon as your calls reach it.", None),
    },
}

_WHERE = {
    "es": {"blog_bl": "en tu panel, en Blog", "blog_wp": "en tu WordPress, en Entradas",
           "history_bl": "Si un cambio no te gusta, lo deshaces desde tu panel (Historial).",
           "history_wp": "WordPress guarda la versión anterior en las revisiones de cada entrada.",
           # What Website Maintenance does, by platform: on a BigLobster website it is also the
           # hosting (the site runs on our servers); on WordPress the hosting stays the customer's.
           "maint_what_bl": ("Tu web vive en nuestros servidores, en Europa, y nos ocupamos de que siga en marcha: el "
                             "alojamiento, el certificado https y las actualizaciones de la web van incluidos. Cada día "
                             "comprueba que esté en línea, que los formularios y los pedidos lleguen, que no haya enlaces "
                             "rotos y que cargue rápido, arregla lo que puede y guarda una copia de seguridad (las tres "
                             "últimas), para recuperarla si algo se rompe. Tú no tienes que pensar en la web: si algo "
                             "falla, lo sabemos antes que tus clientes."),
           "maint_what_wp": ("Cada día comprueba que tu web esté en línea, que los formularios funcionen, que no haya "
                             "enlaces rotos, que el certificado https no caduque y que cargue rápido, arregla lo que "
                             "puede y guarda una copia de seguridad (las tres últimas), para recuperarla si algo se "
                             "rompe. Tú no tienes que pensar en la web: si algo falla, lo sabemos antes que tus "
                             "clientes."),
           "maint_bl": (" Cada mañana te llega también un correo que empieza por «TEST:»: es la prueba diaria de que "
                        "tu formulario funciona, no tienes que responderlo.")},
    "en": {"blog_bl": "in your panel, under Blog", "blog_wp": "in your WordPress, under Posts",
           "history_bl": "If you don't like a change, you undo it from your panel (History).",
           "history_wp": "WordPress keeps the previous version in each post's revisions.",
           "maint_what_bl": ("Your website lives on our servers, in Europe, and we keep it running: hosting, the https "
                             "certificate and the website's updates are included. Every day it checks that it's online, "
                             "that forms and orders get through, that no link is broken and that it loads fast, fixes "
                             "what it can and keeps a backup (the last three), to restore if something breaks. You "
                             "don't have to think about your website: if something fails, we know before your "
                             "customers do."),
           "maint_what_wp": ("Every day it checks that your website is online, that its forms work, that no link is "
                             "broken, that the https certificate doesn't expire and that it loads fast, fixes what it "
                             "can and keeps a backup (the last three), to restore if something breaks. You don't have "
                             "to think about your website: if something fails, we know before your customers do."),
           "maint_bl": (" Every morning you also get an e-mail starting with «TEST:»: it's the daily proof that your "
                        "form works, there's no need to answer it.")},
}

_T = {
    "es": {"what": "Qué hace", "when": "Cuándo y dónde lo ves", "todo": "Lo que tienes que hacer",
           "nothing": "Nada. Ya está trabajando: no tienes que configurar nada.",
           "video": "Ver el vídeo en YouTube", "of": "{i} de {n}", "next": "Siguiente: {name}",
           "back": "Volver al resumen", "all": "Ver todos tus servicios",
           "list_title": "Tus servicios, uno a uno",
           "list_intro": ("Cada uno tiene su pantalla: qué hace, su vídeo y, si hace falta, lo que tienes que hacer "
                          "tú, explicado paso a paso."),
           "start": "Empezar por {name}", "working": "Trabajando", "needs_you": "Te falta un paso",
           "ongoing": "Te escribe cada semana"},
    "en": {"what": "What it does", "when": "When and where you see it", "todo": "What you need to do",
           "nothing": "Nothing. It's already working: there's nothing for you to set up.",
           "video": "Watch the video on YouTube", "of": "{i} of {n}", "next": "Next: {name}",
           "back": "Back to the summary", "all": "See all your services",
           "list_title": "Your services, one by one",
           "list_intro": ("Each one has its own screen: what it does, its video and, when needed, what you have to "
                          "do, step by step."),
           "start": "Start with {name}", "working": "Working", "needs_you": "One step left",
           "ongoing": "Writes to you every week"},
}


def _l(lang: str) -> str:
    return "en" if lang == "en" else "es"


def text(lang: str, key: str) -> str:
    return _T[_l(lang)][key]


def name(key: str, lang: str) -> str:
    return _GUIDES[key][_l(lang)][0]


def keys_for(agents: list, chat: bool, voice: bool, dropped: Optional[list] = None) -> list[str]:
    """The screens of an order, in display order: its agents (those with a guide, minus the ones
    its profile could not take) and the chat and the receptionist when it has them."""
    have = {a for a in agents or [] if isinstance(a, str)} - set(dropped or [])
    if chat:
        have.add("chat")
    if voice:
        have.add("voice")
    return [key for key in ORDER if key in have]


def video_for(key: str, lang: str) -> Optional[str]:
    """The service's YouTube link in ``lang`` from the videos file, or None.

    Anything but an https YouTube URL is ignored, so a typo in the file never puts an arbitrary
    link on a customer's page; a missing or broken file means no video anywhere.
    """
    home = os.environ.get("HERMES_HOME") or ""
    if not home:
        return None
    try:
        data = json.loads((Path(home) / VIDEOS_FILENAME).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    entry = data.get(key) if isinstance(data, dict) else None
    url = entry.get(_l(lang)) if isinstance(entry, dict) else None
    if not isinstance(url, str) or len(url) > 300:
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in _VIDEO_HOSTS or parsed.username:
        return None
    return url.strip()


def parts(key: str, lang: str, bl_site: bool) -> dict[str, Optional[str]]:
    """A screen's plain-text pieces: ``name``, ``what``, ``when`` and ``todo`` (None = nothing to do)."""
    lang = _l(lang)
    title, what, when, todo = _GUIDES[key][lang]
    where = _WHERE[lang]
    when = when.format(where_blog=where["blog_bl" if bl_site else "blog_wp"],
                       history=where["history_bl" if bl_site else "history_wp"],
                       maintenance_extra=where["maint_bl"] if bl_site else "")
    if key == "maintenance":
        what = what.format(maintenance_what=where["maint_what_bl" if bl_site else "maint_what_wp"])
    return {"name": title, "what": what, "when": when, "todo": todo}


def needs_you(key: str, done: dict) -> bool:
    """Whether the service still waits on the customer: the chat's code on WordPress, the
    receptionist's number or test call (set by the routes from the live state)."""
    return bool(done.get(f"{key}_action"))
