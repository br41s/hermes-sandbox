"""``/api/bl/knowledge`` and its search (fork-owned).

Public on the dashboard host (``dashboard_auth/public_paths.py``): the lead bot has no
dashboard login. The per-client Bearer token (``service.KnowledgeService.authenticate``) is
the boundary. The client is a query parameter, not a path segment, because the public-path
allowlist matches exact paths only. Answers are never cached by a proxy (``private,
no-cache``) and carry an ``ETag`` over the content; ``If-None-Match`` gets a 304.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from hermes_cli.bl_knowledge.service import KnowledgeService, SiteUnavailable, Unauthorized
from tools.site_adapters.knowledge.contract import MAX_SEARCH, KnowledgeUnavailable

router = APIRouter()
service = KnowledgeService()

_HEADERS = {"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"}
_MAX_QUERY = 300


def _bearer(request: Request) -> str:
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=_HEADERS)


async def _answer(request: Request, build) -> Response:
    client = request.query_params.get("client", "")
    try:
        authed = await asyncio.to_thread(service.authenticate, client, _bearer(request))
        return await build(authed)
    except Unauthorized:
        return _error(401, "unauthorized")
    except KnowledgeUnavailable as error:
        return _error(409, error.code)
    except SiteUnavailable:
        return _error(502, "site_unreachable")


@router.get("/api/bl/knowledge")
async def get_knowledge(request: Request) -> Response:
    async def build(client):
        payload = await asyncio.to_thread(service.knowledge, client)
        headers = {**_HEADERS, "ETag": payload["etag"]}
        if request.headers.get("if-none-match", "") == payload["etag"]:
            return Response(status_code=304, headers=headers)
        return JSONResponse(payload, headers=headers)

    return await _answer(request, build)


@router.get("/api/bl/knowledge/search")
async def search_knowledge(request: Request) -> Response:
    query = " ".join((request.query_params.get("q") or "").split())[:_MAX_QUERY]
    raw_limit = request.query_params.get("limit") or "8"
    limit = max(1, min(int(raw_limit), MAX_SEARCH)) if raw_limit.isdigit() else 8

    async def build(client):
        found = await asyncio.to_thread(service.search, client, query, limit)
        return JSONResponse(found, headers=_HEADERS)

    return await _answer(request, build)
