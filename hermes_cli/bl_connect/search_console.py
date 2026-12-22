"""«Que Google nos deje ver cómo va tu web»: the done page's Search Console steps (fork-owned).

The customer adds our read-only service account to their own property; the weekly watch
(``maintenance/search_console_watch.py``) then sees the site by itself. Only the account's
address is ever shown. The key stays in the service env and never reaches a rental.
"""

from __future__ import annotations

import base64
import json
import os
from html import escape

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


def reader_email() -> str:
    """The service account's address, or "" when the key is missing or unreadable."""
    # The service's own key: the page runs in no profile's secret scope (flow.registry_automation_key).
    raw = os.environ.get("GSC_SERVICE_ACCOUNT_B64", "")
    try:
        email = json.loads(base64.b64decode(raw)).get("client_email", "") if raw else ""
    except (ValueError, AttributeError):
        return ""
    return email if isinstance(email, str) and valid_address(email) else ""


def card(lang: str) -> str:
    """The steps as a card, or "" when there is no account to share with."""
    email = reader_email()
    if not email:
        return ""
    title, intro, steps, later = _T[lang]
    items = "".join(f"<li>{step.format(email=escape(email))}</li>" for step in steps)
    return (f'<div class="card"><h2>{escape(title)}</h2><p>{escape(intro)}</p><ol>{items}</ol>'
            f'<p class="muted">{escape(later)}</p></div>')
