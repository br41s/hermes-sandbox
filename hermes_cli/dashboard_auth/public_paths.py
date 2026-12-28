"""Shared allowlist of ``/api/*`` paths that bypass dashboard auth. Imported by BOTH gates —
``web_server.auth_middleware`` (loopback / ``--insecure``) and
``dashboard_auth.middleware.gated_auth_middleware`` (OAuth cookie) — so the lists cannot drift
again (a drift once 401'd ``/api/status`` and broke the portal's cookie-less liveness probe).
Keep minimal: every entry must be safe for external uptime probes, the pre-login SPA, and anyone
who ``curl``s the hostname; otherwise gate it and bootstrap after login."""
from __future__ import annotations

PUBLIC_API_PATHS: frozenset[str] = frozenset({
    # Minimal process liveness probe for desktop/backend boot handshakes; avoids
    # gateway config, platform discovery, MCP setup and cold plugin imports.
    "/api/health",
    # Portal wildcard liveness probe (``docs/agent-dashboard-public-url-contract.md``,
    # NAS side): version, gateway state, session count, auth-gate shape. No secrets.
    "/api/status",
    # Read-only config-defaults / schema feeds for the SPA's Config page.
    "/api/config/defaults",
    "/api/config/schema",
    # Read-only model metadata — same shape as public provider catalogs.
    "/api/model/info",
    # Read-only theme + plugin manifests for the dashboard skin engine.
    "/api/dashboard/themes",
    "/api/dashboard/plugins",
    # External orchestrator endpoint (BigLobster COO → Hermes /api/delegate).
    # Bypasses the dashboard session/OAuth gate because it carries its own
    # authentication: the handler requires an ``x-hermes-secret`` header
    # matching ``HERMES_CALLBACK_SECRET`` (checked with hmac.compare_digest,
    # fails closed if unset — see ``_verify_delegate_secret`` in
    # ``fork_ext/web.py``). That header check — not this allowlist — is the
    # real security boundary; listed here so BOTH the session-token
    # middleware and the OAuth gate bypass it in lockstep.
    "/api/delegate",
    # Chronos managed-cron fire webhook (NAS -> agent). NOT cookie-gated: it
    # carries its own short-lived NAS-minted JWT (purpose=cron_fire), which the
    # handler verifies — the JWT, not this allowlist, is the security boundary.
    "/api/cron/fire",
    # fork: payment-confirmed rental provisioning (BigLobster Stripe side → Hermes).
    # NOT cookie-gated: HMAC-SHA256 over "<timestamp>.<raw body>" keyed on
    # BL_RENTAL_WEBHOOK_SECRET, verified by the handler — that, not this allowlist,
    # is the boundary. No secret configured → the route refuses every request.
    "/api/bl/rental/provision",
    # fork: the self-serve connect page for BigLobster rentals (hermes_cli/bl_connect). Customers
    # have no dashboard login. Nothing happens without a signed order link (HMAC keyed on
    # BL_RENTAL_WEBHOOK_SECRET, refused while it is unset), swapped for an HttpOnly session
    # cookie; forms carry a CSRF token, the WordPress return a per-session state, the OpenRouter
    # return PKCE. Those, not this allowlist, are the boundary.
    "/conectar",
    "/conectar/wp",
    "/conectar/openrouter",
    # fork: the customer's own domain for a Site Launch website (hermes_cli/bl_connect/domain.py).
    # NOT cookie-gated: every request carries the order's signed domain token (HMAC keyed on
    # BL_RENTAL_WEBHOOK_SECRET under its own prefix, so a connect link is not one; refused while it
    # is unset). It only records the domain the customer typed; the sweep, not this page, acts on it.
    "/conectar/dominio",
    # fork: the customer's own business rules for their Chat Assistant (hermes_cli/bl_connect/rules.py).
    # NOT cookie-gated: every request carries the order's signed rules token (HMAC keyed on
    # BL_RENTAL_WEBHOOK_SECRET under its own prefix, refused while it is unset). It only stores the
    # customer's own rules for their own assistant.
    "/conectar/reglas",
    # fork: a new panel password for a Site Launch website (hermes_cli/bl_connect/password.py). NOT
    # cookie-gated: every request carries a signed token (HMAC keyed on BL_RENTAL_WEBHOOK_SECRET,
    # refused while it is unset). The welcome e-mail's token can only e-mail a second, one-hour,
    # single-use token to the order's own address (never shown on the page, once every 10 minutes);
    # only that second token sets a password. Those, not this allowlist, are the boundary.
    "/conectar/contrasena",
    # fork: read-only Search Console access by signing in with Google (hermes_cli/bl_connect/google_access.py).
    # NOT cookie-gated: the start needs a signed link (HMAC keyed on BL_RENTAL_WEBHOOK_SECRET, refused while
    # it is unset); the return, a signed state bound to the PKCE verifier in the starting browser's HttpOnly
    # cookie. Those, not this allowlist, are the boundary.
    "/conectar/google",
    "/conectar/google/vuelta",
    # fork: a new order link for an expired one (hermes_cli/bl_connect/routes.py renew_link). NOT
    # cookie-gated: it acts only on a connect token this server signed (HMAC keyed on
    # BL_RENTAL_WEBHOOK_SECRET, refused while it is unset), re-signs it and e-mails it to the
    # order's own address, never to one in the request and never onto the page; once an hour per
    # order (notices.renewal_due). Those, not this allowlist, are the boundary.
    "/conectar/nuevo-enlace",
    # fork: the questionnaire's look previews (routes.style_preview). Static images, the same for
    # everyone, of a demo site; the page that shows them is the signed-link one above. Exact paths,
    # one per style (site_launch.SITE_STYLES, held equal by a test), never a prefix.
    "/conectar/estilo/calida.webp",
    "/conectar/estilo/editorial.webp",
    "/conectar/estilo/studio.webp",
    "/conectar/estilo/despacho.webp",
    "/conectar/estilo/clasico.webp",
    # fork: what happens to a paid order before /conectar ends (hermes_cli/bl_connect/notices.py).
    # NOT cookie-gated: the notice carries the order's own signed connect token (verified like the
    # page's link), the sweep an HMAC over "<timestamp>.<raw body>" keyed on
    # BL_RENTAL_WEBHOOK_SECRET. Those, not this allowlist, are the boundary; unset, both refuse.
    "/api/bl/order/notify",
    "/api/bl/order/sweep",
    # fork: a subscription ended (hermes_cli/bl_offboarding.py). NOT cookie-gated: HMAC over
    # "<timestamp>.<raw body>" keyed on BL_RENTAL_WEBHOOK_SECRET, 300 s window; unset, it refuses. It
    # switches the order's agents off, reversibly, and deletes nothing: that is /bajas, which must
    # NEVER be listed here.
    "/api/bl/order/cancelled",
    # fork: pool restock by the root-only host runner (hermes_cli/bl_site_ops.py). NOT cookie-gated:
    # HMAC over "<timestamp>.<raw body>" keyed on BL_OPS_RUNNER_SECRET (its own, not the webhook's),
    # verified by the handler; unset, both refuse. A report registers an instance only for the task
    # Hermes handed out, and only at a pool-shaped address.
    "/api/bl/ops/pending",
    "/api/bl/ops/result",
    # fork: the Chat Assistant's knowledge for non-bl-site customers (hermes_cli/bl_knowledge), read by
    # the lead bot, which has no dashboard login. NOT cookie-gated: each request carries the client's
    # own Bearer token (CHAT_KNOWLEDGE_TOKEN in that profile's .env, compared in constant time, refused
    # when unset or short). That, not this allowlist, is the boundary.
    "/api/bl/knowledge",
    "/api/bl/knowledge/search",
    # fork: the lead bot's per-customer registry (hermes_cli/bl_chat_registry.py), read by the bot,
    # which has no dashboard login. NOT cookie-gated: GET only, each request carries an HMAC over
    # "<t>.GET.<path>" keyed on BL_CHAT_REGISTRY_SECRET with a 300 s window (hmac.compare_digest);
    # unset or shorter than 32, every request is refused. That, not this allowlist, is the boundary.
    "/api/bl/chat/registry",
    # fork: how many conversations each chat had a day, reported by the same bot
    # (hermes_cli/bl_metrics/chats.py). NOT cookie-gated: same HMAC and window, over the body's
    # SHA-256 too. It only stores counts; the page that shows them is /control/metricas, which must
    # NEVER be listed here.
    "/api/bl/chat/stats",
    # fork: the visits biglobster.top counts (hermes_cli/bl_metrics/visits.py), reported by its web.
    # NOT cookie-gated: HMAC-SHA256 over "<timestamp>.<raw body>" keyed on BL_RENTAL_WEBHOOK_SECRET,
    # 300 s window; unset, every request is refused. It only stores counts and answers nothing of them.
    "/api/bl/visits",
})
