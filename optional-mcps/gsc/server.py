#!/usr/bin/env python3
"""First-party Google Search Console MCP server (read-only).

Why first-party and not a catalog/third-party GSC MCP: the BigLobster Google
identity was banned once for bot activity and only reinstated on appeal, so we
deliberately keep *all* code that touches that identity in-repo and auditable —
no external server, no OAuth-as-the-human-account. This server authenticates as
a dedicated **service account** with **read-only** scope
(``webmasters.readonly``) and only ever calls the sanctioned Search Analytics
API, which is metered and does not route through Google's anti-abuse systems.

Zero new dependencies: ``mcp`` ships via the ``[all]`` extra, and
``PyJWT[crypto]`` + ``requests`` are core deps. Service-account auth is the
standard JWT-bearer flow (sign assertion → exchange for an access token →
call the REST API), done by hand in ``gsc_client.py`` (beside this file, shared
with ``maintenance/search_console_watch.py``) to avoid google-api-python-client.

Credential delivery (see docker/cont-init.d/03-biglobster-config + config.yaml):
the service-account JSON is provided as an env var, base64-encoded
(``GSC_SERVICE_ACCOUNT_B64``, preferred — survives .env round-tripping without
quoting/newline hazards) or raw (``GSC_SERVICE_ACCOUNT_JSON``).
"""
import urllib.parse

from gsc_client import _request, _request_url

# URL Inspection lives on a different API surface (v1, not the v3 webmasters
# API Search Analytics uses). Google documents webmasters.readonly as
# sufficient for the inspect call — verify this still holds before trusting
# it if Google ever tightens scope requirements for this method.
_GSC_INSPECTION_BASE = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"


# mcp 2.0 removed `mcp.server.fastmcp`; `mcp.server.MCPServer` keeps the same
# `@server.tool()` / `run()` surface. The upstream v2026.9.24 merge moved the
# pin from 1.28.1 to 2.0.0, and the old import made this process exit before
# the handshake: Hermes logged "Connection closed", the gsc toolset resolved
# to zero tools, and cron preflight blocked every job that names it (the
# BigLobster Content Updater, 2026-09-30). The 1.x name stays as a fallback so
# a pin rollback cannot break it the other way.
try:
    from mcp.server import MCPServer
except ImportError:
    try:
        from mcp.server.fastmcp import FastMCP as MCPServer
    except ImportError as exc:  # pragma: no cover - surfaced at launch, not import-time in prod
        raise SystemExit(
            "The 'mcp' package is required. Install with: pip install 'hermes-agent[mcp]'"
        ) from exc

mcp = MCPServer("gsc")


@mcp.tool()
def gsc_list_sites() -> dict:
    """List the Search Console properties the service account can access.

    Use this to verify the credential and property grant are wired correctly
    before relying on the analytics tool.
    """
    return _request("GET", "/sites")


@mcp.tool()
def gsc_search_analytics(
    site_url: str,
    start_date: str,
    end_date: str,
    dimensions: list[str] | None = None,
    row_limit: int = 1000,
    search_type: str = "web",
) -> dict:
    """Query Search Console Search Analytics (clicks, impressions, CTR, position).

    Args:
        site_url: Property URL exactly as registered in GSC, e.g.
            "https://biglobster.top/" or a domain property "sc-domain:biglobster.top".
        start_date: Inclusive start date, "YYYY-MM-DD". GSC retains ~16 months;
            the SEO agent uses at most 90 days.
        end_date: Inclusive end date, "YYYY-MM-DD".
        dimensions: Any of "query", "page", "country", "device", "date",
            "searchAppearance". Defaults to ["query"].
        row_limit: Max rows (1–25000). Defaults to 1000.
        search_type: "web" (default), "image", "video", "news", or "discover".

    Returns the raw GSC response, including the "rows" array.
    """
    if dimensions is None:
        dimensions = ["query"]
    body = {
        "startDate": start_date,
        "endDate": end_date,
        "dimensions": dimensions,
        "rowLimit": row_limit,
        "type": search_type,
    }
    encoded_site = urllib.parse.quote(site_url, safe="")
    return _request("POST", f"/sites/{encoded_site}/searchAnalytics/query", body)


@mcp.tool()
def gsc_inspect_url(inspection_url: str, site_url: str) -> dict:
    """Ask Google for a single URL's live indexing status (URL Inspection API).

    Use this ONLY as a confidence booster on a handful of high-value 404
    candidates already found by other means (e.g. a URL with historical clicks
    in gsc_search_analytics that a live HTTP check now confirms is dead) — this
    is a per-URL, quota-limited call (Google has documented a low daily cap per
    property; re-verify the current number against Google's docs rather than
    assuming), not a bulk index-coverage export. Google never shipped a bulk
    "Coverage report" API, so this and gsc_search_analytics's historical page
    list are the only two signals available; do not call this in a loop over
    every URL on the site.

    Args:
        inspection_url: The exact URL to inspect, e.g. "https://biglobster.top/es/blog/old-slug".
        site_url: The verified property, e.g. "sc-domain:biglobster.top".

    Returns the raw `inspectionResult` (includes `indexStatusResult.verdict`,
    `.coverageState`, `.lastCrawlTime`). A 429 here means the daily quota is
    exhausted — treat that as "skip inspection for this run", never as a
    reason to abort the run: detection must not depend on this call succeeding.
    """
    return _request_url(
        "POST",
        _GSC_INSPECTION_BASE,
        {"inspectionUrl": inspection_url, "siteUrl": site_url},
    )


if __name__ == "__main__":
    mcp.run()
