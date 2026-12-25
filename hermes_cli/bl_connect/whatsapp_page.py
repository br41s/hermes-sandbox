"""The done page's WhatsApp section (fork-owned): how to get the customer's number ready at Meta, the
form that connects it, and what is left to do once it is. A pure function over ``whatsapp.facts``;
every value it shows is escaped here."""

from __future__ import annotations

from html import escape
from typing import Any, Optional


def waiting(info: Optional[dict]) -> bool:
    """Whether the page should reload itself; never while it shows the form, which a reload would wipe."""
    return bool(info) and info.get("status") == "connecting"


def page_html(info: Optional[dict], lang: str, csrf: str, guide: str) -> str:
    """The WhatsApp block. ``guide``: the service's screen it shows on (``chat`` or ``voice``)."""
    if not info:
        return ""
    t = _PAGE["en" if lang == "en" else "es"]
    status, number = info.get("status"), escape(str(info.get("number") or ""))
    if status == "connecting":
        return _wrap(t, f'<p class="notice">{t["connecting"]}</p>')
    if status == "connected":
        body = _connected(info, t, number)
        again = t["again_calls"] if info.get("voice") and info.get("calls") != "live" else t["again"]
        return _wrap(t, f"{body}<details><summary>{again}</summary>{_form(t, csrf, guide)}</details>")
    notice = f'<p class="notice">{t["errors"].get(info.get("error"), t["errors"]["failed"])}</p>' if status == "failed" else ""
    does = "does_both" if info.get("chat") and info.get("voice") else "does_chat" if info.get("chat") else "does_voice"
    limit = f'<p class="muted">{t["limit_note"]}</p>' if info.get("voice") else ""
    return _wrap(t, f'<p>{t[does]}</p>{notice}<p>{t["before"]}</p>{limit}<ol>{t["steps"]}</ol>{_form(t, csrf, guide)}')


def pointer(info: Optional[dict], lang: str) -> str:
    """On the receptionist's screen of a customer who also has the chat: where the number is connected."""
    if not info or info.get("calls") == "live":
        return ""
    return f'<p class="muted">{_PAGE["en" if lang == "en" else "es"]["pointer"]}</p>'


def _wrap(t: dict, body: str) -> str:
    return f'<div class="whatsapp"><h3>{t["title"]}</h3>{body}</div>'


def _connected(info: dict, t: dict, number: str) -> str:
    parts = [f'<p class="notice">{t["connected"].format(number=number)}</p>',
             f'<p>{t["webhook"]}</p><pre style="white-space:pre-wrap;user-select:all;font-size:.85em">'
             f'{escape(str(info.get("callback_url") or ""))}</pre>'
             f'<pre style="white-space:pre-wrap;user-select:all;font-size:.85em">{escape(str(info.get("verify_token") or ""))}</pre>',
             f'<p>{t["webhook_then"]}</p>',
             f'<p>{t["test_chat" if info.get("chat") else "test_person"].format(number=number)}</p>']
    if info.get("voice"):  # «skipped»: connected before the receptionist was bought
        parts.append(f'<p>{t["calls"].get(info.get("calls"), t["calls"]["skipped"]).format(number=number)}</p>')
    return "".join(parts)


def _form(t: dict, csrf: str, guide: str) -> str:
    return (
        '<form method="post" action="/conectar"><input type="hidden" name="action" value="whatsapp">'
        f'<input type="hidden" name="g" value="{escape(guide)}"><input type="hidden" name="csrf" value="{escape(csrf)}">'
        f'<label for="wa_phone">{t["phone_id"]}</label>'
        '<input id="wa_phone" name="phone_number_id" type="text" inputmode="numeric" required maxlength="25" autocomplete="off">'
        f'<label for="wa_waba">{t["waba_id"]}</label>'
        '<input id="wa_waba" name="waba_id" type="text" inputmode="numeric" required maxlength="25" autocomplete="off">'
        f'<label for="wa_token">{t["token"]}</label>'
        '<input id="wa_token" name="whatsapp_token" type="password" required maxlength="600" autocomplete="off">'
        f'<p class="muted">{t["token_hint"]}</p><button class="button" type="submit">{t["save"]}</button></form>')


_APPS = '<a href="https://developers.facebook.com/apps" target="_blank" rel="noopener noreferrer">developers.facebook.com/apps</a>'
_USERS = ('<a href="https://business.facebook.com/latest/settings/system_users" target="_blank" '
          'rel="noopener noreferrer">{}</a>')

_PAGE: dict[str, dict[str, Any]] = {
    "es": {
        "title": "WhatsApp",
        "does_both": ("Conecta el WhatsApp de tu negocio: tu asistente contesta los mensajes y tu recepcionista, las "
                      "llamadas. Es opcional y puedes hacerlo cuando quieras."),
        "does_chat": ("Conecta el WhatsApp de tu negocio y tu asistente contesta también los mensajes que te lleguen "
                      "ahí. Es opcional y puedes hacerlo cuando quieras."),
        "does_voice": ("Conecta el WhatsApp de tu negocio y tu recepcionista contesta las llamadas que te hagan por "
                       "WhatsApp. Los mensajes te llegan a tu bandeja de Chatwoot, para que los contestes tú."),
        "before": ("<strong>Antes de empezar:</strong> el número dejará de funcionar en la app de WhatsApp del móvil, así "
                   "que lo mejor es usar uno nuevo. Meta te cobra a ti los mensajes según su tarifa; las llamadas que "
                   "recibes son gratis."),
        "limit_note": ("Para las llamadas, Meta pide que tu número pueda escribir a 2.000 personas al día. Un número "
                       "nuevo suele empezar por debajo: conéctalo ya para los mensajes y añade las llamadas cuando Meta "
                       "te suba el límite."),
        "steps": (f"<li>Entra en {_APPS} con la cuenta de Facebook de tu empresa, crea una app con el caso de uso de "
                  "WhatsApp y añade tu número (Step 2, Production setup). Si usabas ese número en WhatsApp, borra antes "
                  "su cuenta en el móvil.</li>"
                  "<li>En esa misma pantalla, copia el <strong>Phone Number ID</strong> y el <strong>WhatsApp Business "
                  "Account ID</strong>.</li>"
                  f"<li>En {_USERS.format('usuarios del sistema')}, crea uno y asígnale tu app y tu cuenta de WhatsApp con "
                  "todos los permisos. Después genera un token que no caduque nunca, con los permisos "
                  "<code>whatsapp_business_management</code> y <code>whatsapp_business_messaging</code>.</li>"
                  "<li>Publica la app: App settings → Basic (pide la dirección de tu política de privacidad) y luego "
                  "Publish. Sin publicar, Meta no entrega nada.</li><li>Pega aquí los tres datos.</li>"),
        "phone_id": "Phone Number ID", "waba_id": "WhatsApp Business Account ID", "token": "Token permanente",
        "token_hint": "Pégalo solo aquí. No lo envíes nunca por correo ni por chat, tampoco a nosotros.",
        "save": "Conectar WhatsApp",
        "connecting": "Estamos conectando tu WhatsApp: suele tardar unos 5 minutos. Esta página se actualiza sola.",
        "connected": "Hemos conectado el {number}.",
        "webhook": ("Último paso, en tu app de Meta: Step 2 → Configure Webhooks. Pega la primera línea en «Callback URL» "
                    "y la segunda en «Verify token», y pulsa «Verify and save»."),
        "webhook_then": "En la tabla «Webhook fields» de esa misma pantalla, activa <strong>messages</strong>: viene apagado.",
        "test_chat": "Para probarlo, escribe al {number} desde otro móvil: tu asistente te contesta en unos segundos.",
        "test_person": "Para probarlo, escribe al {number} desde otro móvil: el mensaje aparece en tu bandeja de Chatwoot.",
        "calls": {
            "live": ("Las llamadas de WhatsApp al {number} van a tu recepcionista. El botón de llamar puede tardar hasta "
                     "7 días en aparecer en todos los móviles."),
            "limit": ("Las llamadas aún no: Meta pide que tu número pueda escribir a 2.000 personas al día. Cuando te "
                      "suba el límite (lo ves en WhatsApp Manager), vuelve aquí y conéctalo otra vez."),
            "unavailable": "Las llamadas de WhatsApp aún no están disponibles. Ya lo sabemos y te avisaremos.",
            "failed": "No hemos podido conectar las llamadas. Ya lo sabemos y lo estamos mirando; los mensajes sí funcionan.",
            "skipped": "Para que tu recepcionista conteste también las llamadas de WhatsApp, conéctalo otra vez abajo."},
        "again": "Cambiar el número o el token", "again_calls": "Conectar otra vez, para añadir las llamadas",
        "errors": {
            "token": ("Meta no acepta ese token. Genera otro, con los dos permisos y con tu cuenta de WhatsApp asignada al "
                      "usuario del sistema, y vuelve a probar."),
            "ids": ("Meta no encuentra ese número en esa cuenta de WhatsApp. Comprueba los dos identificadores y que el "
                    "usuario del sistema tenga asignada tu cuenta de WhatsApp."),
            "number_taken": ("Tu bandeja no ha aceptado ese número: puede que ya esté conectado en otra cuenta. Lo estamos "
                             "mirando y te escribimos."),
            "failed": "Algo ha fallado al conectar tu WhatsApp. Ya lo sabemos; puedes volver a intentarlo."},
        "pointer": ('¿Quieres que conteste también las llamadas de WhatsApp? Conecta tu número en '
                    '<a href="/conectar?g=chat">Chat Assistant</a>.'),
    },
    "en": {
        "title": "WhatsApp",
        "does_both": ("Connect your business's WhatsApp: your assistant answers the messages and your receptionist the "
                      "calls. It's optional and you can do it any time."),
        "does_chat": ("Connect your business's WhatsApp and your assistant also answers the messages you get there. It's "
                      "optional and you can do it any time."),
        "does_voice": ("Connect your business's WhatsApp and your receptionist answers the calls people make to it on "
                       "WhatsApp. Messages reach your Chatwoot inbox, for you to answer."),
        "before": ("<strong>Before you start:</strong> the number stops working in the WhatsApp app on your phone, so a new "
                   "one is best. Meta bills you for messages at its own rates; the calls you receive are free."),
        "limit_note": ("For calls, Meta requires that your number can message 2,000 people a day. A new number usually "
                       "starts below that: connect it now for messages and add the calls once Meta raises your limit."),
        "steps": (f"<li>Go to {_APPS} with your company's Facebook account, create an app with the WhatsApp use case and add "
                  "your number (Step 2, Production setup). If you used that number on WhatsApp, delete its account on your "
                  "phone first.</li>"
                  "<li>On that same screen, copy the <strong>Phone Number ID</strong> and the <strong>WhatsApp Business "
                  "Account ID</strong>.</li>"
                  f"<li>In {_USERS.format('system users')}, create one and assign it your app and your WhatsApp account with "
                  "all permissions. Then generate a token that never expires, with the permissions "
                  "<code>whatsapp_business_management</code> and <code>whatsapp_business_messaging</code>.</li>"
                  "<li>Publish the app: App settings → Basic (it asks for your privacy policy's address), then Publish. "
                  "Until it's published, Meta delivers nothing.</li><li>Paste the three values here.</li>"),
        "phone_id": "Phone Number ID", "waba_id": "WhatsApp Business Account ID", "token": "Permanent token",
        "token_hint": "Paste it only here. Never send it by e-mail or chat, not even to us.",
        "save": "Connect WhatsApp",
        "connecting": "We're connecting your WhatsApp: it usually takes about 5 minutes. This page refreshes itself.",
        "connected": "We've connected {number}.",
        "webhook": ("Last step, in your Meta app: Step 2 → Configure Webhooks. Paste the first line into “Callback URL” and "
                    "the second into “Verify token”, then press “Verify and save”."),
        "webhook_then": "In the “Webhook fields” table on that same screen, turn on <strong>messages</strong>: it starts off.",
        "test_chat": "To test it, message {number} from another phone: your assistant answers within seconds.",
        "test_person": "To test it, message {number} from another phone: the message shows up in your Chatwoot inbox.",
        "calls": {
            "live": ("WhatsApp calls to {number} go to your receptionist. The call button can take up to 7 days to show on "
                     "every phone."),
            "limit": ("Calls aren't on yet: Meta requires that your number can message 2,000 people a day. Once your limit "
                      "goes up (WhatsApp Manager shows it), come back here and connect it again."),
            "unavailable": "WhatsApp calls aren't available yet. We know, and we'll tell you when they are.",
            "failed": "We couldn't connect the calls. We know and we're looking into it; messages do work.",
            "skipped": "For your receptionist to answer WhatsApp calls too, connect it again below."},
        "again": "Change the number or the token", "again_calls": "Connect again, to add the calls",
        "errors": {
            "token": ("Meta doesn't accept that token. Generate another one, with both permissions and with your WhatsApp "
                      "account assigned to the system user, and try again."),
            "ids": ("Meta can't find that number in that WhatsApp account. Check both ids, and that the system user has your "
                    "WhatsApp account assigned."),
            "number_taken": ("Your inbox didn't accept that number: it may already be connected to another account. We're "
                             "looking into it and we'll write to you."),
            "failed": "Something failed while connecting your WhatsApp. We know; you can try again."},
        "pointer": ('Should it answer WhatsApp calls too? Connect your number in '
                    '<a href="/conectar?g=chat">Chat Assistant</a>.'),
    },
}
