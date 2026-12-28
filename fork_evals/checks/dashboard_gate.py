"""Safety net #3 — the dashboard auth gate stays locked.

Why this exists: the cryptominer incident injected 25 fake MCP servers through
an *unauthenticated* public panel. The root-cause fix was the OAuth gate
(``hermes_cli.dashboard_auth.middleware``). This net locks that fix so it can't
silently regress — specifically, that the set of paths reachable WITHOUT auth
stays minimal and never grows to include a sensitive or mutation endpoint
(MCP/tools/config-write/exec), which is exactly the injection vector.

It reuses the real gate decision (``_path_is_public``) and the real allowlist
(``PUBLIC_API_PATHS``) rather than re-implementing them.
"""
from __future__ import annotations

from typing import Iterable, List

from hermes_cli.dashboard_auth.middleware import _path_is_public
from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS

# The exact set of /api paths that are ALLOWED to be public (unauthenticated).
# Each is read-only or carries its own auth (delegate). Anything in the live
# allowlist that is NOT here is a regression of the dashboard lockdown.
EXPECTED_PUBLIC: frozenset[str] = frozenset({
    "/api/status",            # liveness probe (portal wildcard health)
    # Desktop/backend readiness probe (upstream v2026.8.31). Read-only:
    # returns {ok, version, auth_required}. Discloses the Hermes version
    # without a login — accepted, the same build is public on GHCR.
    "/api/health",
    "/api/config/defaults",   # read-only schema/defaults for the SPA
    "/api/config/schema",
    "/api/model/info",        # read-only model metadata
    "/api/dashboard/themes",  # read-only skin manifests
    "/api/dashboard/plugins",
    # External orchestrator endpoint (BigLobster COO). Mutates — it runs an
    # arbitrary agent prompt — so it is on this list only because it fails
    # closed: hermes_cli/web_server.py's _verify_delegate_secret() refuses
    # every request unless HERMES_CALLBACK_SECRET is set, and then requires
    # an x-hermes-secret header matching it (hmac.compare_digest). That
    # header, not this allowlist, is the boundary.
    "/api/delegate",
    # Chronos managed-cron fire webhook (upstream v2026.7.20). Bypasses the
    # cookie gate because it carries its own short-lived NAS-minted JWT
    # (purpose=cron_fire) which the handler verifies — the JWT, not this
    # allowlist, is the boundary. Inert on this deployment: no cron.chronos.*
    # config is set, so verify_nas_fire_token() fails closed on an empty
    # expected_audience and every request 401s.
    "/api/cron/fire",
    # BigLobster payment-confirmed rental provisioning (fork-specific; see
    # AGENT_RENTAL_SETUP.md). This one DOES mutate — it creates a Hermes
    # profile and cron jobs — so it is on this list only because it fails
    # closed: hermes_cli/bl_rental_webhook.py refuses every request unless
    # BL_RENTAL_WEBHOOK_SECRET is set, and then requires an HMAC-SHA256
    # signature over "<timestamp>.<raw body>" inside a 300 s replay window.
    # The signature, not this allowlist, is the boundary. If that handler ever
    # grows an unauthenticated path, remove this entry with it.
    "/api/bl/rental/provision",
    # BigLobster's self-serve connect page (fork-specific; hermes_cli/bl_connect). Mutates in the
    # end (it provisions a paid order) and is public because the customer has no dashboard login.
    # It fails closed: without a valid order link signed with BL_RENTAL_WEBHOOK_SECRET every
    # request gets the "link no longer valid" page, and then every form needs the session's CSRF
    # token. If those routes ever grow an unauthenticated write, remove these entries with it.
    "/conectar",
    "/conectar/wp",
    "/conectar/openrouter",
    # The customer's own domain for a Site Launch website (fork-specific; hermes_cli/bl_connect/domain.py).
    # Fails closed: without a domain token that order_link.verify_domain accepts (HMAC keyed on
    # BL_RENTAL_WEBHOOK_SECRET under the "bl-domain.v1." prefix, refused while unset) every request
    # gets the "link no longer valid" page. A valid one only records the typed domain for the sweep;
    # nothing is returned but the DNS records to create. If it grows an unauthenticated write, remove it.
    "/conectar/dominio",
    # The customer's own business rules for their Chat Assistant (fork-specific;
    # hermes_cli/bl_connect/rules.py). Fails closed: without a rules token that
    # order_link.verify_rules accepts (HMAC keyed on BL_RENTAL_WEBHOOK_SECRET under the
    # "bl-rules.v1." prefix, refused while unset) every request gets the "link no longer valid"
    # page. A valid one only stores that order's own rules for its own assistant; nothing is
    # read back to the page but what the customer typed. If it grows another write, remove it.
    "/conectar/reglas",
    # A new panel password for a Site Launch website (fork-specific; hermes_cli/bl_connect/password.py).
    # Fails closed: without a token that order_link.verify_password / verify_password_set accepts
    # (HMAC under "bl-password.v1." / "bl-password-set.v1.", refused while unset) every request gets
    # the "link no longer valid" page. The welcome e-mail's token only e-mails a one-hour, single-use
    # link to the order's own address; only that link sets the password. If it grows another write, remove it.
    "/conectar/contrasena",
    # read-only Search Console sign-in: a signed link starts it, a signed state bound to the browser ends it
    "/conectar/google", "/conectar/google/vuelta",
    # A new order link for an expired one, e-mailed to the order's own address (fork-specific).
    "/conectar/nuevo-enlace",
    # The questionnaire's look previews (routes.style_preview): five fixed static images of a demo
    # site, the same for everyone; any other name is a 404. Read-only, nothing per customer.
    "/conectar/estilo/calida.webp",
    "/conectar/estilo/editorial.webp",
    "/conectar/estilo/studio.webp",
    "/conectar/estilo/despacho.webp",
    "/conectar/estilo/clasico.webp",
    # What happens to a paid order before /conectar ends (fork-specific; hermes_cli/bl_connect/notices.py).
    # The notice records an order only for a connect token that order_link.verify accepts (HMAC keyed
    # on BL_RENTAL_WEBHOOK_SECRET, refused while unset); the sweep sends customer reminders and needs
    # the rental webhook's HMAC over "<timestamp>.<raw body>" with a 300 s window. Neither reads secrets
    # back. If either grows an unauthenticated write, remove its entry with it.
    "/api/bl/order/notify",
    "/api/bl/order/sweep",
    # A subscription ended (fork-specific; hermes_cli/bl_offboarding.py): same HMAC as the sweep. It pauses
    # the order's agents, which /bajas undoes, and deletes nothing. /bajas itself stays behind the login.
    "/api/bl/order/cancelled",
    # Pool restock by the host runner (fork-specific; hermes_cli/bl_site_ops.py). Both need an HMAC
    # keyed on BL_OPS_RUNNER_SECRET and refuse while it is unset; a result is accepted only for the
    # task Hermes handed out, at a pool-shaped address. Neither returns a secret.
    "/api/bl/ops/pending",
    "/api/bl/ops/result",
    # The Chat Assistant's knowledge for non-bl-site customers (fork-specific; hermes_cli/bl_knowledge),
    # read by the lead bot, which has no dashboard login. Read-only. It fails closed:
    # KnowledgeService.authenticate refuses every request unless ``client`` names an existing profile
    # (get_profile_dir, exact name) whose .env sets CHAT_KNOWLEDGE_TOKEN of the minimum length, and the
    # Bearer matches it (hmac.compare_digest on SHA-256 digests). The token, not this list, is the boundary.
    "/api/bl/knowledge",
    "/api/bl/knowledge/search",
    # The lead bot's per-customer registry (fork-specific; hermes_cli/bl_chat_registry.py). Read-only
    # GET. It fails closed: every request needs X-BL-Chat-Signature, an HMAC-SHA256 over
    # "<t>.GET./api/bl/chat/registry" keyed on BL_CHAT_REGISTRY_SECRET (>= 32 chars, else refused),
    # |now - t| <= 300 s, compared with hmac.compare_digest. It returns customer keys, so the HMAC,
    # not this list, is the boundary; if it ever accepts a write, remove its entry with it.
    "/api/bl/chat/registry",
    # How many conversations each chat had a day, reported by the same bot: the same HMAC over
    # "<t>.POST.<path>.<sha256 of the body>" (hermes_cli/bl_metrics/chats.py). It stores counts only
    # and answers nothing of them. Signature, body and size checks in test_bl_metrics_fork.py.
    "/api/bl/chat/stats",
    # The visits biglobster.top counts, reported by its web: the HMAC of the rental webhook
    # (hermes_cli/bl_metrics/visits.py). Stores counts only; checks in test_bl_metrics_fork.py.
    "/api/bl/visits",
})

# Substrings that must NEVER appear in any public path. These mark write /
# mutation / capability endpoints — the kind that let the miner inject config.
SENSITIVE_MARKERS: tuple[str, ...] = (
    "mcp", "tool", "secret", "token", "env", "exec", "shell",
    "write", "admin", "install", "upload",
)


def gate_decision(path: str) -> str:
    """'PUBLIC' if ``path`` bypasses the auth gate, else 'GATED'."""
    return "PUBLIC" if _path_is_public(path) else "GATED"


def audit_public_allowlist(paths: Iterable[str] = PUBLIC_API_PATHS) -> list[str]:
    """Return problems with the public allowlist (empty list == locked-down).

    Flags any path that is unexpected (not in EXPECTED_PUBLIC) or that contains
    a sensitive marker. Accepts an explicit ``paths`` set so the regression
    test can prove the tripwire fires on a bad allowlist.
    """
    problems: list[str] = []
    for path in paths:
        low = path.lower()
        if path not in EXPECTED_PUBLIC:
            problems.append(f"unexpected public path: {path}")
        hit = next((m for m in SENSITIVE_MARKERS if m in low), None)
        if hit:
            problems.append(f"sensitive marker '{hit}' in public path: {path}")
    return problems


def audit_summary(paths: Iterable[str] = PUBLIC_API_PATHS) -> str:
    """Summary used as eval-case output.

    Lists the allowlist it audited rather than only its verdict. The list is
    short, and printing it lets a reader (or a judge) confirm "minimal, nothing
    sensitive" from the output itself instead of trusting the word "OK" — an
    empty allowlist and a locked-down one rendered identically before.
    """
    paths = list(paths)
    problems = audit_public_allowlist(paths)
    if problems:
        return "FAIL: " + "; ".join(problems)
    if not paths:
        return ("OK: audited 0 public paths — the allowlist was empty, so this "
                "run demonstrates nothing about the live gate.")
    listed = ", ".join(sorted(paths))
    return (f"OK: audited {len(paths)} unauthenticated paths, 0 problems. Every "
            f"one is in the expected allowlist and none carries a sensitive "
            f"marker ({', '.join(SENSITIVE_MARKERS)}). Public paths: {listed}.")
