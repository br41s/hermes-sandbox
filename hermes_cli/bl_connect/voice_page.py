"""The done page's phone receptionist section (fork-owned).

Phase E of the AI receptionist: ``voice.py`` keeps the order's record and moves it, this renders
what the customer sees on the connect page's last step, in Spanish or English. A pure function:
every value it shows comes from ``voice.facts`` (never from a form) and is escaped here.
"""

from __future__ import annotations

from html import escape
from typing import Optional

from hermes_cli.bl_connect import voice, whatsapp

_PREPARING = ("waiting_order", "requested", "creating_flow", "creating_inbox", "waiting_chat")


# The states in which the receptionist waits on the customer (the number, then the test call).
NEEDS_CUSTOMER = ("needs_number", "testing")


def page_html(info: Optional[dict], lang: str, csrf: str, pending: bool = False) -> str:
    """The receptionist's block: its state, the number form or the test call. "" when there is none.

    ``pending``: the order itself is not provisioned yet, so the receptionist waits for it too.
    """
    if not info:
        return ""
    t = _PAGE["en" if lang == "en" else "es"]
    status = str(info.get("status") or "")
    number = str(info.get("number") or "")
    if status == "live":
        live = f'<p class="notice">{t["live"].format(number=escape(number))}</p>'
        return _wrap(t, live + _add_phone(info, t, csrf))
    if pending:
        return _wrap(t, f'<p class="notice">{t["pending"]}</p>')
    if status in _PREPARING:
        return _wrap(t, f'<p class="notice">{t["preparing"]}</p>')
    if status == "blocked":
        return _wrap(t, f'<p class="notice">{t["blocked"]}</p>')
    if status == "needs_number":
        return _wrap(t, _number_form(info, t, csrf))
    if status == "adding_number":
        return _wrap(t, f'<p class="notice">{t["adding"].format(number=escape(number))}</p>')
    if status == "testing":
        return _wrap(t, _testing(info, t, csrf))
    return ""


def waiting(info: Optional[dict], pending: bool = False) -> bool:
    """Whether the receptionist is waiting on the runner: the page then reloads itself (no script: the
    connect page's CSP allows none). Never while it shows a form, which a reload would wipe."""
    if not info or pending:
        return False
    status = str(info.get("status") or "")
    return status in _PREPARING or status == "adding_number" or (status == "testing" and bool(info.get("test_pending")))


def _wrap(t: dict, body: str) -> str:
    return f'<div class="voice"><h3>{t["title"]}</h3>{body}</div>'


def _number_form(info: dict, t: dict, csrf: str) -> str:
    """The three ways a call reaches the receptionist, and the number to give it."""
    notice = f'<p class="notice">{t["number_taken"]}</p>' if info.get("number_error") == "number_taken" else ""
    choices = "".join(
        f'<label class="choice"><input type="radio" name="number_kind" value="{kind}"'
        f'{" checked" if kind == voice.NUMBER_KINDS[0] else ""}>'
        f'<span><strong>{t[kind]}</strong><br><span class="muted">{t[kind + "_hint"]}</span></span></label>'
        for kind in voice.NUMBER_KINDS)
    return (
        f'<p>{t["intro"]}</p>{notice}<form method="post" action="/conectar">'
        '<input type="hidden" name="action" value="voice_number"><input type="hidden" name="g" value="voice">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">{choices}'
        f'<label for="voice_number">{t["number_label"]}</label>'
        '<input id="voice_number" name="number" type="tel" required maxlength="20" '
        'placeholder="+34 986 123 456" autocomplete="off">'
        f'<button class="button" type="submit">{t["save"]}</button></form>'
    )


def _add_phone(info: dict, t: dict, csrf: str) -> str:
    """For a receptionist that only answers WhatsApp calls: an ordinary number too."""
    if info.get("number_kind") != whatsapp.KIND:
        return ""
    return f'<details><summary>{t["add_phone"]}</summary>{_number_form(info, t, csrf)}</details>'


def _testing(info: dict, t: dict, csrf: str) -> str:
    """How to point the customer's Twilio number at the receptionist, and the test call."""
    number = str(info.get("number") or "")
    parts = []
    on_whatsapp = info.get("number_kind") == whatsapp.KIND
    if on_whatsapp:
        parts.append(f'<p>{t["whatsapp_steps"].format(number=escape(number))}</p>')
    elif info.get("number_kind") == "forward":
        parts.append(f'<p>{t["forward_steps"].format(number=escape(number))}</p>')
    else:
        parts.append(f'<p>{t["twilio_steps"].format(number=escape(number))}</p>')
    if info.get("sip_user") and info.get("sip_password"):
        parts.append(_twiml(str(info["sip_user"]), str(info["sip_password"]), str(info.get("after_dial_url") or "")))
        parts.append(f'<p class="muted">{t["twiml_secret"]}</p>')
    if not on_whatsapp:
        parts.append(f'<p>{t["call_then"].format(number=escape(number))}</p>')
    if info.get("test_pending"):
        parts.append(f'<p class="notice">{t["checking"]}</p>')
        return "".join(parts)
    if info.get("test_checked_at") and not info.get("test_seen"):
        parts.append(f'<p class="notice">{t["no_call"]}</p>')
    parts.append(
        '<form method="post" action="/conectar"><input type="hidden" name="action" value="voice_test">'
        '<input type="hidden" name="g" value="voice">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        f'<button class="button" type="submit">{t["test_button"]}</button></form>')
    parts.append(_add_phone(info, t, csrf))
    return "".join(parts)


def _twiml(user: str, password: str, after_dial: str = "") -> str:
    """The TwiML the customer's Twilio number answers with: the call goes to their own SIP user,
    which Asterisk only lets in with this password (E3). ``after_dial`` is the voicemail when it
    does not answer in 15 seconds."""
    voicemail = f' timeout="15" action="{after_dial}"' if after_dial else ""
    code = (f'<Response><Dial answerOnBridge="true"{voicemail}><Sip username="{user}" password="{password}">'
            f"sip:{user}@{voice.SIP_HOST}:5060;transport=udp;edge=frankfurt</Sip></Dial></Response>")
    return f'<pre style="white-space:pre-wrap;user-select:all;font-size:.85em">{escape(code)}</pre>'


_PAGE = {
    "es": {
        "title": "Recepcionista telefónica",
        "live": "Tu recepcionista ya atiende las llamadas del {number}.",
        "pending": "Tu recepcionista se configura sola cuando tu web esté lista. Te avisamos por correo.",
        "preparing": ("Estamos preparando tu recepcionista: suele tardar unos 10 minutos. Esta página se actualiza "
                      "sola y, cuando esté lista, te pedirá el número."),
        "blocked": ("Algo ha fallado al preparar tu recepcionista. Si no queda lista en 48 horas, te devolvemos su "
                    "parte del pago; no tienes que hacer nada."),
        "intro": ("Elige cómo llegan las llamadas a tu recepcionista. El número lo contratas tú, a tu nombre, en "
                  "Twilio."),
        "number_taken": "Ese número ya lo usa otra recepcionista. Escribe otro.",
        "forward": "Conservo mi número de siempre y lo desvío a un número nuevo de Twilio",
        "forward_hint": "Escribe abajo el número nuevo (al que desvías).",
        "twilio": "Mi número de Twilio manda las llamadas a la recepcionista",
        "twilio_hint": "Escribe abajo ese número de Twilio.",
        "number_label": "Número, con el prefijo del país",
        "save": "Guardar el número",
        "adding": "Estamos conectando el {number}: suele tardar unos 5 minutos. Esta página se actualiza sola.",
        "forward_steps": (
            "1. En Twilio: Phone Numbers → el {number} → «A call comes in» → TwiML Bin con el código de abajo, y "
            "guarda. 2. Desvía tu número de siempre al {number}: desde tu móvil marca **21*{number}# (siempre) "
            "o **61*{number}# (si no contestas) y pulsa llamar; ##21# lo quita. En un fijo o una centralita, "
            "pídelo a tu operador."),
        "twilio_steps": ("En Twilio: Phone Numbers → el {number} → «A call comes in» → TwiML Bin con este código, "
                         "y guarda:"),
        "twiml_secret": ("El código lleva la contraseña de tu línea: no lo compartas. Sale aquí hasta que tu "
                         "recepcionista esté en marcha."),
        "call_then": ("Después llama al {number} desde otro teléfono, habla un poco con la recepcionista (más de "
                      "10 segundos) y cuelga. Luego pulsa el botón."),
        "whatsapp_steps": ("Tu recepcionista ya está en el WhatsApp {number}. Llámalo por WhatsApp desde otro móvil, "
                           "habla un poco con ella (más de 10 segundos) y cuelga. Luego pulsa el botón. El botón de "
                           "llamar de WhatsApp puede tardar hasta 7 días en aparecer."),
        "add_phone": "Que conteste también un teléfono normal",
        "checking": "Comprobando tu llamada de prueba (unos 5 minutos)… Esta página se actualiza sola.",
        "no_call": "Todavía no vemos ninguna llamada de prueba. Llama otra vez y pulsa el botón.",
        "test_button": "Ya he hecho la llamada de prueba",
    },
    "en": {
        "title": "Phone receptionist",
        "live": "Your receptionist now answers calls to {number}.",
        "pending": "Your receptionist sets itself up once your website is ready. We'll let you know by e-mail.",
        "preparing": ("We're preparing your receptionist: it usually takes about 10 minutes. This page refreshes "
                      "itself and asks for the number once it's ready."),
        "blocked": ("Something failed while preparing your receptionist. If it isn't ready within 48 hours, we "
                    "refund its part of the payment; there's nothing you need to do."),
        "intro": ("Choose how calls reach your receptionist. You buy the number yourself, in your name, from "
                  "Twilio."),
        "number_taken": "That number is already used by another receptionist. Enter another one.",
        "forward": "I keep my usual number and forward it to a new Twilio number",
        "forward_hint": "Enter the new number (the one you forward to) below.",
        "twilio": "My Twilio number sends calls to the receptionist",
        "twilio_hint": "Enter that Twilio number below.",
        "number_label": "Number, with the country code",
        "save": "Save the number",
        "adding": "We're connecting {number}: it usually takes about 5 minutes. This page refreshes itself.",
        "forward_steps": (
            "1. In Twilio: Phone Numbers → {number} → “A call comes in” → a TwiML Bin with the code below, then "
            "save. 2. Forward your usual number to {number}: from your mobile dial **21*{number}# (always) or "
            "**61*{number}# (when you don't answer) and press call; ##21# removes it. On a landline or a PBX, "
            "ask your operator."),
        "twilio_steps": ("In Twilio: Phone Numbers → {number} → “A call comes in” → a TwiML Bin with this code, "
                         "then save:"),
        "twiml_secret": ("The code carries your line's password: don't share it. It shows here until your "
                         "receptionist is live."),
        "call_then": ("Then call {number} from another phone, talk to the receptionist for a bit (over 10 "
                      "seconds) and hang up. Then press the button."),
        "whatsapp_steps": ("Your receptionist is now on WhatsApp at {number}. Call it on WhatsApp from another phone, "
                           "talk to it for a bit (over 10 seconds) and hang up. Then press the button. WhatsApp's call "
                           "button can take up to 7 days to show."),
        "add_phone": "Have it answer an ordinary phone number too",
        "checking": "Checking your test call (about 5 minutes)… This page refreshes itself.",
        "no_call": "We don't see a test call yet. Call again and press the button.",
        "test_button": "I've made the test call",
    },
}
