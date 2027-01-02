"""The connect page's HTML, in Spanish or English (fork-owned).

Server-rendered, no JavaScript: four short steps a customer can do on a phone, with one key
only, the customer's own OpenRouter. Every value that
came from a request or a site is escaped with ``html.escape``; nothing a fetched site
answered is ever shown, only fixed messages chosen by code.

The language is the order link's ``lang`` ("es" unless it says "en"), carried in the
session's order. Spanish is the default and its text is the text the page always had.
"""

from __future__ import annotations

from html import escape
from typing import Optional

from hermes_cli.bl_connect import guides, search_console
from tools.site_adapters.writing_pace import SOFT_START_MAX

LANGS = ("es", "en")


def lang_of(order: Optional[dict]) -> str:
    """``"en"`` for an order link that asks for English, else ``"es"``."""
    return "en" if isinstance(order, dict) and order.get("lang") == "en" else "es"


def _lang(session: dict) -> str:
    return lang_of(session.get("order"))


# Fixed messages for the codes flow and routes produce.
MESSAGES = {
    "invalid_url": "Esa dirección no parece una web. Escríbela como aparece en el navegador, por ejemplo tutienda.es.",
    "unreachable": "No hemos podido abrir esa web desde aquí. Comprueba la dirección y que la web esté en línea.",
    "unknown": "No reconocemos la plataforma de esa web. Escríbenos y lo vemos contigo.",
    "too_many": "Demasiados intentos con este enlace. Escríbenos y lo resolvemos.",
    "password_short": "La contraseña necesita al menos 10 caracteres.",
    "password_long": "La contraseña puede tener como mucho 200 caracteres.",
    "password_mismatch": "Las dos contraseñas no coinciden. Escríbela otra vez en los dos campos.",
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
    "invalid_api_key": "Tu clave de OpenRouter no funciona. Vuelve a conectar OpenRouter para intentarlo otra vez.",
    "openrouter_budget": (
        "Tu cuenta de OpenRouter está conectada, pero no deja gastar ahora: ha llegado a su límite de gasto "
        "o no le queda saldo. Sube el límite o añade saldo en openrouter.ai (Settings → Credits, o el "
        "presupuesto de tu workspace) y vuelve a pulsar el botón de abajo. No hace falta volver a conectarla."),
    "in_progress": "Ya estamos preparando tus agentes. Recarga la página en un minuto.",
    "failed": "No hemos podido terminar la puesta en marcha. Vuelve a intentarlo en unos minutos.",
    "panel_login_refused": "Tu panel no acepta esa contraseña. Escríbela tal como la usas para entrar en tu panel y vuelve a probar.",
    "panel_rate_limited": "Tu panel ha bloqueado los intentos durante unos minutos. Espera un poco y vuelve a probar.",
    "panel_check_failed": "No hemos podido comprobar la contraseña en tu panel. Vuelve a probar en unos minutos.",
    "not_owner": ("Tus agentes ya trabajan en esta web con otro usuario de WordPress. Autoriza con ese mismo "
                  "usuario para añadir los nuevos."),
    "questionnaire_missing": ("Faltan datos: el nombre de tu empresa, el sector, el correo y los datos legales "
                              "(razón social, NIF o CIF y domicilio fiscal) son obligatorios."),
    "questionnaire_email": "Ese correo no parece válido. Escribe una sola dirección, por ejemplo hola@tuempresa.es.",
    "questionnaire_url": "La dirección del logo o de tu web anterior debe empezar por https:// y abrirse desde internet.",
    "questionnaire_whatsapp": "Ese WhatsApp no parece válido. Escribe un solo número, con el prefijo del país: +34 600 00 00 00.",
    "questionnaire_phone": "Ese teléfono no parece válido. Escribe un solo número, por ejemplo +34 971 00 00 00.",
    "questionnaire_legal_id": "Ese NIF o CIF no es correcto: la letra o el dígito de control no coincide. Revísalo.",
    "questionnaire_old_site": ("No hemos podido abrir la web que tienes ahora, y de ella sacamos los textos de la nueva. "
                               "Revisa la dirección, o deja esa casilla vacía si ya no está en línea."),
    "questionnaire_invalid": "Algún dato no es válido. Revisa el sector y el tipo de negocio y vuelve a intentarlo.",
    "q_required": "Esta pregunta es obligatoria: escribe tu respuesta para seguir.",
    "voice_bad_number": ("Ese número no parece válido. Escríbelo con el prefijo del país, por ejemplo +34 986 123 "
                         "456."),
    "voice_number_taken": "Ese número ya lo usa otra recepcionista. Escribe otro.",
    "voice_not_ready": ("Tu recepcionista aún no está lista para eso. Vuelve a abrir este enlace en unos minutos."),
    "whatsapp_bad_ids": ("Los dos identificadores son solo números, y distintos: cópialos de Step 2 en tu app de Meta. "
                         "El teléfono no vale."),
    "whatsapp_bad_token": "Ese token no parece completo. Cópialo entero, sin espacios, y vuelve a pegarlo.",
    "whatsapp_taken": "Ese número ya está conectado por otro cliente. Comprueba el Phone Number ID.",
    "whatsapp_not_ready": "Todavía no podemos conectar tu WhatsApp. Vuelve a abrir este enlace en unos minutos.",
}

MESSAGES_EN = {
    "invalid_url": "That doesn't look like a website address. Type it as it appears in your browser, for example yourshop.com.",
    "unreachable": "We couldn't open that website from here. Check the address and that the site is online.",
    "unknown": "We don't recognise that website's platform. Write to us and we'll look at it with you.",
    "too_many": "Too many attempts with this link. Write to us and we'll sort it out.",
    "password_short": "The password needs at least 10 characters.",
    "password_long": "The password can have at most 200 characters.",
    "password_mismatch": "The two passwords don't match. Type it again in both fields.",
    "app_passwords_off": (
        "Your WordPress has «application passwords» turned off, which is how you give us access without "
        "giving us your password. A security plugin usually turns them off (Wordfence, iThemes, All In One "
        "WP Security…): turn them on in its settings, or ask whoever runs your site, and try again."),
    "rejected": "You cancelled the authorization in WordPress. You can try again whenever you like.",
    "wrong_site": "WordPress sent us back a different site from the one you typed. Please start again.",
    "login_refused": (
        "WordPress doesn't accept the access you just approved. Sometimes the hosting strips the "
        "authorization header: ask your provider to allow it for the WordPress API, and try again."),
    "cannot_edit_posts": "The user you approved with can't write posts. Use one with the Author, Editor or Administrator role.",
    "cannot_upload": "The user you approved with can't upload images. Use one with the Author, Editor or Administrator role.",
    "post_write_failed": "We could sign in, but your WordPress won't let us save a test post. Check your security plugins.",
    "media_write_failed": "We could sign in, but your WordPress won't let us upload a test image. Check your security plugins.",
    "site_error": "Your WordPress returned an error while we checked the access. Try again in a few minutes.",
    "openrouter_failed": "OpenRouter didn't confirm the connection. Press the button again to retry.",
    "invalid_api_key": "Your OpenRouter key doesn't work. Connect OpenRouter again to retry.",
    "openrouter_budget": (
        "Your OpenRouter account is connected, but it can't spend right now: it has reached its spending "
        "limit or has no credit left. Raise the limit or add credit at openrouter.ai (Settings → Credits, or "
        "your workspace's budget) and press the button below again. No need to connect it again."),
    "in_progress": "We're already setting up your agents. Reload the page in a minute.",
    "failed": "We couldn't finish the setup. Try again in a few minutes.",
    "panel_login_refused": "Your panel doesn't accept that password. Type it exactly as you use it to sign in to your panel and try again.",
    "panel_rate_limited": "Your panel has blocked sign-in attempts for a few minutes. Wait a little and try again.",
    "panel_check_failed": "We couldn't check the password on your panel. Try again in a few minutes.",
    "not_owner": ("Your agents already work on this site as another WordPress user. Authorize as that same user "
                  "to add the new ones."),
    "questionnaire_missing": ("Some details are missing: your company's name, the sector, the e-mail and the legal "
                              "details (registered name, tax ID and registered address) are required."),
    "questionnaire_email": "That e-mail doesn't look valid. Type one address, for example hello@yourcompany.com.",
    "questionnaire_url": "The address of the logo or of your old site must start with https:// and open from the internet.",
    "questionnaire_whatsapp": "That WhatsApp number doesn't look valid. Type one number, with its country code: +34 600 00 00 00.",
    "questionnaire_phone": "That phone number doesn't look valid. Type one number, for example +34 971 00 00 00.",
    "questionnaire_legal_id": "That Spanish tax ID isn't right: its control letter or digit doesn't match. Please check it.",
    "questionnaire_old_site": ("We couldn't open your current website, and the new one's text comes from it. Check the "
                               "address, or leave that field empty if it is no longer online."),
    "questionnaire_invalid": "Some detail isn't valid. Check the sector and the type of business and try again.",
    "q_required": "This question is required: type your answer to go on.",
    "voice_bad_number": ("That number doesn't look valid. Write it with the country code, e.g. +34 986 123 456."),
    "voice_number_taken": "That number is already used by another receptionist. Enter another one.",
    "voice_not_ready": "Your receptionist isn't ready for that yet. Open this link again in a few minutes.",
    "whatsapp_bad_ids": ("Both ids are digits only, and different: copy them from Step 2 in your Meta app. "
                         "The phone number won't do."),
    "whatsapp_bad_token": "That token doesn't look complete. Copy all of it, without spaces, and paste it again.",
    "whatsapp_taken": "That number is already connected by another customer. Check the Phone Number ID.",
    "whatsapp_not_ready": "We can't connect your WhatsApp yet. Open this link again in a few minutes.",
}

_MESSAGES = {"es": MESSAGES, "en": MESSAGES_EN}

# The platforms the page provisions on (``flow.CONNECTABLE``): no «we can't connect it» notice.
CONNECTABLE = ("wordpress", "bl-site")

PLATFORM_NAMES = {"shopify": "Shopify", "wix": "Wix", "squarespace": "Squarespace", "webflow": "Webflow",
                  "ghost": "Ghost", "bl-site": "BigLobster"}

# The order link's ``manual`` keys (BigLobster's SKU without ``agent-`` and ``-anual``): the
# agents of the order this page does not set up, which we activate by hand. The Off-Site GEO
# Scout is not one since 2026-12-14: it arrives in ``agents`` as ``geo-scout``. Nor the Chat
# Assistant since step 8 of Site Launch: this page sets it up (``chat.py``), from either list.
MANUAL_AGENT_NAMES = {
    "product-sheet-writer": "Product Sheet Writer",
    "website-launch": "Site Launch",
}

# How often a done page that waits on the host runner reloads itself (the runner polls every 5 minutes).
REFRESH_SECONDS = 30
# How often the launching page (the setup runs after «Poner en marcha» answered) reloads itself.
LAUNCH_REFRESH_SECONDS = 8

# Every customer-facing sentence, by language. The Spanish ones are the page's original text.
_T = {
    "es": {
        "steps_label": "Pasos",
        "step_questionnaire": "Tu web",
        "hello_launch": "Hola, {name}. En {count} pasos tu web y tus agentes quedan en marcha.",
        "hello_launch_alone": "Hola, {name}. En {count} pasos tu web queda en marcha.",
        "alone_text": "Con esto montamos tu web. Tarda unos minutos.",
        "finish_alone": "Poner en marcha mi web",
        # A Site Launch whose only other services are set up by the page itself (chat, receptionist).
        "hello_launch_with": "Hola, {name}. En {count} pasos quedan en marcha tu web y {extras}.",
        "alone_text_with": "Con esto montamos tu web y preparamos {extras}. Tarda unos minutos.",
        "finish_with": "Ponerlo todo en marcha",
        "extra_voice": "tu recepcionista telefónica", "extra_chat": "tu Chat Assistant", "extras_and": " y ",
        "openrouter_voice": ("<p>Tu recepcionista telefónica también habla con OpenRouter, en la misma cuenta: cada "
                             "llamada se paga por minuto de conversación. Te recomendamos poner un límite de gasto a "
                             "la clave al autorizarla.</p>"),
        "count_3": "tres", "count_4": "cuatro",
        "step_password": "Contraseña",
        "password_title": "Crea la contraseña de tu panel",
        "password_intro": ("Primero, la contraseña con la que entrarás en el panel de tu web. Elígela tú y "
                           "guárdala: no te la enviaremos por correo. Al menos 10 caracteres. Para ayudarte, nuestro equipo "
                           "puede abrir tu panel sin ver tu contraseña, y cada entrada queda registrada."),
        "password_label": "Contraseña", "password2_label": "Repite la contraseña",
        "password_next": "Guardar y seguir",
        "launch_chosen": "Entra con la contraseña que elegiste al empezar.",
        "questionnaire_title": "Cuéntanos sobre tu empresa",
        "questionnaire_intro": ("<p>Con estos datos montamos tu web: inicio, quiénes somos, servicios, contacto y blog. "
                                "Los datos de tu empresa salen tal cual los escribas; los textos de las páginas los "
                                "escribe tu agente a partir de ellos.</p>"),
        "legal_title": "Datos legales de tu empresa",
        "legal_hint": ("Salen en el aviso legal de tu web, que la ley exige: quién es el titular, su NIF o CIF "
                       "y su domicilio. El correo legal y el teléfono son opcionales."),
        "optional_summary": "Más datos para tu web (opcional)",
        "optional_hint": "Todo lo que rellenes aquí aparece en tu web tal cual. Lo puedes cambiar más tarde en tu panel.",
        "choose": "Elige…",
        "questionnaire_saved": "Tus datos están guardados.",
        "launch_title": "¡Tu web está lista!",
        "launch_working": "Tu web ya está en marcha en <strong>{url}</strong>.",
        "launch_panel": "Entra en tu panel para verla y cambiar lo que quieras:",
        "launch_panel_label": "Panel", "launch_password_label": "Contraseña",
        "launch_emailed": "Guarda esta contraseña: también te la hemos enviado a {to}.",
        "launch_keep": "Guarda esta contraseña en un lugar seguro.",
        "launch_pages": "En unos minutos tu agente escribe los textos de las páginas a partir de tus respuestas.",
        "launch_guide": 'Todo lo que puedes hacer en tu panel, paso a paso: <a href="{link}" rel="noreferrer">'
                        "descarga la guía de uso (PDF)</a>. También te la enviamos por correo.",
        "launch_domain": "¿Quieres tu web en tu propio dominio (tuempresa.es)? <a href=\"{link}\" rel=\"noreferrer\">Conéctalo aquí</a>: te decimos qué registros crear y el resto se configura solo.",
        "launching_title": "Estamos poniéndolo todo en marcha",
        "launching_text": ("Tarda unos minutos. Esta página se actualiza sola y pasa a la siguiente en cuanto esté "
                           "listo. Si la cierras no pasa nada: vuelve a abrir el enlace de tu correo."),
        "pending_title": "Tu pedido está pagado",
        "refund_title": "Te devolvemos el pago",
        "refund_text": ("No hemos conseguido poner en marcha tu pedido en 48 horas, así que te devolvemos el pago. "
                        "Te llega en los próximos días por el mismo medio con el que pagaste; no tienes que hacer nada."),
        "chat_only_text": "Tu Chat Assistant ya está en marcha para {url}.",
        "voice_only_text": "Tu recepcionista telefónica se está preparando para {url}.",
        "pending_text": ("No tienes que hacer nada más. La puesta en marcha no ha terminado al primer intento y se "
                         "vuelve a intentar sola cada media hora. Esta página se actualiza sola y te avisamos por correo "
                         "en cuanto esté lista. Si en 48 horas no lo está, te devolvemos el pago."),
        "step_site": "Tu web", "step_authorize": "Autorizar", "step_openrouter": "OpenRouter",
        "step_choices": "Ajustes",
        "authorize_title": "Autoriza a tus agentes",
        "authorize_body": (
            '<div class="card"><p>Tu web <strong>{url}</strong> es un WordPress.</p>'
            "<p>Pulsa el botón: se abrirá tu propio WordPress y te pedirá aprobar el acceso de BigLobster. "
            "Así tus agentes pueden publicar sin que nos des tu contraseña, y puedes retirar el acceso cuando "
            "quieras desde tu perfil de WordPress.</p>"
            "<p class=\"muted\">Entra con un usuario que pueda publicar entradas (Autor, Editor o Administrador).</p>"
            '<a class="button" href="{link}" rel="noreferrer">Autorizar en mi WordPress</a>'),
        "change_site": "No es esta web, cambiarla",
        "panel_title": "Autoriza a BigLobster en tu panel",
        "panel_body": (
            '<div class="card"><p>Tu web <strong>{url}</strong> es una web BigLobster.</p>'
            "<p>Escribe la contraseña con la que entras en su panel. La comprobamos ahora mismo con tu web y "
            "solo la usan tus agentes para publicar. Si algún día la cambias, escríbenos para actualizarla.</p>"),
        "panel_label": "Contraseña de tu panel",
        "panel_button": "Autorizar",
        "bl_connected": "Tu web está conectada.",
        "existing_title": "Ya tienes agentes en esta web",
        "existing_text": "Tus agentes ya trabajan en {url}.",
        "mode_inherited": "Publican igual que los agentes que ya tienes en esta web.",
        "other_platform": ("Tu web es {platform}. De momento solo conectamos webs WordPress y BigLobster. Si la tuya "
                           "no es ninguna de las dos, responde al correo de tu pedido y te devolvemos el pago."),
        "hello": "Hola, {name}. En {count} pasos tus agentes quedan trabajando en tu web.",
        "count_4": "cuatro",
        "site_question": "¿Cuál es la dirección de tu web?",
        "site_placeholder": "tutienda.es",
        "continue": "Continuar",
        "enter_hint": "o pulsa <b>Intro ↵</b>",
        "type_here": "Escribe aquí tu respuesta…",
        "q_start": "Empezar", "q_ok": "Aceptar", "q_back": "← Atrás", "q_of": "Pregunta {i} de {n}",
        "q_optional_of": "Último paso de {n}, opcional", "q_time": "Son {n} preguntas cortas: unos 3 minutos.",
        "site_title": "Conecta tu web",
        "wp_connected": "Tu WordPress está conectado.",
        "openrouter_how": (
            "<p><strong>Cómo se hace, en 3 minutos:</strong></p><ol>"
            "<li>Pulsa «Conectar OpenRouter». Se abre OpenRouter: entra con Google o con tu correo (si no tienes "
            "cuenta, se crea en ese momento).</li>"
            "<li>Pon un <strong>límite de gasto</strong> a la clave si te lo ofrece (mira la tabla) y pulsa "
            "<strong>Authorize</strong>. Volverás aquí solo.</li>"
            "<li>Añade saldo: en <a href=\"https://openrouter.ai/settings/credits\" target=\"_blank\" rel=\"noopener noreferrer\">OpenRouter → Credits</a>, pulsa <strong>Add credits</strong> y paga con tarjeta. Con 10 € tienes "
            "para empezar de sobra. Sin saldo tus agentes no pueden escribir y esta página te lo dirá.</li></ol>"),
        "cost_title": "¿Cuánto vas a gastar?",
        "cost_intro": ("Depende de cuánto publiquen tus agentes. Son estimaciones con los precios de hoy de los "
                       "modelos que usamos; lo real lo ves siempre en OpenRouter, en Activity."),
        "cost_models": ("Los agentes escriben con DeepSeek V4.1 Flash, un modelo rápido y barato; el que revisa "
                        "traducciones, con Kimi K3.1 Pro; la recepcionista, con Gemini Live. Si llegas al límite, "
                        "se paran hasta que lo subas: nunca te cobran más de lo que pongas."),
        "openrouter_body": (
            "<p>Tus agentes escriben con inteligencia artificial a través de <strong>OpenRouter</strong>, en tu propia "
            "cuenta: pagas solo lo que usan (unos céntimos por artículo) y puedes poner un límite de gasto o retirar "
            "el acceso en cualquier momento.</p><p>Pulsa el botón, entra o crea tu cuenta en OpenRouter y acepta.</p>"),
        "openrouter_button": "Conectar OpenRouter",
        "openrouter_title": "Conecta OpenRouter",
        "openrouter_connected": "OpenRouter está conectado.",
        "run_one": "vez", "run_many": "veces", "per_week": "por semana",
        "daily_hint": " (a diario)", "recommended": " (recomendado)",
        "live_option": "<span><strong>Publicar directamente.</strong> Cada artículo sale en tu blog en cuanto está listo.</span>",
        "draft_option": "<span><strong>Dejarlos como borrador.</strong> Los revisas y publicas tú desde WordPress (Entradas).</span>",
        "draft_option_bl": "<span><strong>Dejarlos como borrador.</strong> Los revisas y publicas tú desde tu panel (Blog).</span>",
        "draft_only": "El usuario que has conectado no puede publicar, así que quedarán como borrador.",
        "mode_legend": "¿Cómo se publican los artículos?",
        "topics_label": "¿Qué vendes y por qué quieres que te encuentren?",
        "topics_hint": ("De 3 a 5 cosas, una por línea. Por ejemplo: «reparación de bicicletas», «bicicletas "
                        "eléctricas». Tus agentes solo escribirán artículos sobre estos temas."),
        "runs_label": "¿Cuántos artículos por semana quieres en tu web?",
        "runs_total": "Es el total de tu web, entre todos los agentes que escriben.",
        "runs_adding": "Se suman a los que ya escriben los agentes que tienes.",
        "soft_start": "Durante los dos primeros meses serán como máximo 2 por semana, para que Google conozca tu web poco a poco.",
        "runs_hint": ("<strong>Recomendado: 1 o 2 artículos por semana.</strong> Para la mayoría de negocios "
                      "funciona mejor que publicar a diario: da tiempo a que cada artículo se lea y se posicione."),
        "finish_button": "Poner en marcha mis agentes",
        "choices_title": "Último paso",
        "often_daily": "cada día", "often_weekly": "una vez por semana", "often_n": "{n} veces por semana",
        "pace": "<p>Escribirán un artículo {often}.</p>",
        "then_daily": "uno cada día", "then_weekly": "uno por semana", "then_n": "{n} por semana",
        "first_article": (
            "<p><strong>Tu primer artículo empieza a escribirse en 5 minutos</strong> y suele estar listo en "
            "un cuarto de hora. A partir de ahí, escribirán {then}.</p>"
            '<p class="muted">Los agentes solo escriben sobre lo que tu web cuenta de tu negocio: sus páginas, '
            "productos y artículos. Si tu web todavía no tiene contenido propio, esperarán a que lo tenga.</p>"),
        "mode_draft": "Los artículos quedarán como borrador en WordPress para que los revises. Te avisamos por correo de cada uno.",
        "mode_draft_bl": "Los artículos quedarán como borrador en tu panel para que los revises. Te avisamos por correo de cada uno.",
        "mode_live": "Los artículos se publicarán directamente en tu blog.",
        "working_on": "Tus agentes ya están trabajando en <strong>{url}</strong>.",
        "revoke": ("Puedes retirar el acceso cuando quieras: en WordPress, Usuarios → Perfil → Contraseñas de "
                   "aplicación; en OpenRouter, <a href=\"https://openrouter.ai/settings/keys\" target=\"_blank\" rel=\"noopener noreferrer\">Settings → Keys</a>. Si lo haces, escríbenos para dar de baja el servicio."),
        "revoke_bl": ("Puedes retirar el acceso cuando quieras: en OpenRouter, "
                      "<a href=\"https://openrouter.ai/settings/keys\" target=\"_blank\" rel=\"noopener noreferrer\">Settings → Keys</a>. Si cambias la "
                      "contraseña de tu panel, tus agentes dejarán de poder publicar: escríbenos y la actualizamos."),
        "refund_one": "{names} no se puede poner en marcha en tu web, así que te devolvemos su parte del pago; no tienes que hacer nada.",
        "refund_many": "{names} no se pueden poner en marcha en tu web, así que te devolvemos su parte del pago; no tienes que hacer nada.",
        "dropped_one": "{names} ya estaba en tu web o no puede funcionar junto a lo que ya tienes, así que no lo añadimos y te devolvemos su parte del pago.",
        "dropped_many": "{names} ya estaban en tu web o no pueden funcionar junto a lo que ya tienes, así que no los añadimos y te devolvemos su parte del pago.",
        "and": "y",
        "done_title": "¡Listo!",
        "unsupported_title": "Te devolvemos el pago",
        "unsupported_text": (
            "Lo que incluye tu pedido ({agents}) todavía no se puede poner en marcha en tu web, así que te devolvemos "
            "el pago. Te llega en los próximos días por el mismo medio con el que pagaste; no tienes que hacer nada."),
        "expired_title": "Este enlace ya no sirve",
        "expired_text": "Abre de nuevo el enlace del correo de tu pedido. Si ha caducado, responde a ese correo y te mandamos otro.",
        "expired_renew": "Este enlace ha caducado. Te mandamos uno nuevo a la dirección de correo de tu pedido.",
        "renew_button": "Enviarme un enlace nuevo",
        "renewed_title": "Te hemos enviado un enlace nuevo",
        "renewed_text": "Mira tu correo, también la carpeta de spam. El enlace nuevo sirve 14 días.",
        "form_title": "No hemos podido enviar el formulario",
        "form_text": "Recarga la página e inténtalo de nuevo.",
    },
    "en": {
        "steps_label": "Steps",
        "step_questionnaire": "Your site",
        "hello_launch": "Hi, {name}. In {count} steps your website and your agents will be up and running.",
        "hello_launch_alone": "Hi, {name}. In {count} steps your website will be up and running.",
        "alone_text": "That's all we need to build your website. It takes a few minutes.",
        "finish_alone": "Start my website",
        "hello_launch_with": "Hi, {name}. In {count} steps your website and {extras} will be up and running.",
        "alone_text_with": "That's all we need to build your website and prepare {extras}. It takes a few minutes.",
        "finish_with": "Start it all",
        "extra_voice": "your phone receptionist", "extra_chat": "your Chat Assistant", "extras_and": " and ",
        "openrouter_voice": ("<p>Your phone receptionist talks through OpenRouter too, on the same account: each "
                             "call is paid per minute of conversation. We recommend setting a spending limit on "
                             "the key when you authorize it.</p>"),
        "count_3": "three", "count_4": "four",
        "step_password": "Password",
        "password_title": "Create your panel password",
        "password_intro": ("First, the password you'll sign in to your website's panel with. Choose it and keep "
                           "it: we won't e-mail it to you. At least 10 characters. To help you, our team can open your panel "
                           "without seeing your password, and every time is recorded."),
        "password_label": "Password", "password2_label": "Repeat the password",
        "password_next": "Save and continue",
        "launch_chosen": "Sign in with the password you chose at the start.",
        "questionnaire_title": "Tell us about your company",
        "questionnaire_intro": ("<p>We build your website from these details: home, about us, services, contact and "
                                "blog. Your company's details appear exactly as you type them; your agent writes "
                                "the text of the pages from them.</p>"),
        "legal_title": "Your company's legal details",
        "legal_hint": ("They appear in your site's legal notice, which Spanish law requires: who owns the site, "
                       "its tax ID and its registered address. The legal e-mail and the phone are optional."),
        "optional_summary": "More details for your site (optional)",
        "optional_hint": "Everything you fill in here appears on your site as typed. You can change it later in your panel.",
        "choose": "Choose…",
        "questionnaire_saved": "Your details are saved.",
        "launch_title": "Your website is ready!",
        "launch_working": "Your website is now live at <strong>{url}</strong>.",
        "launch_panel": "Sign in to your panel to see it and change anything you like:",
        "launch_panel_label": "Panel", "launch_password_label": "Password",
        "launch_emailed": "Keep this password: we've also sent it to {to}.",
        "launch_keep": "Keep this password somewhere safe.",
        "launch_pages": "In a few minutes your agent writes the text of the pages from your answers.",
        "launch_guide": 'Everything you can do in your panel, step by step: <a href="{link}" rel="noreferrer">'
                        "download the user guide (PDF)</a>. We also e-mail it to you.",
        "launch_domain": "Want your website on your own domain (yourcompany.com)? <a href=\"{link}\" rel=\"noreferrer\">Connect it here</a>: we tell you which records to create and the rest sets itself up.",
        "launching_title": "We're getting everything up and running",
        "launching_text": ("It takes a few minutes. This page updates by itself and moves on as soon as it's ready. "
                           "If you close it, nothing is lost: open the link in your e-mail again."),
        "pending_title": "Your order is paid",
        "refund_title": "We are refunding your order",
        "refund_text": ("We couldn't get your order running within 48 hours, so we are refunding it. The money reaches "
                        "you in the next few days through the payment method you used; there's nothing you need to do."),
        "chat_only_text": "Your Chat Assistant is being set up for {url}.",
        "voice_only_text": "Your phone receptionist is being set up for {url}.",
        "pending_text": ("There's nothing else you need to do. The setup didn't finish on the first try and retries "
                         "by itself every half hour. This page updates by itself and we e-mail you as soon as it's "
                         "ready. If it isn't within 48 hours, we refund your payment."),
        "step_site": "Your site", "step_authorize": "Authorize", "step_openrouter": "OpenRouter",
        "step_choices": "Settings",
        "authorize_title": "Authorize your agents",
        "authorize_body": (
            '<div class="card"><p>Your site <strong>{url}</strong> runs on WordPress.</p>'
            "<p>Press the button: your own WordPress will open and ask you to approve BigLobster's access. "
            "That way your agents can publish without you giving us your password, and you can withdraw the "
            "access whenever you like from your WordPress profile.</p>"
            "<p class=\"muted\">Sign in with a user who can publish posts (Author, Editor or Administrator).</p>"
            '<a class="button" href="{link}" rel="noreferrer">Authorize in my WordPress</a>'),
        "change_site": "Not this site? Change it",
        "panel_title": "Authorize BigLobster in your panel",
        "panel_body": (
            '<div class="card"><p>Your site <strong>{url}</strong> is a BigLobster site.</p>'
            "<p>Type the password you use to sign in to its panel. We check it with your site right now and "
            "only your agents use it, to publish. If you ever change it, write to us so we can update it.</p>"),
        "panel_label": "Your panel password",
        "panel_button": "Authorize",
        "bl_connected": "Your site is connected.",
        "existing_title": "You already have agents on this site",
        "existing_text": "Your agents are already working on {url}.",
        "mode_inherited": "They publish the same way as the agents you already have on this site.",
        "other_platform": ("Your site runs on {platform}. For now we only connect WordPress and BigLobster sites. If "
                           "yours is neither, reply to your order e-mail and we'll refund your payment."),
        "hello": "Hi, {name}. In {count} steps your agents will be working on your site.",
        "count_4": "four",
        "site_question": "What is your website's address?",
        "site_placeholder": "yourshop.com",
        "continue": "Continue",
        "enter_hint": "or press <b>Enter ↵</b>",
        "type_here": "Type your answer here…",
        "q_start": "Start", "q_ok": "OK", "q_back": "← Back", "q_of": "Question {i} of {n}",
        "q_optional_of": "Last of {n}, optional", "q_time": "{n} short questions: about 3 minutes.",
        "site_title": "Connect your site",
        "wp_connected": "Your WordPress is connected.",
        "openrouter_how": (
            "<p><strong>How it's done, in 3 minutes:</strong></p><ol>"
            "<li>Press «Connect OpenRouter». OpenRouter opens: sign in with Google or your e-mail (if you have no "
            "account, it's created there and then).</li>"
            "<li>Set a <strong>spending limit</strong> on the key if it offers one (see the table) and press "
            "<strong>Authorize</strong>. You come back here by yourself.</li>"
            "<li>Add credit: in <a href=\"https://openrouter.ai/settings/credits\" target=\"_blank\" rel=\"noopener noreferrer\">OpenRouter → Credits</a>, press <strong>Add credits</strong> and pay by card. 10 € is plenty to "
            "start. Without credit your agents can't write, and this page will tell you.</li></ol>"),
        "cost_title": "How much will you spend?",
        "cost_intro": ("It depends on how much your agents publish. These are estimates at today's prices of the "
                       "models we use; you always see the real figure in OpenRouter, under Activity."),
        "cost_models": ("The agents write with DeepSeek V4.1 Flash, a fast and cheap model; the translation "
                        "reviewer with Kimi K3.1 Pro; the receptionist with Gemini Live. If you reach the limit "
                        "they stop until you raise it: you're never charged more than you set."),
        "openrouter_body": (
            "<p>Your agents write with artificial intelligence through <strong>OpenRouter</strong>, on your own "
            "account: you only pay for what they use (a few cents per article) and you can set a spending limit or "
            "withdraw the access at any time.</p><p>Press the button, sign in or create your OpenRouter account and accept.</p>"),
        "openrouter_button": "Connect OpenRouter",
        "openrouter_title": "Connect OpenRouter",
        "openrouter_connected": "OpenRouter is connected.",
        "run_one": "time", "run_many": "times", "per_week": "a week",
        "daily_hint": " (daily)", "recommended": " (recommended)",
        "live_option": "<span><strong>Publish directly.</strong> Each article goes live on your blog as soon as it's ready.</span>",
        "draft_option": "<span><strong>Leave them as drafts.</strong> You review and publish them yourself in WordPress (Posts).</span>",
        "draft_option_bl": "<span><strong>Leave them as drafts.</strong> You review and publish them yourself in your panel (Blog).</span>",
        "draft_only": "The user you connected can't publish, so they will stay as drafts.",
        "mode_legend": "How are the articles published?",
        "topics_label": "What do you sell and want to be found for?",
        "topics_hint": ("3 to 5 things, one per line. For example: “bicycle repair”, “electric bikes”. "
                        "Your agents will only write articles about these topics."),
        "runs_label": "How many articles a week do you want on your site?",
        "runs_total": "This is the total for your site, across all the agents that write.",
        "runs_adding": "They are added to what the agents you already have write.",
        "soft_start": "During the first two months it will be 2 a week at most, so Google gets to know your site gradually.",
        "runs_hint": ("<strong>Recommended: 1 or 2 articles a week.</strong> For most businesses it works better "
                      "than publishing daily: each article has time to be read and to rank."),
        "finish_button": "Start my agents",
        "choices_title": "Last step",
        "often_daily": "every day", "often_weekly": "once a week", "often_n": "{n} times a week",
        "pace": "<p>They will write an article {often}.</p>",
        "then_daily": "one every day", "then_weekly": "one a week", "then_n": "{n} a week",
        "first_article": (
            "<p><strong>Your first article starts being written in 5 minutes</strong> and is usually ready in "
            "a quarter of an hour. From then on, they will write {then}.</p>"
            '<p class="muted">The agents only write about what your site says about your business: its pages, '
            "products and articles. If your site has no content of its own yet, they will wait until it does.</p>"),
        "mode_draft": "The articles will stay as drafts in WordPress for you to review. We e-mail you about each one.",
        "mode_draft_bl": "The articles will stay as drafts in your panel for you to review. We e-mail you about each one.",
        "mode_live": "The articles will be published directly on your blog.",
        "working_on": "Your agents are now working on <strong>{url}</strong>.",
        "revoke": ("You can withdraw the access whenever you like: in WordPress, Users → Profile → Application "
                   "Passwords; in OpenRouter, <a href=\"https://openrouter.ai/settings/keys\" target=\"_blank\" rel=\"noopener noreferrer\">Settings → Keys</a>. If you do, write to us to cancel the service."),
        "revoke_bl": ("You can withdraw the access whenever you like: in OpenRouter, "
                      "<a href=\"https://openrouter.ai/settings/keys\" target=\"_blank\" rel=\"noopener noreferrer\">Settings → Keys</a>. If you change "
                      "your panel password, your agents can no longer publish: write to us and we'll update it."),
        "refund_one": "{names} can't run on your site, so we refund its part of the payment; there's nothing you need to do.",
        "refund_many": "{names} can't run on your site, so we refund their part of the payment; there's nothing you need to do.",
        "dropped_one": "{names} was already on your site or can't work alongside what you have, so we didn't add it and we refund its part of the payment.",
        "dropped_many": "{names} were already on your site or can't work alongside what you have, so we didn't add them and we refund their part of the payment.",
        "and": "and",
        "done_title": "All set!",
        "unsupported_title": "We are refunding your order",
        "unsupported_text": (
            "What your order includes ({agents}) can't run on your site yet, so we are refunding it. The money reaches "
            "you in the next few days through the payment method you used; there's nothing you need to do."),
        "expired_title": "This link no longer works",
        "expired_text": "Open the link in your order e-mail again. If it has expired, reply to that e-mail and we'll send you a new one.",
        "expired_renew": "This link has expired. We'll send a new one to your order's e-mail address.",
        "renew_button": "Send me a new link",
        "renewed_title": "We've sent you a new link",
        "renewed_text": "Check your e-mail, spam folder included. The new link works for 14 days.",
        "form_title": "We couldn't send the form",
        "form_text": "Reload the page and try again.",
    },
}


# The Site Launch questionnaire (``site_launch.REQUIRED_FIELDS`` / ``OPTIONAL_FIELDS``): each
# field's label, in both languages. A test holds the keys to the schema.
FIELD_LABELS = {
    "es": {
        "company_name": "Nombre de tu empresa", "sector": "Sector",
        "notify_email": "Correo donde recibir los avisos de tu web",
        "logo_url": "Dirección de tu logo (PNG, JPG o WebP)", "whatsapp_number": "WhatsApp",
        "biz_type": "Tipo de negocio", "biz_phone": "Teléfono", "biz_street": "Calle y número",
        "biz_city": "Ciudad", "biz_postal_code": "Código postal", "biz_region": "Provincia",
        "biz_country": "País", "biz_hours": "Horario", "biz_price_range": "Rango de precios (por ejemplo, €€)",
        "biz_facebook": "Facebook (dirección de tu página)", "biz_instagram": "Instagram (dirección de tu perfil)",
        "legal_name": "Razón social", "legal_id": "NIF o CIF", "legal_address": "Domicilio fiscal",
        "legal_email": "Correo para asuntos legales", "old_site_url": "Tu web actual, si tienes una: de ella sacamos los textos",
        "default_language": "Idioma principal de tu web", "site_languages": "¿Y en qué otros idiomas, además?",
        "site_style": "Apariencia de tu web",
    },
    "en": {
        "company_name": "Your company's name", "sector": "Sector",
        "notify_email": "E-mail for your site's notifications",
        "logo_url": "Address of your logo (PNG, JPG or WebP)", "whatsapp_number": "WhatsApp",
        "biz_type": "Type of business", "biz_phone": "Phone", "biz_street": "Street and number",
        "biz_city": "City", "biz_postal_code": "Postcode", "biz_region": "Region",
        "biz_country": "Country", "biz_hours": "Opening hours", "biz_price_range": "Price range (for example, €€)",
        "biz_facebook": "Facebook (your page's address)", "biz_instagram": "Instagram (your profile's address)",
        "legal_name": "Registered company name", "legal_id": "Tax ID", "legal_address": "Registered address",
        "legal_email": "E-mail for legal matters", "old_site_url": "Your current website, if you have one: we write the new text from it",
        "default_language": "Your website's main language", "site_languages": "Which other languages, too?",
        "site_style": "Your website's look",
    },
}
# The questionnaire's screens ask in words, one question each (``site_launch.SCREENS``): the
# question, then a line on what it is for ("" for none).
QUESTIONS = {
    "es": {
        "company_name": ("¿Cómo se llama tu empresa?", "Tal cual quieres que salga en tu web."),
        "sector": ("¿A qué se dedica?", "Elige el sector que más se parezca: con él escribimos los textos de tus páginas."),
        "default_language": ("¿En qué idioma quieres tu web?",
                             "Tus páginas se escriben en el idioma principal y tu web las traduce sola a los demás. "
                             "El panel de gestión está siempre en español."),
        "site_style": ("¿Qué aspecto quieres para tu web?",
                       "Así se ve cada estilo con una web de ejemplo. Lo puedes cambiar cuando quieras en tu panel."),
        "notify_email": ("¿A qué correo te escribimos?",
                         "Ahí te llegan los avisos de tu web y los informes de tus agentes."),
        "legal_name": ("¿Cuál es la razón social?",
                       "El nombre legal del titular. Sale en el aviso legal de tu web, que la ley exige."),
        "legal_id": ("¿Y su NIF o CIF?", "También para el aviso legal."),
        "legal_address": ("¿Cuál es el domicilio fiscal?", "Calle, número, código postal y ciudad."),
        "legal_email": ("¿Un correo para asuntos legales?", "Opcional: sale en el aviso legal. Puedes dejarlo vacío."),
        "biz_phone": ("¿Un teléfono de contacto?", "Opcional: sale en tu web. Puedes dejarlo vacío."),
    },
    "en": {
        "company_name": ("What's your company called?", "Exactly as you want it on your website."),
        "sector": ("What does it do?", "Pick the closest sector: we write your pages' text from it."),
        "default_language": ("Which language do you want your website in?",
                             "Your pages are written in the main language and your website translates them into "
                             "the others by itself. The management panel is always in Spanish."),
        "site_style": ("What should your website look like?",
                       "This is each style on a sample website. You can change it any time in your panel."),
        "notify_email": ("Which e-mail should we write to?",
                         "Your site's notifications and your agents' reports go there."),
        "legal_name": ("What's the registered company name?",
                       "The holder's legal name. It goes in your site's legal notice, which the law requires."),
        "legal_id": ("And its tax ID?", "Also for the legal notice."),
        "legal_address": ("What's the registered address?", "Street, number, postcode and city."),
        "legal_email": ("An e-mail for legal matters?", "Optional: it goes in the legal notice. You can leave it empty."),
        "biz_phone": ("A contact phone number?", "Optional: it shows on your site. You can leave it empty."),
    },
}
# The site's looks (bl-site-package's LAYOUTS and its /setup wizard's words): name, one line.
STYLE_NAMES = {
    "es": {"calida": ("Cálida", "Cercana: formas redondeadas, fondo crema e imagen orgánica."),
           "clasico": ("Clásico", "Sobria y directa: fondo blanco, tipografía clásica, sin adornos."),
           "editorial": ("Editorial", "Como una revista: cabecera centrada, grandes titulares y secciones numeradas."),
           "studio": ("Studio", "Atrevida y gráfica: bloques de color, mayúsculas y sombras marcadas."),
           "despacho": ("Despacho", "Profesional y de confianza: barra de contacto, ficha en portada y pie oscuro.")},
    "en": {"calida": ("Cálida", "Friendly: rounded shapes, a cream background and organic imagery."),
           "clasico": ("Clásico", "Plain and direct: white background, classic type, no frills."),
           "editorial": ("Editorial", "Like a magazine: centred header, big headlines and numbered sections."),
           "studio": ("Studio", "Bold and graphic: colour blocks, capitals and strong shadows."),
           "despacho": ("Despacho", "Professional and trustworthy: contact bar, contact card on the home page, dark footer.")},
}

# Each language by its own name, as a speaker of it would look for it.
LANGUAGE_NAMES = {"es": "Español", "de": "Deutsch", "en": "English", "fr": "Français"}

# How the two enums read; the values sent are the schema's own (``SECTORS``, ``BIZ_TYPES``).
SECTOR_NAMES_EN = {"Alimentación": "Food", "Belleza y estética": "Beauty", "Comercio": "Retail",
                   "Construcción": "Construction", "Distribución": "Distribution",
                   "Educación y formación": "Education and training", "Fabricación": "Manufacturing",
                   "Hostelería y restauración": "Hospitality and food service", "Inmobiliaria": "Real estate",
                   "Instalaciones": "Installations", "Logística": "Logistics", "Salud y bienestar": "Health and wellness",
                   "Servicios profesionales": "Professional services", "Turismo y ocio": "Tourism and leisure",
                   "Otro": "Other"}
BIZ_TYPE_NAMES = {
    "es": {"LocalBusiness": "Negocio local", "Store": "Tienda", "Restaurant": "Restaurante",
           "ProfessionalService": "Servicios profesionales", "HomeAndConstructionBusiness": "Hogar y construcción",
           "AutomotiveBusiness": "Automoción", "FoodEstablishment": "Alimentación y hostelería"},
    "en": {"LocalBusiness": "Local business", "Store": "Shop", "Restaurant": "Restaurant",
           "ProfessionalService": "Professional services", "HomeAndConstructionBusiness": "Home and construction",
           "AutomotiveBusiness": "Automotive", "FoodEstablishment": "Food and hospitality"},
}
_FIELD_TYPES = {"notify_email": "email", "legal_email": "email", "biz_phone": "tel", "whatsapp_number": "tel",
                "logo_url": "url", "old_site_url": "url", "biz_facebook": "url", "biz_instagram": "url"}
# What a good answer looks like, in the empty field (bl_site_answers fixes the rest).
_EXAMPLES = {"whatsapp_number": "+34 600 00 00 00", "biz_phone": "+34 971 00 00 00", "old_site_url": "tuempresa.es",
             "biz_hours": "L-V 9:00-14:00 y 16:30-20:00", "biz_instagram": "@tuempresa"}


def _input_type(key: str) -> str:
    """A web address is a text field: ``type="url"`` makes the browser refuse «www.shop.es» before
    we can add its https://."""
    kind = _FIELD_TYPES.get(key, "text")
    return 'type="text" inputmode="url" autocapitalize="none"' if kind == "url" else f'type="{kind}"'


def text(lang: str, key: str) -> str:
    """One fixed sentence in ``lang`` (Spanish for anything else)."""
    return _T.get(lang, _T["es"])[key]


_STYLE = """
:root{--accent:#c2410c;--accent-dark:#9a3412;--tint:#fdf0e7;--ink:#1d1b19;--muted:#6b645c;--line:#e4dcd1;--ground:#f6f3ee;--ok:#2f7d43}
*{box-sizing:border-box}
@view-transition{navigation:auto}
html{-webkit-text-size-adjust:100%}
body{margin:0;font:18px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--ground);color:var(--ink);-webkit-font-smoothing:antialiased}
.progress{position:fixed;inset:0 0 auto;height:4px;background:rgba(194,65,12,.12);z-index:2}
.progress span{display:block;height:100%;background:var(--accent);border-radius:0 4px 4px 0;transition:width .6s cubic-bezier(.2,.7,.2,1)}
.brand{position:absolute;top:1rem;left:1.25rem;margin:0;font-weight:800;letter-spacing:-.01em;font-size:.95rem;color:var(--ink)}
.brand i{font-style:normal;color:var(--accent)}
main{min-height:100vh;min-height:100svh;max-width:38rem;margin:0 auto;padding:4.5rem 1.25rem 4rem;display:flex;flex-direction:column;justify-content:center}
main>*{animation:rise .55s cubic-bezier(.2,.7,.2,1) both}
main>:nth-child(2){animation-delay:.05s}main>:nth-child(3){animation-delay:.1s}main>:nth-child(4){animation-delay:.15s}
main>:nth-child(5){animation-delay:.2s}main>:nth-child(n+6){animation-delay:.25s}
@keyframes rise{from{opacity:0;transform:translateY(18px)}to{opacity:1;transform:none}}
::view-transition-old(root){animation:.25s ease both leave}
::view-transition-new(root){animation:.35s cubic-bezier(.2,.7,.2,1) both enter}
@keyframes leave{to{opacity:0;transform:translateY(-24px)}}
@keyframes enter{from{opacity:0;transform:translateY(24px)}}
h1{font-size:clamp(1.7rem,1.2rem + 2.2vw,2.35rem);line-height:1.15;letter-spacing:-.02em;margin:0 0 .9rem}
h2{font-size:1.15rem;letter-spacing:-.01em;margin:0 0 .4rem}
h3{font-size:1.05rem;margin:1.25rem 0 .4rem}
main>p{font-size:1.1rem;color:#3d3833}
a{color:var(--accent)}
.steps{display:flex;flex-wrap:wrap;gap:.35rem 1.1rem;margin:0 0 1.5rem;padding:0;list-style:none;counter-reset:step;font-size:.85rem;color:var(--muted)}
.steps li{counter-increment:step;display:flex;align-items:center;gap:.4rem}
.steps li::before{content:counter(step);display:inline-grid;place-items:center;width:1.45rem;height:1.45rem;border-radius:50%;border:1.5px solid var(--line);font-size:.75rem;font-weight:700}
.steps li.now{color:var(--ink);font-weight:700}
.steps li.now::before{border-color:var(--accent);background:var(--accent);color:#fff}
.steps li.done::before{content:"✓";border-color:var(--accent);color:var(--accent)}
.kicker{margin:0 0 .5rem;font-size:.9rem;font-weight:700;color:var(--accent);letter-spacing:.02em}
.kicker a{font-weight:600;color:var(--muted)}
.card{background:#fff;border-radius:20px;padding:1.75rem;box-shadow:0 1px 2px rgba(29,27,25,.05),0 8px 30px -12px rgba(29,27,25,.12)}
.card>:first-child{margin-top:0}.card>:last-child{margin-bottom:0}
.card+.card{margin-top:1.25rem}
label{display:block;font-weight:650;font-size:1.05rem;margin:1.4rem 0 .35rem}
input[type=text],input[type=url],input[type=email],input[type=tel],input[type=password],select,textarea{width:100%;padding:.55rem .1rem;font:inherit;font-size:1.2rem;color:var(--ink);background:transparent;border:0;border-bottom:2px solid var(--line);border-radius:0;transition:border-color .2s,background-color .2s}
input::placeholder,textarea::placeholder{color:#b3aa9f}
input:focus,select:focus,textarea:focus{outline:0;border-bottom-color:var(--accent)}
select{appearance:none;-webkit-appearance:none;padding-right:2rem;cursor:pointer;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='14' height='9' viewBox='0 0 14 9'%3E%3Cpath d='M1 1l6 6 6-6' fill='none' stroke='%23c2410c' stroke-width='2'/%3E%3C/svg%3E") no-repeat right .3rem center}
form{counter-reset:choice}
.q{counter-increment:q;transition:opacity .25s}
.qform{counter-reset:q}
.qform .q>label{display:flex;gap:.6rem}
.qform .q>label::before{content:counter(q) " →";flex:none;padding-top:.15rem;color:var(--accent);font-size:.85rem;font-weight:700}
.qform:has(.q :focus) .q:not(:focus-within){opacity:.45}
.choice{counter-increment:choice;display:flex;gap:.8rem;align-items:flex-start;margin:.6rem 0;padding:.85rem 1rem;font-size:1rem;font-weight:500;border:1.5px solid var(--line);border-radius:12px;background:#fff;cursor:pointer;transition:border-color .2s,background-color .2s,transform .15s}
.choice:hover{border-color:#d8b9a3}
.choice:active{transform:scale(.99)}
.choice:has(:checked){border-color:var(--accent);background:var(--tint)}
.choice:has(:focus-visible){outline:3px solid rgba(194,65,12,.35);outline-offset:2px}
.choice:has(:disabled){opacity:.5;cursor:not-allowed}
.choice input{appearance:none;-webkit-appearance:none;flex:none;margin:.1rem 0 0;width:1.6rem;height:1.6rem;border:1.5px solid #cdbfb1;border-radius:6px;display:grid;place-items:center;font:inherit;font-size:.8rem;font-weight:800;color:var(--muted);background:#fff}
.choice input[type=radio]::before{content:counter(choice,upper-alpha)}
.choice input:checked{background:var(--accent);border-color:var(--accent);color:#fff}
.choice input[type=checkbox]:checked::before{content:"✓"}
.button{display:inline-flex;align-items:center;gap:.5rem;margin-top:1.5rem;padding:.85rem 1.5rem;border:0;border-radius:999px;background:var(--accent);color:#fff;font:inherit;font-weight:700;text-decoration:none;cursor:pointer;box-shadow:0 6px 18px -8px rgba(194,65,12,.7);transition:background-color .2s,transform .15s,box-shadow .2s}
.button:hover{background:var(--accent-dark);transform:translateY(-1px)}
.button:active{transform:translateY(1px);box-shadow:none}
.button:focus-visible,.link:focus-visible,a:focus-visible{outline:3px solid rgba(194,65,12,.4);outline-offset:3px}
.button.next::after{content:"→";transition:transform .2s}
.button.next:hover::after{transform:translateX(3px)}
.enter{display:none;margin-left:.9rem;font-size:.85rem;color:var(--muted)}
.enter b{font-weight:700;color:var(--ink)}
@media (hover:hover) and (pointer:fine){.enter{display:inline}}
.back{position:absolute;top:.9rem;right:1.25rem;margin:0}
.back a{color:var(--muted);text-decoration:none;font-weight:600;font-size:.95rem}
.back a:hover{color:var(--accent)}
.link{background:none;border:0;padding:0;color:var(--accent);font:inherit;font-size:.95rem;text-decoration:underline;cursor:pointer}
.notice{background:#fff4e5;border-left:4px solid var(--accent);padding:.85rem 1.1rem;border-radius:10px;margin:0 0 1.25rem;font-size:1rem}
main>.notice[role=alert]{animation:rise .5s both,nudge .45s .5s}
@keyframes nudge{20%,60%{transform:translateX(-5px)}40%,80%{transform:translateX(5px)}}
.ok{background:#ecf7ee;border-left-color:var(--ok)}
.check{width:3.5rem;height:3.5rem;margin:0 0 1rem;color:var(--ok)}
.check circle{stroke-dasharray:160;stroke-dashoffset:160;animation:draw .7s .1s ease-out forwards}
.check path{stroke-dasharray:40;stroke-dashoffset:40;animation:draw .4s .65s ease-out forwards}
@keyframes draw{to{stroke-dashoffset:0}}
.secret{display:inline-block;margin-top:.25rem;padding:.35rem .7rem;border-radius:8px;background:var(--ground);border:1px dashed #cdbfb1;font-size:1.1em;user-select:all;word-break:break-all}
.services{list-style:none;margin:1rem 0 0;padding:0}
.services li+li{margin-top:.5rem}
.services a{display:flex;align-items:center;gap:.75rem;padding:.85rem 1rem;border:1.5px solid var(--line);border-radius:12px;color:var(--ink);text-decoration:none;font-weight:650;transition:border-color .2s,background-color .2s}
.services a:hover{border-color:var(--accent);background:var(--tint)}
.services a::after{content:"→";margin-left:.25rem;color:var(--accent)}
.services .name{flex:1}
.pill{flex:none;font-size:.78rem;font-weight:700;padding:.2rem .6rem;border-radius:999px;background:#ecf7ee;color:var(--ok)}
.pill.todo{background:#fff1e3;color:var(--accent-dark)}
.pill.info{background:var(--ground);color:var(--muted)}
table.cost{width:100%;border-collapse:collapse;font-size:.9rem}
.cost th,.cost td{text-align:left;padding:.5rem;border-bottom:1px solid #eee5da;vertical-align:top}
.cost th{font-size:.8rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
details{margin-top:1.5rem;border-top:1px solid var(--line);padding-top:1rem}
summary{cursor:pointer;font-weight:650}
code,pre{font-size:.9em}
pre{white-space:pre-wrap;word-break:break-all;background:var(--ground);padding:.75rem;border-radius:10px}
small,.muted{color:var(--muted)}
.muted{font-size:.95rem}
.styles{border:0;padding:0;margin:0 0 .5rem;display:grid;gap:.9rem;grid-template-columns:repeat(auto-fill,minmax(15rem,1fr))}
main:has(.styles){max-width:56rem}
.choice.style{flex-direction:column;gap:.6rem;margin:0;padding:.6rem;font-size:.95rem}
.choice.style img{display:block;width:100%;height:auto;border-radius:8px;border:1px solid var(--line);aspect-ratio:64/43;background:var(--ground)}
.choice.style span{display:flex;gap:.6rem;align-items:flex-start;flex-wrap:wrap}
.choice.style span strong{margin-right:.15rem}
.langs{border:0;padding:0;margin:0 0 1rem}
.langs legend{font-weight:650;font-size:1.05rem;margin:1.25rem 0 .25rem;padding:0}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.hint{margin:-.25rem 0 1.25rem;font-size:1.05rem;color:var(--muted)}
.one>input:not([type=hidden]),.one>select{font-size:clamp(1.3rem,1rem + 1.4vw,1.75rem);padding:.6rem .1rem;border-bottom-color:#d6c8b8}
.one .actions{display:flex;flex-wrap:wrap;align-items:center;gap:.25rem 1.25rem;margin-top:.25rem}
.one .actions .button{margin-top:1.25rem}
.one .back-step{order:-1;margin-top:1.25rem;color:var(--muted);text-decoration:none;font-weight:600}
.one .back-step:hover{color:var(--accent)}
.one .enter{margin:1.25rem 0 0 -.5rem}
@media (max-width:480px){body{font-size:17px}.card{padding:1.35rem;border-radius:16px}main{justify-content:flex-start;padding-top:3.75rem}.back{top:.85rem}}
@media (prefers-reduced-motion:reduce){*,::before,::after,::view-transition-group(*),::view-transition-old(*),::view-transition-new(*){animation:none!important;transition:none!important}}
"""


def _bl_site(session: dict) -> bool:
    """Whether the customer's site is a bl-site-package site (its panel password, not WordPress):
    one they have, or the free website (``site_launch``)."""
    if session.get("site_launch"):
        return True
    return ((session.get("site") or {}).get("platform") or (session.get("done") or {}).get("platform")) == "bl-site"


def _step_ids(session: dict) -> tuple[str, ...]:
    first = ("password", "questionnaire") if session.get("site_launch") else ("site", "authorize")
    key = () if _adding(session) else ("openrouter",)  # a site's profile already has its OpenRouter key
    return (*first, *key, "choices")


def _extras(session: dict, t: dict) -> str:
    """The services beside the website that this page sets up itself, as words («tu recepcionista
    telefónica»); "" when there are none."""
    names = [t[key] for flag, key in (("chat", "extra_chat"), ("voice", "extra_voice")) if session.get(flag)]
    return t["extras_and"].join(names)


def site_alone(session: dict) -> bool:
    """A Site Launch sold on its own: the free website and no agent beside ``site-setup``.

    Its last step has nothing to choose (no article is written), and no page talks of agents.
    """
    agents = (session.get("order") or {}).get("agents") or []
    return bool(session.get("site_launch")) and not [a for a in agents if a != "site-setup"]


def _adding(session: dict) -> bool:
    """Whether this order adds agents to the profile its site already has (``add_to``)."""
    return bool((session.get("site") or {}).get("add_to"))


def _step_no(session: dict, step: str) -> int:
    """The position of ``step`` in this order's bar; ``done`` is one past the last."""
    ids = _step_ids(session)
    return ids.index(step) if step in ids else len(ids)


def _steps(session: dict, current: int, sub: float = 0.0) -> str:
    lang = _lang(session)
    items = "".join(
        f'<li class="{"done" if i < current else "now" if i == current else ""}">{escape(text(lang, "step_" + step))}</li>'
        for i, step in enumerate(_step_ids(session)))
    total = len(_step_ids(session))
    width = round(100 * min(current + sub, total) / total) if total else 100
    return (f'<div class="progress" aria-hidden="true"><span style="width:{width}%"></span></div>'
            f'<ol class="steps" aria-label="{text(lang, "steps_label")}">{items}</ol>')


# The «back» link of a page the customer enters and leaves (a service's screen, the domain and
# rules pages opened from the done page), by language.
BACK_LABEL = {"es": "← Volver", "en": "← Back"}


def back_link(href: Optional[str], lang: str) -> str:
    """The «← Volver» link to ``href`` (a path of this page, fixed by code), or "" without one."""
    if not href:
        return ""
    return f'<p class="back"><a href="{escape(href)}">{BACK_LABEL["en" if lang == "en" else "es"]}</a></p>'


def _page(title: str, body: str, step: Optional[int] = None, notice: Optional[str] = None,
          session: Optional[dict] = None, lang: Optional[str] = None, back: Optional[str] = None,
          check: bool = False, kicker: str = "", sub: float = 0.0) -> str:
    """One page of the flow. ``check`` draws the animated tick above the title (a finished setup);
    ``kicker`` is a line of HTML shown just above it (a service's «2 de 4»); ``sub`` moves the top
    bar part of the way through the current step (the questionnaire's screens)."""
    lang = lang or _lang(session or {})
    messages = _MESSAGES.get(lang, MESSAGES)
    notice_html = f'<p class="notice" role="alert">{escape(messages.get(notice, notice))}</p>' if notice else ""
    # Something on the done page is waiting on the host runner (voice_page.waiting): reload by itself.
    if (session or {}).get("step") == "launching":
        refresh = f'<meta http-equiv="refresh" content="{LAUNCH_REFRESH_SECONDS}">'
    elif ((session or {}).get("done") or {}).get("refresh"):
        refresh = f'<meta http-equiv="refresh" content="{REFRESH_SECONDS}">'
    else:
        refresh = ""
    return (
        f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8">{refresh}'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex,nofollow">'
        f"<title>{escape(title)} · BigLobster</title><style>{_STYLE}</style></head><body>"
        '<p class="brand" aria-hidden="true">Big<i>Lobster</i></p><main>'
        f"{back_link(back, lang)}{_steps(session or {}, step, sub) if step is not None else ''}"
        f"{_CHECK if check else ''}{kicker}<h1>{escape(title)}</h1>{notice_html}{body}"
        "</main></body></html>"
    )


# The finished-setup tick: inline SVG, so the CSP (no img from anywhere but here) needs nothing.
_CHECK = ('<svg class="check" viewBox="0 0 56 56" aria-hidden="true"><circle cx="28" cy="28" r="25" fill="none" '
          'stroke="currentColor" stroke-width="3"/><path d="M17 29l7.5 7.5L39.5 21" fill="none" stroke="currentColor" '
          'stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/></svg>')


def _submit(label: str, t: dict, enter: bool = False) -> str:
    """The form's main button, with an arrow; ``enter`` adds «o pulsa Intro ↵» (one-field forms, on a
    computer only: CSS hides it on touch screens)."""
    hint = f'<span class="enter">{t["enter_hint"]}</span>' if enter else ""
    return f'<button class="button next" type="submit">{label}</button>{hint}'


def _csrf(session: dict) -> str:
    return f'<input type="hidden" name="csrf" value="{escape(session["csrf"])}">'


def error(title: str, body_text: str, lang: str = "es") -> str:
    return _page(title, f'<div class="card"><p>{escape(body_text)}</p></div>', lang=lang)


def fixed_error(kind: str, lang: str = "es") -> str:
    """One of the fixed error pages (``expired``, ``form``) in ``lang``."""
    return error(text(lang, f"{kind}_title"), text(lang, f"{kind}_text"), lang)


def expired_renewable(token: str, lang: str = "es") -> str:
    """The expired page for a link we signed: one button e-mails a new one (``routes.renew_link``)."""
    form = (f'<form method="post" action="/conectar/nuevo-enlace"><input type="hidden" name="o" value="{escape(token)}">'
            f'<p><button type="submit">{escape(text(lang, "renew_button"))}</button></p></form>')
    return _page(text(lang, "expired_title"),
                 f'<div class="card"><p>{escape(text(lang, "expired_renew"))}</p>{form}</div>', lang=lang)


def _site_step(session: dict, notice: Optional[str]) -> str:
    lang = _lang(session)
    t = _T[lang]
    order = session["order"]
    site = session.get("site") or {}
    if site.get("authorize"):
        body = (
            t["authorize_body"].format(url=escape(site["url"]), link=escape(site["authorize_link"]))
            + f'<form method="post" action="/conectar">{_csrf(session)}<input type="hidden" name="action" value="restart">'
            f'<p><button class="link" type="submit">{t["change_site"]}</button></p></form></div>'
        )
        return _page(t["authorize_title"], body, step=_step_no(session, "authorize"), notice=notice, session=session)
    if site.get("panel"):
        return _panel_step(session, notice)
    unsupported = None if site.get("platform") in CONNECTABLE else PLATFORM_NAMES.get(site.get("platform") or "")
    extra = ""
    if unsupported:
        extra = f'<p class="notice">{t["other_platform"].format(platform=escape(unsupported))}</p>'
    count = t["count_4"]
    body = (
        f"<p>{t['hello'].format(name=escape(order['client_name']), count=count)}</p>"
        f'{extra}<div class="card"><form method="post" action="/conectar">{_csrf(session)}'
        '<input type="hidden" name="action" value="site">'
        f'<label for="url">{t["site_question"]}</label>'
        f'<input id="url" name="url" type="text" inputmode="url" autocomplete="url" required '
        f'placeholder="{t["site_placeholder"]}" value="{escape(site.get("typed", ""))}">'
        f'{_submit(t["continue"], t, enter=True)}</form></div>'
    )
    return _page(t["site_title"], body, step=_step_no(session, "site"), notice=notice, session=session)


def _panel_step(session: dict, notice: Optional[str]) -> str:
    """bl-site-package: the panel password, checked against the site before anything is made."""
    t = _T[_lang(session)]
    site = session["site"]
    body = (
        t["panel_body"].format(url=escape(site["url"]))
        + f'<form method="post" action="/conectar">{_csrf(session)}<input type="hidden" name="action" value="panel">'
        f'<label for="panel">{t["panel_label"]}</label>'
        '<input id="panel" name="panel_password" type="password" autocomplete="current-password" required>'
        f'{_submit(t["panel_button"], t, enter=True)}</form>'
        f'<form method="post" action="/conectar">{_csrf(session)}<input type="hidden" name="action" value="restart">'
        f'<p><button class="link" type="submit">{t["change_site"]}</button></p></form></div>'
    )
    return _page(t["panel_title"], body, step=_step_no(session, "authorize"), notice=notice, session=session)


def _connected_key(session: dict) -> str:
    if session.get("site_launch"):
        return "questionnaire_saved"
    return "bl_connected" if _bl_site(session) else "wp_connected"


def _field(t_fields: dict, key: str, value: str, required: bool = False, options: str = "",
           placeholder: str = "") -> str:
    """One question of the questionnaire: its label (numbered by CSS) and its field, in a ``.q`` block
    that stays bright while it has the focus and dims while another has it."""
    label = f'<label for="q_{key}">{escape(t_fields[key])}</label>'
    if options:
        return f'<div class="q">{label}<select id="q_{key}" name="{key}"{" required" if required else ""}>{options}</select></div>'
    placeholder = _EXAMPLES.get(key, placeholder)
    hint = f' placeholder="{escape(placeholder)}"' if placeholder else ""
    return (f'<div class="q">{label}<input id="q_{key}" name="{key}" {_input_type(key)} maxlength="300"'
            f'{" required" if required else ""} value="{escape(value)}"{hint}></div>')


def _options(names: dict[str, str], chosen: str, placeholder: str) -> str:
    first = f'<option value="">{escape(placeholder)}</option>'
    return first + "".join(
        f'<option value="{escape(value)}"{" selected" if value == chosen else ""}>{escape(name)}</option>'
        for value, name in names.items())


def _questionnaire_step(session: dict, notice: Optional[str]) -> str:
    """The free website's questionnaire, one question per screen (``site_launch.SCREENS``):
    a welcome, each required field alone, then the optional ones together. ``notify_email`` is
    prefilled from the order. Each screen posts ``q_step``; «Atrás» keeps what was typed."""
    from hermes_cli.bl_connect.site_launch import REQUIRED_FIELDS, SCREENS  # health: allow PLC0415 -- site_launch imports flow and the webhook; pages stays importable alone
    from scripts.bl_site_setup import BIZ_TYPES, SECTORS  # health: allow PLC0415 -- the schema module, only for this step

    lang = _lang(session)
    t, fields = _T[lang], FIELD_LABELS[lang]
    order = session["order"]
    answers = session.get("questionnaire") or {}
    if "notify_email" not in answers and isinstance(order.get("email"), str):
        answers = {**answers, "notify_email": order["email"].strip()}
    raw = session.get("q_screen")
    screen = min(max(raw, 0), len(SCREENS) - 1) if isinstance(raw, int) else 0
    total = len(SCREENS) - 1  # the welcome is not a question
    step = _step_no(session, "questionnaire")
    sub = screen / len(SCREENS)

    def form(inner: str, button: str, back: bool = True, enter: bool = False) -> str:
        back_button = (f'<button class="link back-step" type="submit" name="dir" value="back" formnovalidate>'
                       f'{t["q_back"]}</button>' if back else "")
        return (f'<form class="one" method="post" action="/conectar">{_csrf(session)}'
                f'<input type="hidden" name="action" value="q_step"><input type="hidden" name="screen" value="{screen}">'
                f'{inner}<div class="actions">{_submit(button, t, enter=enter)}{back_button}</div></form>')

    if screen == 0:
        hello = "" if session.get("launch_password") else f"<p>{_hello(session, t)}</p>"  # else said on the password step
        body = (f"{hello}{t['questionnaire_intro']}"
                f'<p class="muted">{escape(t["q_time"].format(n=total))}</p>'
                + form("", t["q_start"], back=False))
        return _page(t["questionnaire_title"], body, step=step, notice=notice, session=session)
    keys = SCREENS[screen]
    if screen == len(SCREENS) - 1:  # the optional ones, together
        biz_types = {b: BIZ_TYPE_NAMES[lang].get(b, b) for b in BIZ_TYPES}
        inner = "".join(
            _field(fields, key, answers.get(key, ""), placeholder=t["type_here"],
                   options=_options(biz_types, answers.get(key, ""), t["choose"]) if key == "biz_type" else "")
            for key in keys)
        kicker = f'<p class="kicker">{escape(t["q_optional_of"].format(n=total))}</p>'
        body = (f'<p class="hint">{escape(t["optional_hint"])}</p>'
                + form(f'<div class="qform">{inner}</div>', t["continue"]))
        return _page(t["optional_summary"], body, step=step, notice=notice, session=session, kicker=kicker, sub=sub)
    key = keys[0]
    question, hint = QUESTIONS[lang][key]
    kicker = f'<p class="kicker">{escape(t["q_of"].format(i=screen, n=total))}</p>'
    if key == "site_style":
        body = ((f'<p class="hint">{escape(hint)}</p>' if hint else "")
                + form(_styles_field(answers, lang, fields), t["q_ok"]))
        return _page(question, body, step=step, notice=notice, session=session, kicker=kicker, sub=sub)
    if key == "default_language":
        body = ((f'<p class="hint">{escape(hint)}</p>' if hint else "")
                + form(_languages_field(answers, lang, fields), t["q_ok"]))
        return _page(question, body, step=step, notice=notice, session=session, kicker=kicker, sub=sub)
    attrs = (f'id="q_{key}" name="{key}" aria-label="{escape(question)}" autofocus'
             f'{" required" if key in REQUIRED_FIELDS else ""}')
    if key == "sector":
        sectors = {s: (SECTOR_NAMES_EN.get(s, s) if lang == "en" else s) for s in SECTORS}
        field = f'<select {attrs}>{_options(sectors, answers.get(key, ""), t["choose"])}</select>'
    else:
        field = (f'<input {attrs} {_input_type(key)} maxlength="300" '
                 f'placeholder="{escape(_EXAMPLES.get(key, t["type_here"]))}" value="{escape(answers.get(key, ""))}">')
    body = (f'<p class="hint">{escape(hint)}</p>' if hint else "") + form(field, t["q_ok"], enter=key != "sector")
    return _page(question, body, step=step, notice=notice, session=session, kicker=kicker, sub=sub)


def _hello(session: dict, t: dict) -> str:
    """«Hola, X. En cuatro pasos…»: the greeting on the first page of a Site Launch."""
    count = t.get(f"count_{len(_step_ids(session))}", str(len(_step_ids(session))))
    return _hello_launch(session, t).format(name=escape(session["order"]["client_name"]), count=count,
                                            extras=_extras(session, t))


def _password_step(session: dict, notice: Optional[str]) -> str:
    """A Site Launch's first step: the customer chooses the panel password (``routes._action_password``)."""
    t = _T[_lang(session)]
    field = ('<div class="q"><label for="q_{name}">{label}</label><input id="q_{name}" name="{name}" type="password" '
             'autocomplete="new-password" minlength="10" maxlength="200" required></div>')
    body = (f'<p>{_hello(session, t)}</p><p>{escape(t["password_intro"])}</p>'
            f'<form class="one" method="post" action="/conectar">{_csrf(session)}'
            '<input type="hidden" name="action" value="password">'
            + field.format(name="password", label=escape(t["password_label"]))
            + field.format(name="password2", label=escape(t["password2_label"]))
            + f'<div class="actions">{_submit(t["password_next"], t)}</div></form>')
    return _page(t["password_title"], body, step=_step_no(session, "password"), notice=notice, session=session)


def _styles_field(answers: dict, lang: str, fields: dict) -> str:
    """The look screen: one card per style, each with its preview (``routes.style_preview``)."""
    from hermes_cli.bl_connect.site_launch import SITE_STYLES  # health: allow PLC0415 -- as in _questionnaire_step

    chosen = answers.get("site_style") if answers.get("site_style") in SITE_STYLES else SITE_STYLES[0]
    cards = "".join(
        f'<label class="choice style"><img src="/conectar/estilo/{code}.webp" width="640" height="430" alt="" '
        f'loading="lazy"><span><input type="radio" name="site_style" value="{code}"{" checked" if code == chosen else ""}>'
        f'<strong>{escape(STYLE_NAMES[lang][code][0])}</strong> {escape(STYLE_NAMES[lang][code][1])}</span></label>'
        for code in SITE_STYLES)
    return (f'<fieldset class="styles"><legend class="sr">{escape(fields["site_style"])}</legend>{cards}</fieldset>')


def _languages_field(answers: dict, lang: str, fields: dict) -> str:
    """The language screen: the main language (one card each) and the others (checkboxes).
    The page's own language is the main one until the customer picks another."""
    from hermes_cli.bl_connect.site_launch import LANGUAGES  # health: allow PLC0415 -- as in _questionnaire_step

    default = answers.get("default_language") if answers.get("default_language") in LANGUAGES else lang
    others = set((answers.get("site_languages") or "").split(","))
    main = "".join(
        f'<label class="choice"><input type="radio" name="default_language" value="{code}"'
        f'{" checked" if code == default else ""}>{escape(LANGUAGE_NAMES[code])}</label>' for code in LANGUAGES)
    extra = "".join(
        f'<label class="choice"><input type="checkbox" name="lang_{code}" value="1"'
        f'{" checked" if code in others and code != default else ""}>{escape(LANGUAGE_NAMES[code])}</label>'
        for code in LANGUAGES)
    return (f'<fieldset class="langs"><legend class="sr">{escape(fields["default_language"])}</legend>{main}</fieldset>'
            f'<fieldset class="langs"><legend>{escape(fields["site_languages"])}</legend>{extra}</fieldset>')


def _hello_launch(session: dict, t: dict) -> str:
    if not site_alone(session):
        return t["hello_launch"]
    return t["hello_launch_with"] if _extras(session, t) else t["hello_launch_alone"]


# The OpenRouter step's spending table, by language: header, usage rows, the receptionist's row.
_COST: dict[str, dict[str, tuple]] = {
    "es": {
        "cost_head": ("Uso", "Ejemplo", "Gasto al mes", "Límite recomendado"),
        "cost_rows": (
            ("Ligero", "1 artículo por semana y mantenimiento", "1–3 €", "5 €"),
            ("Normal", "2 artículos por semana, SEO, infografías y chat", "3–8 €", "10 €"),
            ("Intenso", "Un artículo al día y todos los agentes", "8–20 €", "25 €"),
        ),
        "cost_voice": ("Recepcionista telefónica", "Por cada 100 minutos de llamada", "2–3 €", "+5 €"),
    },
    "en": {
        "cost_head": ("Use", "Example", "A month", "Suggested limit"),
        "cost_rows": (
            ("Light", "1 article a week and maintenance", "1–3 €", "5 €"),
            ("Normal", "2 articles a week, SEO, infographics and chat", "3–8 €", "10 €"),
            ("Heavy", "An article a day and every agent", "8–20 €", "25 €"),
        ),
        "cost_voice": ("Phone receptionist", "Per 100 minutes of calls", "2–3 €", "+5 €"),
    },
}


def _cost_table(lang: str, voice: bool) -> str:
    """The OpenRouter step's spending table: a few usage levels, the receptionist's minutes when ordered."""
    t, cost = _T[lang], _COST[lang]
    rows = [*cost["cost_rows"], *((cost["cost_voice"],) if voice else ())]
    head = "".join(f"<th>{escape(h)}</th>" for h in cost["cost_head"])
    body = "".join("<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return (f'<h2 style="margin-top:1.25rem">{escape(t["cost_title"])}</h2><p class="muted">{escape(t["cost_intro"])}</p>'
            f'<div style="overflow-x:auto"><table class="cost"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'
            f'<p class="muted">{escape(t["cost_models"])}</p>')


def _openrouter_step(session: dict, notice: Optional[str]) -> str:
    lang = _lang(session)
    t = _T[lang]
    voice_cost = t["openrouter_voice"] if session.get("voice") else ""
    intro, _, _press = t["openrouter_body"].rpartition("<p>")  # the steps below replace «Pulsa el botón…»
    body = (
        f'<p class="notice ok">{t[_connected_key(session)]}</p><div class="card">{intro}{voice_cost}{t["openrouter_how"]}'
        f'<a class="button next" href="{escape(session["openrouter_link"])}" rel="noreferrer">{t["openrouter_button"]}</a>'
        f'{_cost_table(lang, bool(session.get("voice")))}</div>'
    )
    return _page(t["openrouter_title"], body, step=_step_no(session, "openrouter"), notice=notice, session=session)


# The paces the settings step marks «(recomendado)»: enough to keep a blog alive, few enough
# that each article gets read and indexed before the next.
RECOMMENDED_RUNS = (1, 2)


def writers(order: dict) -> int:
    """How many of the order's agents write new articles: the site's weekly total covers them all."""
    return sum(agent in guides.WRITES_POSTS for agent in order.get("agents") or [])


def _run_options(t: dict, runs: int, least: int = 1) -> str:
    return "".join(
        f'<option value="{n}"{" selected" if n == runs else ""}>{n} {t["run_one"] if n == 1 else t["run_many"]} {t["per_week"]}'
        f'{t["daily_hint"] if n == 7 else ""}{t["recommended"] if n in RECOMMENDED_RUNS else ""}</option>'
        for n in range(least, 8))


def _choices_step(session: dict, notice: Optional[str]) -> str:
    t = _T[_lang(session)]
    if site_alone(session):  # no agent writes articles: nothing to choose, one button
        extras = _extras(session, t)
        alone_text = t["alone_text_with"].format(extras=extras) if extras else t["alone_text"]
        finish = t["finish_with"] if extras else t["finish_alone"]
        body = (
            f'<p class="notice ok">{t["openrouter_connected"]}</p><div class="card"><p>{alone_text}</p>'
            f'<form method="post" action="/conectar">{_csrf(session)}<input type="hidden" name="action" value="finish">'
            f'{_submit(finish, t)}</form></div>'
        )
        return _page(t["choices_title"], body, step=_step_no(session, "choices"), notice=notice, session=session)
    count = writers(session["order"])
    least = max(1, count)
    runs = max(least, int(session["order"].get("runs_per_week") or 2))
    topics_html = pace_html = ""
    if count:
        typed = escape(str(session.get("topics") or ""))
        topics_html = (f'<label for="topics">{t["topics_label"]}</label><textarea id="topics" name="topics" rows="5" '
                       f'maxlength="600" required>{typed}</textarea><p class="muted">{t["topics_hint"]}</p>')
        pace_html = (f'<p class="muted">{t["runs_adding" if _adding(session) else "runs_total"]} '
                     f'{t["soft_start"]}</p>')
    modes = session.get("publish_modes") or ["live", "draft"]
    live = "live" in modes
    mode_html = (
        f'<label class="choice"><input type="radio" name="publish_mode" value="live"{" checked" if live else ""}{"" if live else " disabled"}>'
        f'{t["live_option"]}</label>'
        f'<label class="choice"><input type="radio" name="publish_mode" value="draft"{"" if live else " checked"}>'
        f'{t["draft_option_bl" if _bl_site(session) else "draft_option"]}</label>'
    )
    if not live:
        mode_html += f'<p class="muted">{t["draft_only"]}</p>'
    if _adding(session):  # the profile's publish mode is its running agents' too
        mode_html = f'<p class="muted">{t["mode_inherited"]}</p>'
    connected = t[_connected_key(session)] if _adding(session) else t["openrouter_connected"]
    body = (
        f'<p class="notice ok">{connected}</p><div class="card">'
        f'<form method="post" action="/conectar">{_csrf(session)}<input type="hidden" name="action" value="finish">'
        f"<fieldset style=\"border:0;padding:0;margin:0\"><legend><strong>{t['mode_legend']}</strong></legend>{mode_html}</fieldset>"
        f'{topics_html}'
        f'<label for="runs">{t["runs_label"]}</label><select id="runs" name="runs_per_week">{_run_options(t, runs, least)}</select>'
        f'<p class="muted">{t["runs_hint"]}</p>{pace_html}'
        f'{_submit(t["finish_button"], t)}</form></div>'
    )
    return _page(t["choices_title"], body, step=_step_no(session, "choices"), notice=notice, session=session)


def _pace(runs: int, first_article: bool = False, lang: str = "es") -> str:
    """«Escribirán un artículo 2 veces por semana.», or nothing for an order from before.

    With ``first_article`` the first one is already queued (``provision(first_article_now=True)``):
    it starts five minutes after setup, and the cadence counts from today.
    """
    if not 1 <= runs <= 7:
        return ""
    t = _T[lang]
    soft = f'<p class="muted">{t["soft_start"]}</p>' if runs > SOFT_START_MAX else ""
    if not first_article:
        often = t["often_daily"] if runs == 7 else (t["often_weekly"] if runs == 1 else t["often_n"].format(n=runs))
        return t["pace"].format(often=often) + soft
    then = t["then_daily"] if runs == 7 else (t["then_weekly"] if runs == 1 else t["then_n"].format(n=runs))
    return t["first_article"].format(then=then) + soft


def readable(keys: list[str]) -> list[str]:
    """Display names for agent keys (``product-sheets`` → «Product Sheets»)."""
    names = []
    for key in keys:
        name = MANUAL_AGENT_NAMES.get(key) or " ".join(w.capitalize() for w in str(key).split("-") if w)
        if name and name not in names:
            names.append(name)
    return names


def manual_names(order: dict) -> list[str]:
    """The display names of the order's ``manual`` agents: this page does not set them up, so
    they are refunded (``routes._refund_manual``).

    Unknown keys are shown readable (``some-agent`` → «Some Agent»); anything that is not a
    short string is left out. Empty for a link without the field.
    """
    keys = order.get("manual") if isinstance(order, dict) else None
    if not isinstance(keys, list):
        return []
    names = []
    for key in keys[:10]:
        if key == "website-launch" and order.get("site_launch") is True:
            continue  # this page sets the website up itself: it is not one we activate by hand
        if isinstance(key, str) and 0 < len(key) <= 60:
            name = MANUAL_AGENT_NAMES.get(key) or " ".join(w.capitalize() for w in key.split("-") if w)
            if name and name not in names:
                names.append(name)
    return names


def _join(names: list[str], word: str) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} {word} {names[-1]}"


def _manual(session: dict) -> str:
    """What of the order is refunded instead of set up: the ``manual`` agents and those the site
    cannot run (``unavailable``), and those its profile could not take (``done["dropped"]``)."""
    t = _T[_lang(session)]
    notes = ""
    refunded = list(dict.fromkeys([*manual_names(session.get("order") or {}), *(session.get("unavailable") or [])]))
    dropped = readable(list((session.get("done") or {}).get("dropped") or {}))
    for names, one, many in ((refunded, "refund_one", "refund_many"), (dropped, "dropped_one", "dropped_many")):
        if names:
            sentence = t[one] if len(names) == 1 else t[many]
            notes += f'<p class="notice">{sentence.format(names=escape(_join(names, t["and"])))}</p>'
    return notes


def _launch_done(session: dict, notice: Optional[str]) -> str:
    """The free website is live: its panel and password, then the agents' pace."""
    lang = _lang(session)
    t = _T[lang]
    done = session.get("done") or {}
    pace = _pace(int(done.get("runs_per_week") or 0), False, lang)
    mode = t["mode_draft_bl"] if done.get("publish_mode") == "draft" else t["mode_live"]
    agents = "" if site_alone(session) else f"{pace}<p>{escape(mode)}</p>"
    panel_link = (f'{t["launch_panel_label"]}: <a href="{escape(done.get("panel_url", ""))}" rel="noreferrer">'
                  f'{escape(done.get("panel_url", ""))}</a>')
    if done.get("panel_password"):  # generated (a session from before the password step): shown and e-mailed
        kept = t["launch_emailed"].format(to=done["emailed_to"]) if done.get("emailed_to") else t["launch_keep"]
        panel = (f'<p>{panel_link}<br>{t["launch_password_label"]}: '
                 f'<code class="secret">{escape(done["panel_password"])}</code></p><p class="notice">{escape(kept)}</p>')
    else:  # the customer chose it: never shown again
        panel = f'<p>{panel_link}</p><p>{escape(t["launch_chosen"])}</p>'
    body = (
        f'<div class="card"><p>{t["launch_working"].format(url=escape(done.get("site_url", "")))}</p>'
        f'<p>{t["launch_panel"]}</p>{panel}<p>{t["launch_pages"]}</p>'
        f'<p>{t["launch_guide"].format(link=escape(guides.user_guide_url(lang)))}</p>'
        + (f'<p>{t["launch_domain"].format(link=escape(done["domain_link"]))}</p>' if done.get("domain_link") else "")
        + f"{agents}{done.get('chat_html', '')}{done.get('voice_html', '')}{_manual(session)}"
        f'<p class="muted">{t["revoke_bl"]}</p></div>{_guides_list(session)}{search_console.card(lang, session)}'
    )
    return _page(t["launch_title"], body, step=_step_no(session, "done"), notice=notice, session=session, check=True)


def _pending_step(session: dict, notice: Optional[str]) -> str:
    """A paid order that failed on the page: ``pending.py`` retries it, and this page follows."""
    lang = _lang(session)
    chat = (session.get("done") or {}).get("chat_html", "")
    voice = (session.get("done") or {}).get("voice_html", "")
    body = f'<div class="card"><p>{escape(text(lang, "pending_text"))}</p>{chat}{voice}{_manual(session)}</div>'
    return _page(text(lang, "pending_title"), body, notice=notice, session=session)


def _launching_step(session: dict, notice: Optional[str]) -> str:
    """«Poner en marcha» answered at once; the setup runs after the response (``routes._launch``)."""
    lang = _lang(session)
    body = f'<div class="card"><p>{escape(text(lang, "launching_text"))}</p></div>'
    return _page(text(lang, "launching_title"), body, step=_step_no(session, "choices"), notice=notice, session=session)


def _refund_step(session: dict, notice: Optional[str]) -> str:
    """Given up after 48 hours: the payment comes back (the CEO refunds it on the MoR)."""
    lang = _lang(session)
    return _page(text(lang, "refund_title"), f'<div class="card"><p>{escape(text(lang, "refund_text"))}</p></div>',
                 notice=notice, session=session)


def guide_keys(session: dict) -> list[str]:
    """The services of a done order that get their own screen (``guides.py``), in order."""
    done = session.get("done") or {}
    return guides.keys_for((session.get("order") or {}).get("agents") or [], bool(session.get("chat")),
                           bool(session.get("voice")), list(done.get("dropped") or []))


def _guides_list(session: dict) -> str:
    """The done page's list of services, each linked to its screen; "" without any."""
    keys = guide_keys(session)
    if not keys:
        return ""
    lang = _lang(session)
    done = session.get("done") or {}
    items = []
    for key in keys:
        if guides.needs_you(key, done):
            state, kind = guides.text(lang, "needs_you"), "pill todo"
        elif key == "geo-scout":
            state, kind = guides.text(lang, "ongoing"), "pill info"
        else:
            state, kind = guides.text(lang, "working"), "pill"
        items.append(f'<li><a href="/conectar?g={escape(key)}"><span class="name">{escape(guides.name(key, lang))}</span>'
                     f'<span class="{kind}">{escape(state)}</span></a></li>')
    first = guides.name(keys[0], lang)
    return (f'<div class="card"><h2>{escape(guides.text(lang, "list_title"))}</h2>'
            f'<p>{escape(guides.text(lang, "list_intro"))}</p><ul class="services">{"".join(items)}</ul>'
            f'<a class="button next" href="/conectar?g={escape(keys[0])}">'
            f'{escape(guides.text(lang, "start").format(name=first))}</a></div>')


def _guide_step(session: dict, notice: Optional[str]) -> str:
    """One service's screen: what it does, when and where it shows, its video, what to do."""
    lang = _lang(session)
    done = session.get("done") or {}
    keys = guide_keys(session)
    key = session["guide"]
    i = keys.index(key)
    p = guides.parts(key, lang, _bl_site(session))
    when = f"<p>{escape(p['when'] or '')}</p>"
    if key in guides.WRITES_POSTS:  # how often and how they are published, as chosen
        t = _T[lang]
        pace = _pace(int(done.get("runs_per_week") or 0), bool(done.get("first_article")), lang)
        mode = (t["mode_draft_bl" if _bl_site(session) else "mode_draft"] if done.get("publish_mode") == "draft"
                else t["mode_live"])
        when += f"{pace}<p>{escape(mode)}</p>"
    if key == "chat":
        todo = done.get("chat_html", "")
    elif key == "voice":
        todo = done.get("voice_html", "")
    else:
        todo = ""
    if not todo:
        todo = f"<p>{escape(p['todo'] or guides.text(lang, 'nothing'))}</p>"
    video = guides.video_for(key, lang)
    video_html = (f'<p><a class="button" href="{escape(video)}" target="_blank" rel="noopener noreferrer">'
                  f'{escape(guides.text(lang, "video"))}</a></p>' if video else "")
    if i + 1 < len(keys):
        nxt = (f'<a class="button next" href="/conectar?g={escape(keys[i + 1])}">'
               f'{escape(guides.text(lang, "next").format(name=guides.name(keys[i + 1], lang)))}</a>')
    else:
        nxt = f'<a class="button" href="/conectar">{escape(guides.text(lang, "back"))}</a>'
    kicker = (f'<p class="kicker">{escape(guides.text(lang, "of").format(i=i + 1, n=len(keys)))} · '
              f'<a href="/conectar">{escape(guides.text(lang, "all"))}</a></p>')
    body = (
        f'<div class="card"><h2>{escape(guides.text(lang, "what"))}</h2><p>{escape(p["what"] or "")}</p>'
        f'<h2>{escape(guides.text(lang, "when"))}</h2>{when}{video_html}</div>'
        f'<div class="card"><h2>{escape(guides.text(lang, "todo"))}</h2>{todo}</div>'
        f"<p>{nxt}</p>"
    )
    back = f"/conectar?g={keys[i - 1]}" if i > 0 else "/conectar"
    return _page(p["name"] or "", body, step=_step_no(session, "done"), notice=notice, session=session, back=back,
                 kicker=kicker)


def _done_step(session: dict, notice: Optional[str]) -> str:
    if (session.get("done") or {}).get("site_launch"):
        return _launch_done(session, notice)
    lang = _lang(session)
    t = _T[lang]
    done = session.get("done") or {}
    bl_site = _bl_site(session)
    if done.get("chat_only"):  # no agent was added: only the chat or the receptionist
        key = "voice_only_text" if done.get("voice_only") else "chat_only_text"
        body = (f'<div class="card"><p>{escape(t[key].format(url=done.get("site_url", "")))}</p>'
                f'{done.get("chat_html", "")}{done.get("voice_html", "")}'
                f'<p class="muted">{t["revoke_bl" if bl_site else "revoke"]}</p></div>{_guides_list(session)}')
        return _page(t["done_title"], body, step=_step_no(session, "done"), notice=notice, session=session, check=True)
    pace = _pace(int(done.get("runs_per_week") or 0), bool(done.get("first_article")), lang)
    mode = (t["mode_draft_bl" if bl_site else "mode_draft"] if done.get("publish_mode") == "draft" else t["mode_live"])
    body = (
        f'<div class="card"><p>{t["working_on"].format(url=escape(done.get("site_url", "")))}</p>'
        f"{pace}<p>{escape(mode)}</p>{done.get('chat_html', '')}{done.get('voice_html', '')}{_manual(session)}"
        f'<p class="muted">{t["revoke_bl" if bl_site else "revoke"]}</p></div>{_guides_list(session)}'
        f'{search_console.card(lang, session)}'
    )
    return _page(t["done_title"], body, step=_step_no(session, "done"), notice=notice, session=session, check=True)


def _existing_step(session: dict, notice: Optional[str]) -> str:
    """An order handed over before every add was automatic (an old ``existing_profile`` record)."""
    lang = _lang(session)
    url = (session.get("existing") or {}).get("site_url", "")
    body = f'<div class="card"><p>{escape(text(lang, "existing_text").format(url=url))}</p></div>'
    return _page(text(lang, "existing_title"), body, notice=notice, session=session)


def _unsupported_step(session: dict, notice: Optional[str]) -> str:
    """Nothing of the order can be set up here: refunded."""
    names = list(dict.fromkeys([*(session.get("unavailable") or []), *manual_names(session.get("order") or {})]))
    return unsupported_agents(names, _lang(session))


_STEP_PAGES = {"site": _site_step, "openrouter": _openrouter_step,
               "choices": _choices_step, "done": _done_step, "existing": _existing_step,
               "unsupported": _unsupported_step, "questionnaire": _questionnaire_step, "pending": _pending_step,
               "password": _password_step,
               "refund": _refund_step, "launching": _launching_step}


def unsupported_agents(agents: list[str], lang: str = "es") -> str:
    """Nothing the order includes can run on the customer's site: the payment comes back."""
    return error(text(lang, "unsupported_title"),
                 text(lang, "unsupported_text").format(agents=", ".join(agents)), lang)


def render(session: dict, notice: Optional[str] = None) -> str:
    """The page for where ``session`` is in the flow."""
    if session.get("step") == "done" and session.get("guide") in guide_keys(session):
        return _guide_step(session, notice)
    return _STEP_PAGES.get(session.get("step"), _site_step)(session, notice)
