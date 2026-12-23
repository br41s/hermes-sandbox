"""The customer's phone receptionist, made inside Dograh (run by ``ops/sites-runner.py``).

The runner pipes this file into ``docker exec -i voz-api-1 sh -c "cd /app && python -"`` with
``__PAYLOAD__`` replaced by the task (base64 JSON), so the customer's OpenRouter key and the
receptionist's webhook secret travel on stdin only: never in argv, a file or a log. It works through
Dograh's own ``db_client``, as the hand-made flow 6 «Prueba OpenRouter (Shoroban)» was (E0 of
``tasks/fase-e-autoservicio-plan.md``), and prints one line, ``RESULT {json}``, with ids only.

``create_flow``: from the template flow (``template_id``), the order's own copy of everything the
template points at, each found by its name (``… <order_id>``) and made when missing, so a retry
changes nothing that is already right:

- a Bearer credential holding the receptionist's ``voice_webhook_secret`` (the lead bot tells
  customers apart by it: the template's credential and tools are never reused);
- a provider connection, provider ``openai``, with the customer's OpenRouter key (``sk-or-``: Dograh
  sends a model id with «/» to OpenRouter's realtime API, ``voz/dograh/voz_openrouter.py``);
- a copy of each tool of the template's nodes, on that credential;
- the flow, published: the template's nodes with those ids, ``__EMPRESA__`` replaced by the company
  name, the call-ended webhook on, and the realtime override (``MODEL``, voice ``Kore``, the order's
  language) on that connection.

``set_number``: the customer's SIP user (``address``, made by E3's ``/opt/voz/sip_clientes.py`` on
the host) on the telephony configuration, routed to the order's flow; Dograh stores it as a
``sip_extension``. A customer's line is never their public digits: Asterisk trusts Twilio by IP, so
digits would let any Twilio account reach the flow. A SIP user Dograh already routes to another flow
is refused (``number_taken``). ``check_test``: how many phone calls (``ari``,
inbound, 10 s or more) the flow answered since ``since``.

``switch_flow`` stops routing calls to a customer's flow, or routes them again (a customer who
cancelled, ``hermes_cli/bl_offboarding.py``). ``delete_flow`` removes what the customer and their
callers left: the line, the recordings and transcripts, the contents of every call, the customer's
OpenRouter key and the webhook secret, their tools and the flow's text. The rows stay, emptied, as
``voz/olvido/olvidar.py`` does, so Dograh's foreign keys hold. Both refuse a flow whose name does not
end in ``(<order_id>)``: the template and BigLobster's own flow never do.

Errors name the step and the exception's class only: a database error can quote the values sent.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import re
from datetime import UTC, datetime

MODEL = "google/gemini-3.8-live"
VOICE = "Kore"
COMPANY_TOKEN = "__EMPRESA__"
MIN_TEST_SECONDS = 10
SIP_USER_RE = re.compile(r"^ali[a-z0-9]{8,40}$")  # sip_clientes.py: «ali» and 12 (Twilio) or 24 (Zadarma)
ORDER_RE = re.compile(r"^[A-Za-z0-9_-]{4,100}$")
_CREDENTIAL_KEYS = ("credential_uuid", "pre_call_fetch_credential_uuid")


class Refused(Exception):
    """A refusal whose text is safe to report (it quotes no secret)."""


def _names(order_id: str) -> dict:
    return {"credential": f"voz {order_id}", "connection": f"OpenRouter {order_id}", "suffix": f"({order_id})"}


def _replace_company(value, company: str):
    if isinstance(value, str):
        return value.replace(COMPANY_TOKEN, company)
    if isinstance(value, list):
        return [_replace_company(v, company) for v in value]
    if isinstance(value, dict):
        return {k: _replace_company(v, company) for k, v in value.items()}
    return value


def build_definition(template_json: dict, tool_map: dict, credential_uuid: str, company: str) -> dict:
    """The template's nodes for this customer: its tools, its credential, its name, the webhook on."""
    out = _replace_company(copy.deepcopy(template_json), company)
    for node in out.get("nodes") or []:
        data = node.get("data") or {}
        if data.get("tool_uuids"):
            missing = [u for u in data["tool_uuids"] if u not in tool_map]
            if missing:
                raise Refused(f"template tool {missing[0]} was not copied")
            data["tool_uuids"] = [tool_map[u] for u in data["tool_uuids"]]
        for key in _CREDENTIAL_KEYS:
            if data.get(key):
                data[key] = credential_uuid
        if node.get("type") == "webhook":
            data["enabled"] = True  # notes go to BigLobster until the test call (voiceLive false)
    return out


def build_configurations(template_configs: dict, connection_uuid: str, lang: str, company: str) -> dict:
    configs = _replace_company(copy.deepcopy(template_configs or {}), company)
    configs["model_configuration_override"] = {"mode": "realtime", "realtime": {
        "settings": {"model": MODEL, "voice": VOICE, "language": "en" if lang == "en" else "es"},
        "provider_connection_uuid": connection_uuid}}
    return configs


async def _credential(db, org: int, user: int, name: str, secret: str, company: str) -> str:
    for cred in await db.get_credentials_for_organization(org):
        if cred.name == name:
            if (cred.credential_data or {}).get("token") != secret:
                await db.update_credential(cred.credential_uuid, org, credential_data={"token": secret})
            return cred.credential_uuid
    made = await db.create_credential(org, user, name, "bearer_token", {"token": secret},
                                      description=f"Recepcionista de {company}")
    return made.credential_uuid


async def _connection(db, org: int, name: str, key: str) -> str:
    for conn in await db.list_provider_connections(org):
        if conn.name == name:
            if (conn.credentials or {}).get("api_key") != key:
                await db.update_provider_connection(org, conn.uuid, changes={"credentials": {"api_key": key}})
            return conn.uuid
    made = await db.create_provider_connection(org, name=name, provider="openai", credentials={"api_key": key},
                                               connection_settings={})
    return made.uuid


async def _tools(db, org: int, user: int, template_uuids: list, credential_uuid: str, company: str) -> dict:
    """``{template tool uuid: this customer's copy}``; a copy is the tool of that name on this credential."""
    existing = await db.get_tools_for_organization(org, status="active")
    out = {}
    for uuid in dict.fromkeys(template_uuids):
        tool = await db.get_tool_by_uuid(uuid, org)
        if tool is None:
            raise Refused(f"template tool {uuid} not found")
        definition = _replace_company(copy.deepcopy(tool.definition), company)
        definition.setdefault("config", {})["credential_uuid"] = credential_uuid
        description = _replace_company(tool.description or "", company)
        mine = next((t for t in existing if t.name == tool.name and t.tool_uuid not in template_uuids
                     and ((t.definition or {}).get("config") or {}).get("credential_uuid") == credential_uuid), None)
        if mine is None:
            mine = await db.create_tool(org, user, tool.name, definition, category=tool.category,
                                        description=description, icon=tool.icon, icon_color=tool.icon_color)
        elif mine.definition != definition or mine.description != description:
            await db.update_tool(mine.tool_uuid, org, definition=definition, description=description)
        out[uuid] = mine.tool_uuid
    return out


async def create_flow(db, p: dict) -> dict:
    order_id, company = p["order_id"], p["company_name"]
    if not str(p.get("openrouter_key") or "").startswith("sk-or-"):
        raise Refused("the OpenRouter key does not start with sk-or-")
    template = await db.get_workflow_by_id(int(p["template_id"]))
    if template is None or template.status != "active" or not template.released_definition_id:
        raise Refused(f"template flow {p['template_id']} is missing, archived or unpublished")
    org, user = template.organization_id, template.user_id
    released = await db.get_workflow_definition(template.id, template.released_definition_id, org)
    names = _names(order_id)
    credential = await _credential(db, org, user, names["credential"], p["voice_webhook_secret"], company)
    connection = await _connection(db, org, names["connection"], p["openrouter_key"])
    tool_uuids = [u for n in released.workflow_json.get("nodes") or [] for u in (n.get("data") or {}).get("tool_uuids") or []]
    tool_map = await _tools(db, org, user, tool_uuids, credential, company)
    definition = build_definition(released.workflow_json, tool_map, credential, company)
    configs = build_configurations(released.workflow_configurations, connection, p.get("lang", "es"), company)
    name = f"Recepción {company} {names['suffix']}"
    flow = next((w for w in await db.get_all_workflows(organization_id=org)
                 if w.name.endswith(names["suffix"]) and w.status == "active"), None)
    if flow is None:
        flow = await db.create_workflow(name, definition, user, org)
    await db.update_workflow(flow.id, name, definition, None, configs, organization_id=org)
    await db.publish_workflow_draft(flow.id, version_name="alta", change_description="BigLobster connect page")
    return {"workflow_id": flow.id}


async def set_number(db, p: dict) -> dict:
    """The customer's SIP user (E3's ``sip_clientes.py``) routed to their flow: Asterisk hands the
    call over with that user as the extension, never with the customer's public digits."""
    address = str(p.get("address") or "")
    if not SIP_USER_RE.match(address):
        raise Refused("not a SIP user from sip_clientes.py")
    flow = await db.get_workflow_by_id(int(p["workflow_id"]))
    if flow is None or flow.status != "active":
        raise Refused(f"flow {p['workflow_id']} is missing or archived")
    org = flow.organization_id
    for config in await db.list_telephony_configurations(org):
        for number in await db.list_phone_numbers_for_config(config.id):
            if str(number.address).lower() != address:
                continue
            if number.inbound_workflow_id != flow.id:
                raise Refused("number_taken: Dograh routes this SIP user to another flow")
            if not number.is_active:
                await db.update_phone_number(number.id, config.id, is_active=True)
            return {"phone_number_id": number.id}
    made = await db.create_phone_number(org, int(p["telephony_config_id"]), address,
                                        label=str(p.get("label") or "")[:80], inbound_workflow_id=flow.id)
    return {"phone_number_id": made.id}


async def check_test(db, p: dict) -> dict:
    flow = await db.get_workflow_by_id(int(p["workflow_id"]))
    if flow is None:
        raise Refused(f"flow {p['workflow_id']} is missing")
    since = datetime.fromtimestamp(int(p["since"]), UTC)
    runs, _total = await db.get_workflow_runs_by_workflow_id(flow.id, organization_id=flow.organization_id, limit=50)
    calls = sum(1 for r in runs if r.mode == "ari" and str(getattr(r.call_type, "value", r.call_type)) == "inbound"
                and r.created_at >= since
                and float((r.usage_info or {}).get("call_duration_seconds") or 0) >= MIN_TEST_SECONDS)
    return {"calls": calls}


async def _order_flow(db, p: dict):
    """The order's own flow; ``Refused`` for any other."""
    order_id = str(p.get("order_id") or "")
    flow = await db.get_workflow_by_id(int(p["workflow_id"]))
    if flow is None:
        raise Refused(f"flow {p['workflow_id']} is missing")
    if not ORDER_RE.match(order_id) or not str(flow.name).endswith(_names(order_id)["suffix"]):
        raise Refused(f"flow {p['workflow_id']} is not this order's")
    return flow


async def switch_flow(db, p: dict) -> dict:
    """Dograh routes only active numbers, so an inactive one leaves the call unanswered."""
    flow, active, changed = await _order_flow(db, p), p.get("active") is True, 0
    for config in await db.list_telephony_configurations(flow.organization_id):
        for number in await db.list_phone_numbers_for_config(config.id):
            if number.inbound_workflow_id == flow.id and bool(number.is_active) != active:
                await db.update_phone_number(number.id, config.id, is_active=active)
                changed += 1
    return {"numbers": changed}


SQL_DROP_NUMBERS = "DELETE FROM telephony_phone_numbers WHERE inbound_workflow_id = :flow"
SQL_RUNS = """
SELECT id, recording_url, transcript_url,
       (is_completed IS NOT TRUE
        AND (created_at IS NULL OR created_at > now() - interval '2 hours')) AS open
FROM workflow_runs WHERE workflow_id = :flow
"""
# In this order, in one transaction. The tools are found by the credential, so they go before it.
SQL_EMPTY = (
    """UPDATE workflow_runs
       SET logs = '{}', annotations = '{}', gathered_context = '{}', extra = '{}', name = 'olvidado',
           initial_context = '{"caller_number": "olvidado"}', recording_url = NULL, transcript_url = NULL,
           public_access_token = NULL, model_configuration_overrides = NULL, model_configuration_snapshot = NULL
       WHERE workflow_id = :flow""",
    """UPDATE webhook_deliveries SET payload = '{}', custom_headers = NULL, last_error = NULL
       WHERE workflow_run_id IN (SELECT id FROM workflow_runs WHERE workflow_id = :flow)""",
    """DELETE FROM workflow_run_text_sessions
       WHERE workflow_run_id IN (SELECT id FROM workflow_runs WHERE workflow_id = :flow)""",
    """UPDATE tools SET status = 'archived', definition = '{}', description = NULL
       WHERE organization_id = :org AND definition->'config'->>'credential_uuid' IN (
         SELECT credential_uuid FROM external_credentials WHERE organization_id = :org AND name = :credential)""",
    """UPDATE external_credentials SET credential_data = '{}', description = NULL, is_active = false
       WHERE organization_id = :org AND name = :credential""",
    """UPDATE provider_connections SET credentials = '{}', is_active = false
       WHERE organization_id = :org AND name = :connection""",
    """UPDATE workflow_definitions
       SET workflow_json = '{"nodes": [], "edges": []}', workflow_configurations = '{}',
           template_context_variables = '{}', extra_metadata = '{}'
       WHERE workflow_id = :flow""",
    """UPDATE workflows
       SET status = 'archived', name = :gone, workflow_definition = '{"nodes": [], "edges": []}',
           workflow_configurations = '{}', template_context_variables = '{}', call_disposition_codes = '{}'
       WHERE id = :flow""",
)


async def _sql(db, statements, params: dict) -> list[dict]:
    """Run ``statements`` in one transaction; the rows of the last one, when it returns any."""
    from sqlalchemy import text

    async with db.engine.begin() as connection:
        for statement in statements:
            query = text(statement)
            result = await connection.execute(query, {k: v for k, v in params.items() if k in query.compile().params})
    return [dict(row._mapping) for row in result] if result.returns_rows else []


def _remove_objects(keys: list) -> None:
    from api.services.storage import get_storage_for_backend

    store = get_storage_for_backend("minio")
    for key in keys:
        store.client.remove_object(store.bucket_name, key)  # an object already gone is no error


async def delete_flow(db, p: dict) -> dict:
    """The line first, so no call can start; then, with none open, the recordings before the rows
    that name them: a retry after a failure still knows which objects are left."""
    flow = await _order_flow(db, p)
    await _sql(db, [SQL_DROP_NUMBERS], {"flow": flow.id})
    runs = await _sql(db, [SQL_RUNS], {"flow": flow.id})
    if any(run["open"] is not False for run in runs):
        raise Refused("a call is still open: Dograh would write its data afterwards")
    keys = [key for run in runs for key in (run["recording_url"], run["transcript_url"]) if key]
    await asyncio.to_thread(_remove_objects, keys)
    names = _names(p["order_id"])
    await _sql(db, SQL_EMPTY, {"flow": flow.id, "org": flow.organization_id, "credential": names["credential"],
                               "connection": names["connection"], "gone": f"Baja {names['suffix']}"})
    return {"calls": len(runs), "files": len(keys)}


ACTIONS = {"create_flow": create_flow, "set_number": set_number, "check_test": check_test,
           "switch_flow": switch_flow, "delete_flow": delete_flow}


async def run(db, payload: dict) -> dict:
    action = ACTIONS.get(payload.get("action"))
    if action is None:
        return {"ok": False, "error": f"unknown action {payload.get('action')!r}"}
    try:
        return {"ok": True, **await action(db, payload)}
    except Refused as exc:
        return {"ok": False, "error": str(exc)[:200], "untouched": str(exc).startswith("number_taken")}
    except Exception as exc:  # health: allow BLE001 -- the class only: a database error can quote the secrets sent
        return {"ok": False, "error": f"{payload.get('action')} failed in Dograh ({type(exc).__name__})"}


if __name__ == "__main__":
    from api.db import db_client

    _payload = json.loads(base64.b64decode("__PAYLOAD__"))
    print("RESULT " + json.dumps(asyncio.run(run(db_client, _payload))), flush=True)
