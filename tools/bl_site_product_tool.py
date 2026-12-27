"""Write product sheets on a bl-site-package client site.

The client's catalogue comes from a distributor feed (Liderpapel), and the feed
supplies a rich description for only part of it — on Shoroban, 11,274 of 14,487
products. The rest render as a name, a price and a button. This tool is how the
rented agent writes the ones the distributor never wrote, and how it improves
the ones it wrote badly.

What comes back from ``next_product`` is the *feed's own* data for that product:
its specifications, barcode, manufacturer reference, documents and images. That
is the material a sheet is written from, and — unless the operator's prompt says
otherwise — the only material. It is licensed data from the client's own
supplier about the exact article they sell, which is a far stronger footing than
anything found by searching for a product name.

The site owns every fact. This tool submits a title and a body; the barcode, the
manufacturer reference and the fingerprint that detects the distributor changing
something underneath a published sheet are all stamped server-side and cannot be
supplied here. A wrong identifier is worse than none, and an agent has no
business asserting a barcode the feed already knows.

Publishing is gated by the site, not by this tool or by the model: a sheet needs
a title, a body and specifications in the feed before it can go live. A refusal
comes back with its reasons attached, which are meant to be acted on rather than
worked around.

Credentials resolve from the profile this runs under, through
``bl_site_publish_tool``'s helpers rather than a second copy, so a client's site
can never be resolved two different ways.
"""

from __future__ import annotations

import contextvars
import json
import logging
from pathlib import Path
from typing import Optional

import urllib.error
import urllib.parse
import urllib.request

from hermes_constants import get_hermes_home
from hermes_time import now as hermes_now
from tools import stray_script
from tools.bl_site_client import request_json
from tools.site_adapters import platform_refusal
from tools.bl_site_publish_tool import _get_jwt, _get_site_credentials

logger = logging.getLogger(__name__)

# The products Google already shows, most seen first: left in the profile home every Monday
# by ``maintenance/search_console_watch.py``, which holds the key this rental must not see.
PRODUCTS_FILE = "google_products.json"
PRIORITY_BATCH = 200  # the site's own limit for its priority list
# site -> the day it refused the list. Not asked again until tomorrow: an older site answers
# 404, and a run of those is what makes a client's firewall block our IP.
_no_priority: dict[str, str] = {}

# True only while the registry is dispatching a real tool call.
#
# A cron agent handed a repetitive workflow will try to automate it: one run
# wrote /opt/data/product_batch.py and drove these functions from Python.
# terminal refused the heredoc and execute_code refused outright, but running a
# file the agent had just written was not covered, so a whole batch went
# through in one call — no per-product judgement, no research, no verification.
# The agent had turned itself into a for-loop.
#
# Saying "do not script this" in the prompt only moved the attempt, so the
# boundary enforces it. There is deliberately no environment-variable escape:
# an agent with a shell can set one.
_AS_TOOL = contextvars.ContextVar("bl_site_product_as_tool", default=False)


def _tool_call(fn, args):
    """Run a handler with the tool-call flag set, and always clear it."""
    token = _AS_TOOL.set(True)
    try:
        return fn(args)
    finally:
        _AS_TOOL.reset(token)


def _refuse_if_scripted():
    """An error string when reached from a script, None when reached as a tool."""
    if _AS_TOOL.get():
        return None
    from tools.registry import tool_error

    return tool_error(
        "Esta herramienta solo funciona llamándola directamente, no desde un script "
        "ni desde terminal/execute_code. El trabajo se hace producto a producto: "
        "llama a la herramienta una vez por cada paso."
    )


REQUEST_TIMEOUT = 30


def _request(method: str, url: str, token: str, body: Optional[dict] = None) -> dict:
    # 422 is the publishing gate refusing, and its body lists exactly what
    # is missing. Passed through verbatim: it is instructions, not noise.
    return request_json(
        method, url, token=token, body=body, timeout=REQUEST_TIMEOUT,
        refusal_prefix="La ficha no cumple los requisitos para publicarse: ",
    )


def _google_products() -> list[str]:
    try:
        data = json.loads((Path(get_hermes_home()) / PRODUCTS_FILE).read_text(encoding="utf-8-sig"))
        return [sku for sku in data["skus"] if isinstance(sku, str)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _put_priority(base: str, token: str, skus: list[str]) -> int:
    """Save the site's priority list; returns how many of its products still wait for a sheet.

    The site refuses the whole list over one product it does not know, and names it. Google
    remembers products the catalogue has dropped, so those are left out and it is sent again.
    """
    def put(batch: list[str]) -> int:
        answer = request_json("PUT", f"{base}/priority", token=token, body={"skus": batch},
                              timeout=REQUEST_TIMEOUT, raw_errors=True)
        return int(answer.get("waiting") or 0)

    try:
        return put(skus)
    except RuntimeError as error:
        try:
            unknown = set(json.loads(str(error).split(": ", 1)[1])["unknown"])
        except (IndexError, ValueError, KeyError, TypeError):
            raise error from None
        return put([sku for sku in skus if sku not in unknown])


def _google_first(site_url: str, base: str, token: str) -> None:
    """Put the products Google shows at the head of the site's queue.

    The first batch with a sheet still to write is the one that stays; when none is left
    the queue goes back to its own order by itself. Never the reason a sheet is not written.
    """
    skus = _google_products()
    today = hermes_now().date().isoformat()
    if not skus or _no_priority.get(site_url) == today:
        return
    try:
        for start in range(0, len(skus), PRIORITY_BATCH):
            if _put_priority(base, token, skus[start:start + PRIORITY_BATCH]):
                return
    except (RuntimeError, OSError, ValueError) as error:  # URLError is an OSError
        _no_priority[site_url] = today
        logger.warning("bl_site_product: priority list not saved: %s", str(error)[:200])


def bl_site_product(
    action: str,
    sku: Optional[str] = None,
    display_name: Optional[str] = None,
    description_md: Optional[str] = None,
    evidence: Optional[list] = None,
    publish: Optional[bool] = None,
    reason: Optional[str] = None,
) -> str:
    from tools.registry import tool_error

    scripted = _refuse_if_scripted()
    if scripted:
        return scripted

    unsupported = platform_refusal("bl_site_product")
    if unsupported:
        return tool_error(unsupported)

    site_url, password = _get_site_credentials()
    if not site_url or not password:
        return tool_error(
            "Este perfil no tiene BL_SITE_URL y BL_SITE_PANEL_PASSWORD configurados."
        )

    try:
        token = _get_jwt(site_url, password)
        base = f"{site_url}/api/product-content"

        if action == "next_product":
            # One product, with everything needed to write its sheet already
            # attached. Handing back a list invited the agent to treat the run
            # as a loop to automate; handing back a single product with no
            # count of what follows leaves nothing to iterate over.
            _google_first(site_url, base, token)
            queue = _request("GET", f"{base}/queue?limit=1", token)
            pending = queue.get("pending") or []
            review = queue.get("review") or []
            head = pending[0] if pending else (review[0] if review else None)
            if not head:
                return json.dumps(
                    {
                        "product": None,
                        "done": True,
                        "message": "No queda ningún producto pendiente ahora mismo.",
                        "totals": queue.get("totals"),
                    },
                    ensure_ascii=False,
                )
            kind = "pending" if pending else "review"
            facts = _request(
                "GET", f"{base}/{urllib.parse.quote(str(head['sku']))}", token
            )
            return json.dumps(
                {
                    "kind": kind,
                    "sku": head["sku"],
                    **facts,
                    "totals": queue.get("totals"),
                    "next_step": (
                        "Investiga y escribe la ficha de ESTE producto. Cuando la "
                        "hayas guardado con write_sheet, vuelve a llamar a "
                        "next_product para recibir el siguiente."
                    ),
                },
                ensure_ascii=False,
            )

        if action == "get_sheet":
            if not sku:
                return tool_error("get_sheet requiere 'sku'.")
            result = _request("GET", f"{base}/{urllib.parse.quote(str(sku))}", token)
            return json.dumps(result, ensure_ascii=False)

        if action == "write_sheet":
            if not sku:
                return tool_error("write_sheet requiere 'sku'.")
            if not display_name and not description_md:
                return tool_error(
                    "write_sheet requiere al menos 'display_name' o 'description_md'."
                )
            text = f"{display_name or ''}\n{description_md or ''}"
            if stray_script.passages(text):
                # A name the feed itself writes that way is the product's, not a slip.
                facts = _request("GET", f"{base}/{urllib.parse.quote(str(sku))}", token)
                found = stray_script.passages(text, json.dumps(facts, ensure_ascii=False))
                if found:
                    return tool_error(f"write_sheet refused: {stray_script.refusal(found)}")
            # Send only what this call actually means to change. The site
            # treats an absent field as "leave alone" and a present-but-empty
            # one as "clear", so passing None for a field the caller never
            # mentioned would ask it to erase that field.
            body = {
                # Draft unless told otherwise. A half-written sheet that reaches
                # a visitor is worse than one that stays unwritten.
                "status": "owned" if publish else "enriched",
            }
            if display_name is not None:
                body["display_name"] = display_name
            if description_md is not None:
                body["description_md"] = description_md
            if evidence is not None:
                body["evidence"] = evidence
            result = _request(
                "PUT", f"{base}/{urllib.parse.quote(str(sku))}", token, body
            )
            return json.dumps(
                {
                    "success": True,
                    "sku": sku,
                    "status": result.get("status"),
                    "display_name": result.get("display_name"),
                },
                ensure_ascii=False,
            )

        if action == "skip_sheet":
            if not sku:
                return tool_error("skip_sheet requiere 'sku'.")
            if not reason:
                return tool_error(
                    "skip_sheet requiere 'reason' — qué falta para poder escribirla."
                )
            result = _request(
                "PUT",
                f"{base}/{urllib.parse.quote(str(sku))}",
                token,
                {"status": "skipped", "skip_reason": reason},
            )
            return json.dumps(
                {"success": True, "sku": sku, "status": result.get("status")},
                ensure_ascii=False,
            )

        return tool_error(
            f"Acción desconocida '{action}'. Usa 'next_product', 'get_sheet', "
            "'write_sheet' o 'skip_sheet'."
        )
    except RuntimeError as e:
        return tool_error(str(e))


BL_SITE_PRODUCT_SCHEMA = {
    "name": "bl_site_product",
    "description": (
        "Write and publish product sheets on this profile's bl-site-package client site. "
        "Use action='next_product' to be handed the single product to work on now, with "
        "everything known about it already attached: the distributor's specifications, barcode, "
        "manufacturer reference, documents and images. That is the material the sheet is written "
        "from. It returns an in-stock product whose sheet nobody has written yet, those Google "
        "already shows first and then the most valuable, "
        "or failing that a published sheet whose feed data has since changed. Finish that one "
        "product, then call next_product again for the following one — the tool hands out work "
        "one product at a time, on purpose, because each sheet needs its own research and its "
        "own judgement. "
        "Use action='get_sheet' with 'sku' only to re-read a product you already have. "
        "Use action='write_sheet' with 'sku', 'display_name' and 'description_md' to save the "
        "sheet. It saves as a draft that visitors never see; pass publish=true to put it live. "
        "The site refuses to publish a sheet that lacks a title, a body, or specifications in "
        "the feed, and says which of those is missing — fix it and call again rather than "
        "publishing something thin. "
        "Use action='skip_sheet' with 'sku' and 'reason' when a product genuinely has nothing "
        "to write a sheet from — the feed knows a brand and nothing else. That is the correct "
        "outcome for such a product, and recording it is what keeps it from being handed out "
        "again tomorrow; it returns to the queue by itself if the distributor ever supplies "
        "more. Never pad a sheet with invented detail to avoid skipping. "
        "The barcode, the manufacturer reference and the change-detection fingerprint are "
        "recorded by the site itself and cannot be passed here. "
        "Only ever touches the one site configured for this profile (BL_SITE_URL) — never "
        "another client's."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["next_product", "get_sheet", "write_sheet", "skip_sheet"],
                "description": "Which operation to perform.",
            },
            "sku": {
                "type": "string",
                "description": (
                    "Product code, as returned by next_product. Required for get_sheet and "
                    "write_sheet."
                ),
            },
            "display_name": {
                "type": "string",
                "description": (
                    "The product title to show, replacing the distributor's. Distributor titles "
                    "are warehouse labels — no capitalisation, no part number, e.g. 'Ink-jet hp "
                    "quietjet/plus think jet/plus negro plain inkjet'. Write what a buyer would "
                    "search for. Never invent a model or capacity the feed does not state. "
                    "Changing it never changes the product's URL."
                ),
            },
            "description_md": {
                "type": "string",
                "description": (
                    "The sheet body, in Markdown. Ground every factual claim in what get_sheet "
                    "returned for this product — never in memory of the brand, and never in a "
                    "similar product. If the feed does not state a figure, leave it out."
                ),
            },
            "evidence": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional http(s) URLs used as sources beyond the feed, recorded so a claim "
                    "can be traced back later. Omit when the sheet is written from feed data alone."
                ),
            },
            "publish": {
                "type": "boolean",
                "description": (
                    "True to put the sheet live. Omit or false to save a draft. Only publish a "
                    "sheet you would be happy for a customer to read."
                ),
            },
            "reason": {
                "type": "string",
                "description": (
                    "skip_sheet only: what is missing, in one line — e.g. 'el feed solo trae la "
                    "marca, sin características'. Recorded so the gap is visible rather than "
                    "silently retried."
                ),
            },
        },
        "required": ["action"],
    },
}

def register(ctx) -> None:
    """Add this tool to Hermes. Called by the bundled `bl_site` plugin (plugins/bl_site/)."""
    ctx.register_tool(
        name="bl_site_product",
        toolset="bl_site_product",
        schema=BL_SITE_PRODUCT_SCHEMA,
        handler=lambda args, **kw: _tool_call(
            lambda a: bl_site_product(
                action=a.get("action", ""),
                sku=a.get("sku"),
                display_name=a.get("display_name"),
                description_md=a.get("description_md"),
                evidence=a.get("evidence"),
                publish=a.get("publish"),
                reason=a.get("reason"),
            ),
            args,
        ),
    )
