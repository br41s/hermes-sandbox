"""The done page's phone receptionist section (fork-owned).

Phase E of the AI receptionist: ``voice.py`` keeps the order's record and moves it, this renders
what the customer sees on the connect page's last step, in Spanish or English. A pure function:
every value it shows comes from ``voice.facts`` (never from a form) and is escaped here.
"""

from __future__ import annotations

from html import escape
from typing import Optional

from hermes_cli.bl_connect import voice

_PREPARING = ("waiting_order", "requested", "creating_flow", "creating_inbox", "waiting_chat")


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
        return _wrap(t, f'<p class="notice">{t["live"].format(number=escape(number))}</p>')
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
        '<input type="hidden" name="action" value="voice_number">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">{choices}'
        f'<label for="voice_number">{t["number_label"]}</label>'
        '<input id="voice_number" name="number" type="tel" required maxlength="20" '
        'placeholder="+34 986 123 456" autocomplete="off">'
        f'<button class="button" type="submit">{t["save"]}</button></form>'
    )


def _testing(info: dict, t: dict, csrf: str) -> str:
    """How to point the customer's own number at the receptionist, and the test call."""
    kind = str(info.get("number_kind") or "")
    number = str(info.get("number") or "")
    digits = number.removeprefix("+")
    parts = []
    if kind == "forward":
        parts.append(f'<p>{t["forward_steps"].format(number=escape(number), digits_plus=escape(number))}</p>')
        parts.append(_twiml(digits))
    elif kind == "twilio":
        parts.append(f'<p>{t["twilio_steps"].format(number=escape(number))}</p>')
        parts.append(_twiml(digits))
    elif kind == "sip":
        parts.append(f'<p>{t["sip_steps"]}</p>')
    parts.append(f'<p>{t["call_then"].format(number=escape(number))}</p>')
    if info.get("test_pending"):
        parts.append(f'<p class="notice">{t["checking"]}</p>')
        return "".join(parts)
    if info.get("test_checked_at") and not info.get("test_seen"):
        parts.append(f'<p class="notice">{t["no_call"]}</p>')
    parts.append(
        '<form method="post" action="/conectar"><input type="hidden" name="action" value="voice_test">'
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        f'<button class="button" type="submit">{t["test_button"]}</button></form>')
    return "".join(parts)


def _twiml(digits: str) -> str:
    """The TwiML a Twilio number answers with: the call goes to the receptionist over SIP."""
    code = (f'<Response><Dial answerOnBridge="true"><Sip>sip:{digits}@{voice.SIP_HOST}:5060;'
            "transport=udp;edge=frankfurt</Sip></Dial></Response>")
    return f'<pre style="white-space:pre-wrap;user-select:all;font-size:.85em">{escape(code)}</pre>'


_PAGE = {
    "es": {
        "title": "Recepcionista telefónica",
        "live": "Tu recepcionista ya atiende las llamadas del {number}.",
        "pending": ("Tu recepcionista se prepara en cuanto terminemos lo de arriba. Te avisamos por correo."),
        "preparing": ("Estamos preparando tu recepcionista. Vuelve a abrir este enlace en unos minutos para darle "
                      "un número."),
        "blocked": "Algo ha fallado al preparar tu recepcionista. Ya lo sabemos y te escribimos.",
        "intro": ("Elige cómo llegan las llamadas a tu recepcionista. El número lo contratas tú, a tu nombre, en "
                  "Twilio o Zadarma."),
        "number_taken": "Ese número ya lo usa otra recepcionista. Escribe otro.",
        "forward": "Conservo mi número de siempre y lo desvío a un número nuevo de Twilio o Zadarma",
        "forward_hint": "Escribe abajo el número nuevo (al que desvías).",
        "twilio": "Mi número de Twilio manda las llamadas a la recepcionista",
        "twilio_hint": "Escribe abajo ese número de Twilio.",
        "sip": "Mi número de Zadarma o mi centralita VoIP las manda por SIP",
        "sip_hint": ("Escribe abajo el número que marcan tus clientes. Te enviamos los datos SIP por correo."),
        "number_label": "Número, con el prefijo del país",
        "save": "Guardar el número",
        "adding": "Estamos conectando el {number}. Vuelve a abrir este enlace en unos minutos.",
        "forward_steps": (
            "1. En tu cuenta de Twilio o Zadarma, apunta el {number} a nuestra recepcionista (en Twilio: el "
            "número → «A call comes in» → TwiML con el código de abajo). 2. Desvía tu número de siempre al "
            "{number}: desde tu móvil marca **21*{digits_plus}# (siempre) o **61*{digits_plus}# (si no "
            "contestas) y pulsa llamar; ##21# lo quita. En un fijo o una centralita, pídelo a tu operador."),
        "twilio_steps": ("En Twilio: Phone Numbers → el {number} → «A call comes in» → TwiML Bin con este código, "
                         "y guarda:"),
        "sip_steps": ("Te enviamos por correo el servidor, el usuario y la contraseña SIP para tu Zadarma o tu "
                      "centralita. Cuando los tengas puestos, haz la llamada de prueba."),
        "call_then": ("Después llama al {number} desde otro teléfono, habla un poco con la recepcionista (más de "
                      "10 segundos) y cuelga. Luego pulsa el botón."),
        "checking": "Comprobando tu llamada de prueba… vuelve a abrir este enlace en unos minutos.",
        "no_call": "Todavía no vemos ninguna llamada de prueba. Llama otra vez y pulsa el botón.",
        "test_button": "Ya he hecho la llamada de prueba",
    },
    "en": {
        "title": "Phone receptionist",
        "live": "Your receptionist now answers calls to {number}.",
        "pending": "Your receptionist is set up as soon as we finish the above. We'll e-mail you.",
        "preparing": ("We're preparing your receptionist. Open this link again in a few minutes to give it a "
                      "number."),
        "blocked": "Something failed while preparing your receptionist. We know and we'll write to you.",
        "intro": ("Choose how calls reach your receptionist. You buy the number yourself, in your name, from "
                  "Twilio or Zadarma."),
        "number_taken": "That number is already used by another receptionist. Enter another one.",
        "forward": "I keep my usual number and forward it to a new Twilio or Zadarma number",
        "forward_hint": "Enter the new number (the one you forward to) below.",
        "twilio": "My Twilio number sends calls to the receptionist",
        "twilio_hint": "Enter that Twilio number below.",
        "sip": "My Zadarma number or my VoIP PBX sends them by SIP",
        "sip_hint": "Enter the number your customers dial below. We'll e-mail you the SIP details.",
        "number_label": "Number, with the country code",
        "save": "Save the number",
        "adding": "We're connecting {number}. Open this link again in a few minutes.",
        "forward_steps": (
            "1. In your Twilio or Zadarma account, point {number} at our receptionist (in Twilio: the number → "
            "“A call comes in” → TwiML with the code below). 2. Forward your usual number to {number}: from "
            "your mobile dial **21*{digits_plus}# (always) or **61*{digits_plus}# (when you don't answer) and "
            "press call; ##21# removes it. On a landline or a PBX, ask your operator."),
        "twilio_steps": ("In Twilio: Phone Numbers → {number} → “A call comes in” → a TwiML Bin with this code, "
                         "then save:"),
        "sip_steps": ("We'll e-mail you the SIP server, user and password for your Zadarma or your PBX. Once "
                      "they're in place, make the test call."),
        "call_then": ("Then call {number} from another phone, talk to the receptionist for a bit (over 10 "
                      "seconds) and hang up. Then press the button."),
        "checking": "Checking your test call… open this link again in a few minutes.",
        "no_call": "We don't see a test call yet. Call again and press the button.",
        "test_button": "I've made the test call",
    },
}
