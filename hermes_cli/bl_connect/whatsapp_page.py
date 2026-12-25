"""The WhatsApp block of each product's screen (fork-owned), messages with the Chat Assistant and calls
with the receptionist: what to know before, how to get the number ready at Meta, the form that
connects it, and what is left to do once it is. A pure function over ``whatsapp.facts``;
every value it shows is escaped here."""

from __future__ import annotations

from html import escape
from typing import Any, Optional


def waiting(info: Optional[dict]) -> bool:
    """Whether the page should reload itself; never while it shows the form, which a reload would wipe."""
    return bool(info) and info.get("status") == "connecting"


def page_html(info: Optional[dict], lang: str, csrf: str, guide: str) -> str:
    """One product's WhatsApp block. ``guide``: whose screen it is on, ``chat`` (messages) or ``voice``
    (calls). They are sold apart, so each explains only its own; a customer with both has one number,
    and connecting it on either screen connects it for both."""
    if not info or not info.get(guide):
        return ""
    t = _PAGE["en" if lang == "en" else "es"]
    status, number = info.get("status"), escape(str(info.get("number") or ""))
    if status == "connecting":
        return _wrap(t, guide, f'<p class="notice">{t["connecting"]}</p>')
    if status == "connected":
        body = _connected(info, t, number, guide)
        again = t["again_calls"] if guide == "voice" and info.get("calls") != "live" else t["again"]
        return _wrap(t, guide, f"{body}<details><summary>{again}</summary>{_form(t, csrf, guide)}</details>")
    failed = status == "failed"
    notice = f'<p class="notice">{t["errors"].get(info.get("error"), t["errors"]["failed"])}</p>' if failed else ""
    both = f'<p>{t["both_" + guide]}</p>' if info.get("chat") and info.get("voice") else ""
    messages = f'<li>{t["messages_by_hand"]}</li>' if guide == "voice" and not info.get("chat") else ""
    return _wrap(t, guide, (
        f'<p>{t["does_" + guide]}</p>{notice}<p><strong>{t["know"]}</strong></p><ul>{t["know_" + guide]}{messages}'
        f'{t["know_number"]}</ul>{both}<details{" open" if failed else ""}><summary>{t["how"]}</summary>'
        f'<ol>{t["steps"]}</ol>{_form(t, csrf, guide)}</details>'))


def _wrap(t: dict, guide: str, body: str) -> str:
    return f'<div class="whatsapp"><h3>{t["title_" + guide]}</h3>{body}</div>'


def _pre(text: object) -> str:
    return f'<pre style="white-space:pre-wrap;user-select:all;font-size:.85em">{escape(str(text or ""))}</pre>'


def _connected(info: dict, t: dict, number: str, guide: str) -> str:
    """What is left to do. The webhook is about messages, so it shows with the chat; on the
    receptionist's screen only when there is no chat."""
    parts = [f'<p class="notice">{t["connected"].format(number=number)}</p>']
    if guide == "voice":  # «skipped»: connected before the receptionist was bought
        parts.append(f'<p>{t["calls"].get(info.get("calls"), t["calls"]["skipped"]).format(number=number)}</p>')
        if info.get("chat"):
            return "".join([*parts, f'<p class="muted">{t["finish_in_chat"]}</p>'])
    test = t["test_chat" if guide == "chat" else "test_person"].format(number=number)
    app = str(info.get("app_id") or "")
    parts += [f'<p>{t["finish"]}</p><ol><li>{t["publish"].format(**_app_links(app))}</li>',
              f'<li>{t["webhook"].format(**_app_links(app))}{_pre(info.get("callback_url"))}{_pre(info.get("verify_token"))}',
              f'{t["webhook_then"]}</li><li>{test}</li></ol>']
    return "".join(parts)


def _app_links(app_id: str) -> dict[str, str]:
    """The exact screens of the customer's own Meta app; the list of their apps when its id is unknown."""
    base = f"https://developers.facebook.com/apps/{app_id}" if app_id else ""
    return {name: _link(f"{base}/{path}" if base else "https://developers.facebook.com/apps", label) for name, path, label in (
        ("basic", "settings/basic/", "App settings → Basic"), ("live", "go_live/", "Publish"),
        ("setup", "use_cases/customize/wa-configurations-v2/?use_case_enum=WHATSAPP_BUSINESS_MESSAGING",
         "Step 2 → Configure Webhooks"))}


def _link(url: str, label: str) -> str:
    return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{escape(label)}</a>'


def _form(t: dict, csrf: str, guide: str) -> str:
    fields = "".join(
        f'<label for="{guide}_{name}">{t[label]}</label><input id="{guide}_{name}" name="{name}" {attrs} required '
        'autocomplete="off">' for name, label, attrs in (
            ("phone_number_id", "phone_id", 'type="text" inputmode="numeric" maxlength="25"'),
            ("waba_id", "waba_id", 'type="text" inputmode="numeric" maxlength="25"'),
            ("whatsapp_token", "token", 'type="password" maxlength="600"')))
    return (
        '<form method="post" action="/conectar"><input type="hidden" name="action" value="whatsapp">'
        f'<input type="hidden" name="g" value="{escape(guide)}"><input type="hidden" name="csrf" value="{escape(csrf)}">'
        f'{fields}<p class="muted">{t["token_hint"]}</p><button class="button" type="submit">{t["save"]}</button></form>')


_CREATE_APP = "https://developers.facebook.com/apps/creation/"
# ``/latest/settings/system_users`` answers «content isn't available» without a business id; this one
# asks which business first (tried 2026-12-25).
_USERS = "https://business.facebook.com/settings/system-users"

_PAGE: dict[str, dict[str, Any]] = {
    "es": {
        "title_chat": "Mensajes de WhatsApp", "title_voice": "Llamadas de WhatsApp",
        "does_chat": "Tu asistente también puede contestar los mensajes de tu WhatsApp. Es opcional: conéctalo cuando quieras.",
        "does_voice": ("Tu recepcionista también puede contestar las llamadas que te hagan por WhatsApp. Es opcional: "
                       "conéctalo cuando quieras."),
        "know": "Antes de empezar", "how": "Cómo conectarlo, paso a paso",
        "know_chat": "<li>Funciona desde el primer día. Meta te cobra a ti los mensajes, según su tarifa.</li>",
        "know_voice": ("<li>Meta solo activa las llamadas cuando tu empresa está verificada en Meta Business (de unos "
                       "minutos a 14 días laborables) o cuando has escrito a 2.000 personas distintas en 30 días. Lo "
                       "normal es verificarla.</li><li>Las llamadas que recibes por WhatsApp son gratis en Meta.</li>"),
        "messages_by_hand": ("Los mensajes que te escriban a ese número los contestas tú, desde tu bandeja de Chatwoot. "
                             "Contestarlos tiene coste en Meta."),
        "know_number": ("<li>El número deja de funcionar en la app de WhatsApp del móvil: lo mejor es usar uno "
                        "nuevo.</li><li>La cuenta de Meta, el número y la factura son tuyos.</li>"),
        "both_chat": "El mismo número sirve para tu recepcionista: al conectarlo aquí, también le llegan las llamadas.",
        "both_voice": "El mismo número sirve para tu Chat Assistant: al conectarlo aquí, también contesta los mensajes.",
        "finish_in_chat": 'Para los mensajes queda terminar, en <a href="/conectar?g=chat">Chat Assistant</a>.',
        "steps": (f"<li>{_link(_CREATE_APP, 'Crea una app en Meta')} con la cuenta de Facebook de tu empresa, con el caso de "
                  "uso de WhatsApp, y añade tu número (Step 2, Production setup). Si usabas ese número en WhatsApp, borra antes "
                  "su cuenta en el móvil.</li>"
                  "<li>En esa misma pantalla, copia el <strong>Phone Number ID</strong> y el <strong>Messaging account ID"
                  "</strong> (antes se llamaba WhatsApp Business Account ID).</li>"
                  f"<li>En {_link(_USERS, 'usuarios del sistema')}, crea uno y asígnale con todos los permisos tres cosas: "
                  "tu app, tu número (en «WhatsApp accounts») y tu cuenta de mensajes (en «Messaging "
                  "accounts»). Después genera un token que no caduque nunca, con los permisos "
                  "<code>whatsapp_business_management</code> y <code>whatsapp_business_messaging</code>.</li>"
                  "<li>Pega aquí los tres datos.</li>"),
        "phone_id": "Phone Number ID", "waba_id": "Messaging account ID", "token": "Token permanente",
        "token_hint": "Pégalo solo aquí. No lo envíes nunca por correo ni por chat, tampoco a nosotros.",
        "save": "Conectar WhatsApp",
        "connecting": "Estamos conectando tu WhatsApp: suele tardar unos 5 minutos. Esta página se actualiza sola.",
        "connected": "Hemos conectado el {number}.",
        "finish": "Queda terminar en tu app de Meta:",
        "publish": ("Publica la app: en {basic}, pon la dirección de tu política de privacidad y guarda; después pulsa {live}. "
                    "Sin publicar, Meta no entrega los mensajes."),
        "webhook": ("En {setup}, pega la primera línea en «Callback URL» y la segunda en «Verify token», y pulsa «Verify and "
                    "save»."),
        "webhook_then": ("En la tabla «Webhook fields» de esa misma pantalla, comprueba que <strong>messages</strong> está "
                         "activado («Subscribed»)."),
        "test_chat": "Para probarlo, escribe al {number} desde otro móvil: tu asistente te contesta en unos segundos.",
        "test_person": "Para probarlo, escribe al {number} desde otro móvil: el mensaje aparece en tu bandeja de Chatwoot.",
        "calls": {
            "live": ("Las llamadas de WhatsApp al {number} van a tu recepcionista. El botón de llamar puede tardar hasta "
                     "7 días en aparecer en todos los móviles."),
            "limit": ("Las llamadas aún no: Meta no las activa hasta que tu empresa esté verificada en Meta Business (o "
                      "hasta que hayas escrito a 2.000 personas distintas en 30 días). Verifícala y, cuando Meta te "
                      "confirme, conéctalo otra vez aquí."),
            "unavailable": "Las llamadas de WhatsApp aún no están disponibles. Ya lo sabemos y te avisaremos.",
            "failed": "No hemos podido conectar las llamadas. Ya lo sabemos y lo estamos mirando; el número sí está conectado.",
            "skipped": "Para que tu recepcionista conteste también las llamadas de WhatsApp, conéctalo otra vez abajo."},
        "again": "Cambiar el número o el token", "again_calls": "Conectar otra vez, para añadir las llamadas",
        "errors": {
            "token": ("Meta no acepta ese token. Genera otro, con los dos permisos y con la app, el número y la cuenta de "
                      "mensajes asignados al usuario del sistema, y vuelve a probar."),
            "ids": ("Meta no encuentra ese número en esa cuenta de WhatsApp. Comprueba los dos identificadores y que el "
                    "usuario del sistema tenga asignados el número («WhatsApp accounts») y la cuenta de mensajes "
                    "(«Messaging accounts»)."),
            "number_taken": ("Tu bandeja no ha aceptado ese número: puede que ya esté conectado en otra cuenta. Lo estamos "
                             "mirando y te escribimos."),
            "failed": "Algo ha fallado al conectar tu WhatsApp. Ya lo sabemos; puedes volver a intentarlo."},
    },
    "en": {
        "title_chat": "WhatsApp messages", "title_voice": "WhatsApp calls",
        "does_chat": "Your assistant can answer your WhatsApp messages too. It's optional: connect it any time.",
        "does_voice": "Your receptionist can answer the calls you get on WhatsApp too. It's optional: connect it any time.",
        "know": "Before you start", "how": "How to connect it, step by step",
        "know_chat": "<li>It works from day one. Meta bills you for the messages, at its own rates.</li>",
        "know_voice": ("<li>Meta only turns calls on once your company is verified in Meta Business (from a few minutes to "
                       "14 working days) or once you've messaged 2,000 different people in 30 days. Verifying is the "
                       "usual way.</li><li>Meta doesn't charge for the WhatsApp calls you receive.</li>"),
        "messages_by_hand": ("You answer the messages people send to that number yourself, from your Chatwoot inbox. Meta "
                             "charges for the replies."),
        "know_number": ("<li>The number stops working in the WhatsApp app on your phone: a new one is best.</li><li>The Meta "
                        "account, the number and the bill are yours.</li>"),
        "both_chat": "The same number serves your receptionist: connect it here and it gets the calls too.",
        "both_voice": "The same number serves your Chat Assistant: connect it here and it answers the messages too.",
        "finish_in_chat": 'The messages still need finishing, in <a href="/conectar?g=chat">Chat Assistant</a>.',
        "steps": (f"<li>{_link(_CREATE_APP, 'Create an app at Meta')} with your company's Facebook account "
                  "and the WhatsApp use case, and add "
                  "your number (Step 2, Production setup). If you used that number on WhatsApp, delete its account on your "
                  "phone first.</li>"
                  "<li>On that same screen, copy the <strong>Phone Number ID</strong> and the <strong>Messaging account ID"
                  "</strong> (it used to be called WhatsApp Business Account ID).</li>"
                  f"<li>In {_link(_USERS, 'system users')}, create one and assign it three things with all permissions: "
                  "your app, your number (under “WhatsApp accounts”) and your messaging account (under “Messaging "
                  "accounts”). Then generate a token that never expires, with the permissions "
                  "<code>whatsapp_business_management</code> and <code>whatsapp_business_messaging</code>.</li>"
                  "<li>Paste the three values here.</li>"),
        "phone_id": "Phone Number ID", "waba_id": "Messaging account ID", "token": "Permanent token",
        "token_hint": "Paste it only here. Never send it by e-mail or chat, not even to us.",
        "save": "Connect WhatsApp",
        "connecting": "We're connecting your WhatsApp: it usually takes about 5 minutes. This page refreshes itself.",
        "connected": "We've connected {number}.",
        "finish": "What's left is in your Meta app:",
        "publish": ("Publish the app: in {basic}, enter your privacy policy's address and save; then press {live}. Until it's "
                    "published, Meta doesn't deliver the messages."),
        "webhook": ("In {setup}, paste the first line into “Callback URL” and the second into “Verify token”, then press "
                    "“Verify and save”."),
        "webhook_then": ("In the “Webhook fields” table on that same screen, check that <strong>messages</strong> is on "
                         "(“Subscribed”)."),
        "test_chat": "To test it, message {number} from another phone: your assistant answers within seconds.",
        "test_person": "To test it, message {number} from another phone: the message shows up in your Chatwoot inbox.",
        "calls": {
            "live": ("WhatsApp calls to {number} go to your receptionist. The call button can take up to 7 days to show on "
                     "every phone."),
            "limit": ("Calls aren't on yet: Meta doesn't turn them on until your company is verified in Meta Business (or "
                      "until you've messaged 2,000 different people in 30 days). Verify it and, once Meta confirms, "
                      "connect it again here."),
            "unavailable": "WhatsApp calls aren't available yet. We know, and we'll tell you when they are.",
            "failed": "We couldn't connect the calls. We know and we're looking into it; the number itself is connected.",
            "skipped": "For your receptionist to answer WhatsApp calls too, connect it again below."},
        "again": "Change the number or the token", "again_calls": "Connect again, to add the calls",
        "errors": {
            "token": ("Meta doesn't accept that token. Generate another one, with both permissions and with the app, the "
                      "number and the messaging account assigned to the system user, and try again."),
            "ids": ("Meta can't find that number in that WhatsApp account. Check both ids, and that the system user has "
                    "both the number (“WhatsApp accounts”) and the messaging account (“Messaging accounts”) assigned."),
            "number_taken": ("Your inbox didn't accept that number: it may already be connected to another account. We're "
                             "looking into it and we'll write to you."),
            "failed": "Something failed while connecting your WhatsApp. We know; you can try again."},
    },
}
