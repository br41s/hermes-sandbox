"""«Que Google nos deje ver cómo va tu web»: the done page's Search Console steps (fork-owned).

With ``GSC_CUSTOMER_SIGNIN=on`` it is a notice and a button: the customer signs in with Google
(``google_access.py``). Without it, or as the other way under the button, they add our read-only
service account to their own property. Either way the weekly watch
(``maintenance/search_console_watch.py``) then sees the site by itself. Only the account's
address is ever shown. The key stays in the service env and never reaches a rental.
"""

from __future__ import annotations

import base64
import json
import os
from html import escape

from hermes_cli import bl_rental_webhook as rental
from tools import search_console_access as access
from tools.maintenance_mail import valid_address

_T = {
    "es": ("Déjanos ver cómo te encuentra Google (recomendado)",
           "Con tu permiso de solo lectura te avisamos si tus visitas de Google caen, y tus agentes mejoran "
           "primero las páginas que Google ya enseña. No podemos cambiar nada.",
           ('Abre <a href="https://search.google.com/search-console" target="_blank" rel="noopener noreferrer">'
            "Google Search Console</a> y elige tu web.",
            "Ve a Ajustes → Usuarios y permisos → Añadir usuario.",
            "Pega esta dirección: <code>{email}</code>",
            "En Permiso elige «Restringido» y pulsa Añadir."),
           "Si tu web todavía no está en Search Console, puedes hacerlo más adelante."),
    "en": ("Let us see how Google finds you (recommended)",
           "With your read-only permission we warn you if your Google visits drop, and your agents improve first "
           "the pages Google already shows. We can't change anything.",
           ('Open <a href="https://search.google.com/search-console" target="_blank" rel="noopener noreferrer">'
            "Google Search Console</a> and choose your website.",
            "Go to Settings → Users and permissions → Add user.",
            "Paste this address: <code>{email}</code>",
            "Under Permission choose “Restricted” and press Add."),
           "If your website isn't in Search Console yet, you can do this later."),
}

_BUTTON = {
    "es": ("Medimos tu web en Google (recomendado)",
           "Con tu permiso vemos con qué búsquedas aparece tu web y en qué páginas. Te avisamos si tus visitas de "
           "Google caen, y tus agentes mejoran primero las páginas que Google ya enseña.",
           "Es solo lectura: no podemos cambiar nada y solo leemos los datos de {host}. Entra con la cuenta de Google que usas "
           "en Search Console. Puedes retirar el permiso cuando quieras en tu cuenta de Google.",
           "Dar permiso con Google", "Prefiero hacerlo a mano",
           "Ya tenemos tu permiso para ver cómo aparece tu web en Google. Puedes retirarlo cuando quieras en tu "
           "cuenta de Google."),
    "en": ("We measure your website in Google (recommended)",
           "With your permission we see which searches your website appears for, and on which pages. We warn you if "
           "your Google visits drop, and your agents improve first the pages Google already shows.",
           "It is read-only: we can't change anything, and we only read the data of {host}. Sign in with the Google account "
           "you use in Search Console. You can withdraw the permission whenever you like in your Google account.",
           "Give permission with Google", "I'd rather do it by hand",
           "We have your permission to see how your website appears in Google. You can withdraw it whenever you "
           "like in your Google account."),
}


def reader_email() -> str:
    """The service account's address, or "" when the key is missing or unreadable."""
    # The service's own key: the page runs in no profile's secret scope (flow.registry_automation_key).
    raw = os.environ.get("GSC_SERVICE_ACCOUNT_B64", "")
    try:
        email = json.loads(base64.b64decode(raw)).get("client_email", "") if raw else ""
    except (ValueError, AttributeError):
        return ""
    return email if isinstance(email, str) and valid_address(email) else ""


def card(lang: str, session: dict) -> str:
    """The button, or the steps by hand while it is off; "" when neither is possible."""
    done = session.get("done") or {}
    link, host = done.get("google_link"), access.host_of(str(done.get("site_url") or ""))  # routes puts the link
    return _button(lang, link, host) if link and host else _by_hand(lang)


def _button(lang: str, link: str, host: str) -> str:
    title, intro, limits, label, by_hand, granted = _BUTTON[lang]
    if access.load(rental._hermes_home(), host):
        return f'<div class="card"><h2>{escape(title)}</h2><p>{escape(granted)}</p></div>'
    steps = _steps(lang)
    other = f'<details><summary>{escape(by_hand)}</summary>{steps}</details>' if steps else ""
    return (f'<div class="card"><h2>{escape(title)}</h2><p>{escape(intro)}</p><p>{escape(limits.format(host=host))}</p>'
            f'<p><a class="button" href="{escape(link)}" rel="noreferrer">{escape(label)}</a></p>{other}'
            f'<p class="muted">{escape(_T[lang][3])}</p></div>')


def _steps(lang: str) -> str:
    email = reader_email()
    return f"<ol>{''.join(f'<li>{step.format(email=escape(email))}</li>' for step in _T[lang][2])}</ol>" if email else ""


def _by_hand(lang: str) -> str:
    title, intro, _, later = _T[lang]
    steps = _steps(lang)
    return (f'<div class="card"><h2>{escape(title)}</h2><p>{escape(intro)}</p>{steps}'
            f'<p class="muted">{escape(later)}</p></div>') if steps else ""
