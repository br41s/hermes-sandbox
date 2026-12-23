"""The self-serve connect page for BigLobster rentals on the customer's own website (fork-owned).

docs/platform-agnostic-agents.md §4.3 in bl-site-package. A customer who paid opens
``/conectar?o=<signed order link>``, types their site's address, approves BigLobster on their
own WordPress (an Application Password, never their password) or types their bl-site-package
panel password (checked live against the site), connects OpenRouter (a key in
their own account, through OpenRouter's PKCE sign-in), chooses how posts are published, and
the rental is provisioned with ``scripts/provision_bl_client.provision()`` — no human in the
loop. ``routes`` says what keeps a public page that ends in a paid provisioning safe.
"""

from hermes_cli.bl_connect.domain import router as _domain_router
from hermes_cli.bl_connect.google_access import router as _google_router
from hermes_cli.bl_connect.notices import router as _notices_router
from hermes_cli.bl_connect.password import router as _password_router
from hermes_cli.bl_connect.routes import router
from hermes_cli.bl_connect.rules import router as _rules_router

# The order notice and the sweep (reminders, 7-day alert, daily digest): notices.py.
router.include_router(_notices_router)
# The customer's own domain for a Site Launch website (/conectar/dominio): domain.py.
router.include_router(_domain_router)
# The customer's business rules for their Chat Assistant (/conectar/reglas): rules.py.
router.include_router(_rules_router)
# A new panel password for a Site Launch website, from the welcome e-mail (/conectar/contrasena): password.py.
router.include_router(_password_router)
# Read-only Search Console access by signing in with Google (/conectar/google): google_access.py.
router.include_router(_google_router)

__all__ = ["router"]
