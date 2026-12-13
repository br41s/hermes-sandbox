"""The connect page's HTML, in Spanish (fork-owned).

Server-rendered, no JavaScript: four short steps a customer can do on a phone. Every value
that came from a request or a site is escaped with ``html.escape``; nothing a fetched site
answered is ever shown, only fixed messages chosen by code.
"""

from __future__ import annotations

from html import escape
from typing import Optional


# Fixed messages for the codes flow and routes produce.
MESSAGES = {
    "invalid_url": "Esa dirección no parece una web. Escríbela como aparece en el navegador, por ejemplo tutienda.es.",
    "unreachable": "No hemos podido abrir esa web desde aquí. Comprueba la dirección y que la web esté en línea.",
    "unknown": "No reconocemos la plataforma de esa web. Escríbenos y lo vemos contigo.",
    "too_many": "Demasiados intentos con este enlace. Escríbenos y lo resolvemos.",
    "app_passwords_off": (
        "Tu WordPress tiene desactivadas las «contraseñas de aplicación», que es como nos das acceso sin "
        "darnos tu contraseña. Suele desactivarlas un plugin de seguridad (Wordfence, iThemes, All In One "
        "WP Security…): actívalas en sus ajustes, o pídeselo a quien te lleva la web, y vuelve a probar."),
    "rejected": "Has cancelado la autorización en WordPress. Puedes volver a intentarlo cuando quieras.",
    "wrong_site": "WordPress nos ha devuelto otra web distinta de la que escribiste. Empieza de nuevo.",
    "login_refused": (
        "WordPress no acepta el acceso que acabas de aprobar. A veces el alojamiento borra la cabecera "
        "de autorización: pide a tu proveedor que la permita para la API de WordPress, y vuelve a probar."),
    "cannot_edit_posts": "El usuario con el que has aprobado no puede escribir entradas. Usa uno con rol Autor, Editor o Administrador.",
    "cannot_upload": "El usuario con el que has aprobado no puede subir imágenes. Usa uno con rol Autor, Editor o Administrador.",
    "post_write_failed": "Hemos podido entrar, pero tu WordPress no nos deja guardar una entrada de prueba. Revisa los plugins de seguridad.",
    "media_write_failed": "Hemos podido entrar, pero tu WordPress no nos deja subir una imagen de prueba. Revisa los plugins de seguridad.",
    "site_error": "Tu WordPress ha dado un error al comprobar el acceso. Vuelve a intentarlo en unos minutos.",
    "openrouter_failed": "OpenRouter no ha confirmado la conexión. Vuelve a pulsar el botón para intentarlo otra vez.",
    "invalid_api_key": "Alguna de las claves no funciona (OpenRouter o FAL). Revísalas y vuelve a intentarlo.",
    "in_progress": "Ya estamos preparando tus agentes. Recarga la página en un minuto.",
    "failed": "No hemos podido terminar la puesta en marcha. Ya nos ha llegado el aviso y te escribimos hoy mismo.",
}

PLATFORM_NAMES = {"shopify": "Shopify", "wix": "Wix", "squarespace": "Squarespace", "webflow": "Webflow",
                  "ghost": "Ghost", "bl-site": "BigLobster"}

_STYLE = """
body{margin:0;font:17px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;background:#f6f3ee;color:#1d1b19}
main{max-width:34rem;margin:0 auto;padding:2.5rem 1.25rem 4rem}
h1{font-size:1.6rem;line-height:1.2;margin:0 0 .5rem}
.steps{display:flex;gap:.4rem;margin:0 0 1.75rem;padding:0;list-style:none;font-size:.85rem;color:#6b645c}
.steps li{flex:1;border-top:4px solid #ddd5ca;padding-top:.35rem}
.steps li.done,.steps li.now{border-color:#c2410c;color:#1d1b19}
.card{background:#fff;border-radius:16px;padding:1.5rem;box-shadow:0 1px 3px rgba(0,0,0,.08)}
label{display:block;font-weight:600;margin:1rem 0 .35rem}
input[type=text],input[type=url],select{width:100%;box-sizing:border-box;padding:.7rem .8rem;font:inherit;border:1px solid #c9c0b4;border-radius:10px}
.choice{display:flex;gap:.6rem;align-items:flex-start;margin:.5rem 0;font-weight:400}
.button{display:inline-block;margin-top:1.25rem;padding:.8rem 1.3rem;border:0;border-radius:999px;background:#c2410c;color:#fff;font:inherit;font-weight:700;text-decoration:none;cursor:pointer}
.link{background:none;border:0;padding:0;color:#c2410c;font:inherit;text-decoration:underline;cursor:pointer}
.notice{background:#fff4e5;border-left:4px solid #c2410c;padding:.8rem 1rem;border-radius:8px;margin:0 0 1.25rem}
.ok{background:#ecf7ee;border-left-color:#2f7d43}
small,.muted{color:#6b645c}
"""

_STEPS = ("Tu web", "Autorizar", "OpenRouter", "Ajustes")


def _steps(current: int) -> str:
    items = "".join(
        f'<li class="{"done" if i < current else "now" if i == current else ""}">{escape(name)}</li>'
        for i, name in enumerate(_STEPS))
    return f'<ol class="steps" aria-label="Pasos">{items}</ol>'


def _page(title: str, body: str, step: Optional[int] = None, notice: Optional[str] = None) -> str:
    notice_html = f'<p class="notice" role="alert">{escape(MESSAGES.get(notice, notice))}</p>' if notice else ""
    return (
        '<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex,nofollow">'
        f"<title>{escape(title)} · BigLobster</title><style>{_STYLE}</style></head><body><main>"
        f"{_steps(step) if step is not None else ''}<h1>{escape(title)}</h1>{notice_html}{body}"
        "</main></body></html>"
    )


def _csrf(session: dict) -> str:
    return f'<input type="hidden" name="csrf" value="{escape(session["csrf"])}">'


def error(title: str, text: str) -> str:
    return _page(title, f'<div class="card"><p>{escape(text)}</p></div>')


def _site_step(session: dict, notice: Optional[str]) -> str:
    order = session["order"]
    site = session.get("site") or {}
    if site.get("authorize"):
        body = (
            f'<div class="card"><p>Tu web <strong>{escape(site["url"])}</strong> es un WordPress.</p>'
            "<p>Pulsa el botón: se abrirá tu propio WordPress y te pedirá aprobar el acceso de BigLobster. "
            "Así tus agentes pueden publicar sin que nos des tu contraseña, y puedes retirar el acceso cuando "
            "quieras desde tu perfil de WordPress.</p>"
            "<p class=\"muted\">Entra con un usuario que pueda publicar entradas (Autor, Editor o Administrador).</p>"
            f'<a class="button" href="{escape(site["authorize_link"])}" rel="noreferrer">Autorizar en mi WordPress</a>'
            f'<form method="post" action="/conectar">{_csrf(session)}<input type="hidden" name="action" value="restart">'
            '<p><button class="link" type="submit">No es esta web, cambiarla</button></p></form></div>'
        )
        return _page("Autoriza a tus agentes", body, step=1, notice=notice)
    unsupported = PLATFORM_NAMES.get(site.get("platform") or "")
    extra = ""
    if unsupported:
        extra = (f'<p class="notice">Tu web es {escape(unsupported)}. De momento conectamos webs WordPress; '
                 "escríbenos y te contamos cuándo llega la tuya o qué alternativa tienes.</p>")
    body = (
        f"<p>Hola, {escape(order['client_name'])}. En cuatro pasos tus agentes quedan trabajando en tu web.</p>"
        f'{extra}<div class="card"><form method="post" action="/conectar">{_csrf(session)}'
        '<input type="hidden" name="action" value="site">'
        '<label for="url">¿Cuál es la dirección de tu web?</label>'
        f'<input id="url" name="url" type="text" inputmode="url" autocomplete="url" required '
        f'placeholder="tutienda.es" value="{escape(site.get("typed", ""))}">'
        '<button class="button" type="submit">Continuar</button></form></div>'
    )
    return _page("Conecta tu web", body, step=0, notice=notice)


def _openrouter_step(session: dict, notice: Optional[str]) -> str:
    body = (
        '<p class="notice ok">Tu WordPress está conectado.</p><div class="card">'
        "<p>Tus agentes escriben con inteligencia artificial a través de <strong>OpenRouter</strong>, en tu propia "
        "cuenta: pagas solo lo que usan (unos céntimos por artículo) y puedes poner un límite de gasto o retirar "
        "el acceso en cualquier momento.</p><p>Pulsa el botón, entra o crea tu cuenta en OpenRouter y acepta.</p>"
        f'<a class="button" href="{escape(session["openrouter_link"])}" rel="noreferrer">Conectar OpenRouter</a></div>'
    )
    return _page("Conecta OpenRouter", body, step=2, notice=notice)


# The paces the settings step marks «(recomendado)»: enough to keep a blog alive, few enough
# that each article gets read and indexed before the next.
RECOMMENDED_RUNS = (1, 2)


def _choices_step(session: dict, notice: Optional[str]) -> str:
    runs = int(session["order"].get("runs_per_week") or 2)
    options = "".join(
        f'<option value="{n}"{" selected" if n == runs else ""}>{n} {"vez" if n == 1 else "veces"} por semana'
        f'{" (a diario)" if n == 7 else ""}{" (recomendado)" if n in RECOMMENDED_RUNS else ""}</option>'
        for n in range(1, 8))
    modes = session.get("publish_modes") or ["live", "draft"]
    live = "live" in modes
    mode_html = (
        f'<label class="choice"><input type="radio" name="publish_mode" value="live"{" checked" if live else ""}{"" if live else " disabled"}>'
        "<span><strong>Publicar directamente.</strong> Cada artículo sale en tu blog en cuanto está listo.</span></label>"
        f'<label class="choice"><input type="radio" name="publish_mode" value="draft"{"" if live else " checked"}>'
        "<span><strong>Dejarlos como borrador.</strong> Los revisas y publicas tú desde WordPress (Entradas).</span></label>"
    )
    if not live:
        mode_html += '<p class="muted">El usuario que has conectado no puede publicar, así que quedarán como borrador.</p>'
    body = (
        '<p class="notice ok">OpenRouter está conectado.</p><div class="card">'
        f'<form method="post" action="/conectar">{_csrf(session)}<input type="hidden" name="action" value="finish">'
        f"<fieldset style=\"border:0;padding:0;margin:0\"><legend><strong>¿Cómo se publican los artículos?</strong></legend>{mode_html}</fieldset>"
        f'<label for="runs">¿Cada cuánto escriben?</label><select id="runs" name="runs_per_week">{options}</select>'
        '<p class="muted"><strong>Recomendado: 1 o 2 artículos por semana.</strong> Para la mayoría de negocios '
        'funciona mejor que publicar a diario: da tiempo a que cada artículo se lea y se posicione.</p>'
        '<label for="fal">Clave de FAL para las imágenes de portada <small>(opcional)</small></label>'
        '<input id="fal" name="fal_key" type="text" autocomplete="off" spellcheck="false">'
        '<p class="muted">Sin ella los artículos salen sin imagen de portada. Puedes añadirla más tarde.</p>'
        '<button class="button" type="submit">Poner en marcha mis agentes</button></form></div>'
    )
    return _page("Último paso", body, step=3, notice=notice)


def _pace(runs: int, first_article: bool = False) -> str:
    """«Escribirán un artículo 2 veces por semana.», or nothing for an order from before.

    With ``first_article`` the first one is already queued (``provision(first_article_now=True)``):
    it starts five minutes after setup, and the cadence counts from today.
    """
    if not 1 <= runs <= 7:
        return ""
    often = "cada día" if runs == 7 else ("una vez por semana" if runs == 1 else f"{runs} veces por semana")
    if not first_article:
        return f"<p>Escribirán un artículo {often}.</p>"
    then = "uno cada día" if runs == 7 else ("uno por semana" if runs == 1 else f"{runs} por semana")
    return (
        "<p><strong>Tu primer artículo empieza a escribirse en 5 minutos</strong> y suele estar listo en "
        f"un cuarto de hora. A partir de ahí, escribirán {then}.</p>"
        '<p class="muted">Los agentes solo escriben sobre lo que tu web cuenta de tu negocio: sus páginas, '
        "productos y artículos. Si tu web todavía no tiene contenido propio, esperarán a que lo tenga.</p>"
    )


def _done_step(session: dict, notice: Optional[str]) -> str:
    done = session.get("done") or {}
    pace = _pace(int(done.get("runs_per_week") or 0), bool(done.get("first_article")))
    mode = ("Los artículos quedarán como borrador en WordPress para que los revises."
            if done.get("publish_mode") == "draft" else "Los artículos se publicarán directamente en tu blog.")
    body = (
        f'<div class="card"><p>Tus agentes ya están trabajando en <strong>{escape(done.get("site_url", ""))}</strong>.</p>'
        f"{pace}<p>{escape(mode)}</p>"
        "<p class=\"muted\">Puedes retirar el acceso cuando quieras: en WordPress, Usuarios → Perfil → Contraseñas de "
        "aplicación; en OpenRouter, Settings → Keys. Si lo haces, escríbenos para dar de baja el servicio.</p></div>"
    )
    return _page("¡Listo!", body, step=4, notice=notice)


_STEP_PAGES = {"site": _site_step, "openrouter": _openrouter_step, "choices": _choices_step, "done": _done_step}


def unsupported_agents(agents: list[str]) -> str:
    """The order includes an agent we cannot connect to WordPress by ourselves yet."""
    return error(
        "Este pedido lo activamos nosotros",
        "Tu pedido incluye agentes que todavía no se pueden conectar solos a una web WordPress "
        f"({', '.join(agents)}). Ya nos ha llegado el aviso: te escribimos hoy mismo para ponerlos en marcha contigo.")


def render(session: dict, notice: Optional[str] = None) -> str:
    """The page for where ``session`` is in the flow."""
    return _STEP_PAGES.get(session.get("step"), _site_step)(session, notice)

