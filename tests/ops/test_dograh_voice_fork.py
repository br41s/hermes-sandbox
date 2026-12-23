"""``ops/dograh_voice.py`` against an in-memory stand-in for Dograh's ``db_client``.

The module runs inside Dograh's container; here it gets a fake async ``db`` that implements only what
it calls, so the test pins what it creates, what a second run leaves alone and what an error says.
"""
import asyncio
import copy
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

SPEC = importlib.util.spec_from_file_location("dograh_voice", Path(__file__).parents[2] / "ops" / "dograh_voice.py")
dv = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dv)

ORG, USER, TEMPLATE = 10, 20, 1
KEY = "sk-or-v1-customer-key"
SECRET = "S" * 40
TEMPLATE_NODES = {"nodes": [
    {"type": "agent", "data": {"prompt": "Eres la recepcionista de __EMPRESA__", "tool_uuids": ["tt1", "tt1"],
                               "credential_uuid": "template-cred"}},
    {"type": "webhook", "data": {"enabled": False, "pre_call_fetch_credential_uuid": "template-cred"}}]}
TEMPLATE_CONFIGS = {"other": "kept", "greeting": "Hola, soy de __EMPRESA__"}


class FakeDb:
    """Only the methods ``dograh_voice`` calls, with the shapes it reads."""

    def __init__(self):
        self.ids = iter(range(100, 10_000))
        self.credentials = [NS(name="template", credential_uuid="template-cred", credential_data={"token": "tpl"})]
        self.connections = []
        self.tools = [NS(tool_uuid="tt1", name="take_order", category="http", icon="i", icon_color="c",
                         description="Pedido de __EMPRESA__", status="active",
                         definition={"config": {"url": "https://x.example", "credential_uuid": "template-cred"},
                                     "note": "__EMPRESA__"})]
        self.workflows = [NS(id=TEMPLATE, name="Template", status="active", organization_id=ORG, user_id=USER,
                             released_definition_id=500)]
        self.definitions = {500: NS(workflow_json=copy.deepcopy(TEMPLATE_NODES),
                                    workflow_configurations=copy.deepcopy(TEMPLATE_CONFIGS))}
        self.configs = [NS(id=2)]
        self.numbers = []
        self.runs = []
        self.published = []
        self.calls = []

    # credentials
    async def get_credentials_for_organization(self, org):
        return list(self.credentials)

    async def update_credential(self, uuid, org, credential_data):
        next(c for c in self.credentials if c.credential_uuid == uuid).credential_data = credential_data

    async def create_credential(self, org, user, name, kind, data, description=""):
        cred = NS(name=name, credential_uuid=f"cred-{next(self.ids)}", credential_data=data, kind=kind,
                  description=description)
        self.credentials.append(cred)
        return cred

    # provider connections
    async def list_provider_connections(self, org):
        return list(self.connections)

    async def update_provider_connection(self, org, uuid, changes):
        next(c for c in self.connections if c.uuid == uuid).credentials = changes["credentials"]

    async def create_provider_connection(self, org, name, provider, credentials, connection_settings):
        conn = NS(name=name, uuid=f"conn-{next(self.ids)}", provider=provider, credentials=credentials)
        self.connections.append(conn)
        return conn

    # tools
    async def get_tools_for_organization(self, org, status=None):
        return [t for t in self.tools if status is None or t.status == status]

    async def get_tool_by_uuid(self, uuid, org):
        return next((t for t in self.tools if t.tool_uuid == uuid), None)

    async def create_tool(self, org, user, name, definition, category=None, description=None, icon=None, icon_color=None):
        tool = NS(tool_uuid=f"tool-{next(self.ids)}", name=name, definition=definition, category=category,
                  description=description, icon=icon, icon_color=icon_color, status="active")
        self.tools.append(tool)
        return tool

    async def update_tool(self, uuid, org, definition, description):
        tool = next(t for t in self.tools if t.tool_uuid == uuid)
        tool.definition, tool.description = definition, description

    # workflows
    async def get_workflow_by_id(self, workflow_id):
        return next((w for w in self.workflows if w.id == workflow_id), None)

    async def get_workflow_definition(self, workflow_id, definition_id, org):
        return self.definitions[definition_id]

    async def get_all_workflows(self, organization_id):
        return list(self.workflows)

    async def create_workflow(self, name, definition, user, org):
        flow = NS(id=next(self.ids), name=name, status="active", organization_id=org, user_id=user,
                  definition=definition, configs=None, released_definition_id=None)
        self.workflows.append(flow)
        return flow

    async def update_workflow(self, workflow_id, name, definition, _unused, configs, organization_id):
        flow = next(w for w in self.workflows if w.id == workflow_id)
        flow.name, flow.definition, flow.configs = name, definition, configs

    async def publish_workflow_draft(self, workflow_id, version_name, change_description):
        self.published.append(workflow_id)

    # telephony
    async def list_telephony_configurations(self, org):
        return list(self.configs)

    async def list_phone_numbers_for_config(self, config_id):
        return [n for n in self.numbers if n.config_id == config_id]

    async def update_phone_number(self, number_id, config_id, is_active):
        next(n for n in self.numbers if n.id == number_id).is_active = is_active

    async def create_phone_number(self, org, config_id, digits, label, inbound_workflow_id):
        number = NS(id=next(self.ids), config_id=config_id, address=digits, label=label, is_active=True,
                    inbound_workflow_id=inbound_workflow_id)
        self.numbers.append(number)
        return number

    async def get_workflow_runs_by_workflow_id(self, workflow_id, organization_id, limit):
        return [r for r in self.runs if r.workflow_id == workflow_id], len(self.runs)


@pytest.fixture
def db():
    return FakeDb()


def _flow_payload(**overrides):
    return {"action": "create_flow", "template_id": TEMPLATE, "order_id": "ord_1", "company_name": "Tienda Ejemplo",
            "lang": "es", "openrouter_key": KEY, "voice_webhook_secret": SECRET, **overrides}


def _run(db, payload):
    return asyncio.run(dv.run(db, payload))


def _counts(db):
    return (len(db.credentials), len(db.connections), len(db.tools), len(db.workflows))


def _own_flow(db, report):
    return next(w for w in db.workflows if w.id == report["workflow_id"])


# ── create_flow ─────────────────────────────────────────────────────────────

def test_create_flow_makes_the_customers_own_credential_connection_tools_and_published_flow(db):
    report = _run(db, _flow_payload())
    assert report["ok"] is True and set(report) == {"ok", "workflow_id"}  # ids only

    [cred] = [c for c in db.credentials if c.credential_uuid != "template-cred"]
    assert cred.name == "voz ord_1" and cred.kind == "bearer_token" and cred.credential_data == {"token": SECRET}
    [conn] = db.connections
    assert conn.name == "OpenRouter ord_1" and conn.provider == "openai" and conn.credentials == {"api_key": KEY}
    [tool] = [t for t in db.tools if t.tool_uuid != "tt1"]
    assert tool.name == "take_order" and tool.definition["config"]["credential_uuid"] == cred.credential_uuid
    assert tool.definition["note"] == "Tienda Ejemplo" and tool.description == "Pedido de Tienda Ejemplo"
    assert db.tools[0].definition["config"]["credential_uuid"] == "template-cred"  # the template's own is untouched

    flow = _own_flow(db, report)
    assert flow.id != TEMPLATE and flow.name.endswith("(ord_1)") and "Tienda Ejemplo" in flow.name
    agent, webhook = flow.definition["nodes"]
    assert agent["data"]["tool_uuids"] == [tool.tool_uuid, tool.tool_uuid]
    assert agent["data"]["credential_uuid"] == cred.credential_uuid
    assert agent["data"]["prompt"] == "Eres la recepcionista de Tienda Ejemplo"
    assert webhook["data"]["enabled"] is True and webhook["data"]["pre_call_fetch_credential_uuid"] == cred.credential_uuid
    assert flow.configs["model_configuration_override"] == {"mode": "realtime", "realtime": {
        "settings": {"model": "google/gemini-3.8-live", "voice": "Kore", "language": "es"},
        "provider_connection_uuid": conn.uuid}}
    assert flow.configs["other"] == "kept" and flow.configs["greeting"] == "Hola, soy de Tienda Ejemplo"
    assert db.published == [flow.id]
    assert "__EMPRESA__" not in repr(flow.definition) + repr(flow.configs)
    assert db.definitions[500].workflow_json == TEMPLATE_NODES  # the template is not edited in place


def test_create_flow_in_english_sets_the_language(db):
    report = _run(db, _flow_payload(lang="en"))
    assert _own_flow(db, report).configs["model_configuration_override"]["realtime"]["settings"]["language"] == "en"


def test_a_second_create_flow_creates_nothing_and_returns_the_same_flow(db):
    first = _run(db, _flow_payload())
    counts = _counts(db)
    second = _run(db, _flow_payload())
    assert second == first and _counts(db) == counts
    assert db.published == [first["workflow_id"]] * 2  # the same flow, published again


def test_a_second_create_flow_with_a_new_secret_and_key_updates_them_in_place(db):
    _run(db, _flow_payload())
    counts = _counts(db)
    _run(db, _flow_payload(voice_webhook_secret="N" * 40, openrouter_key="sk-or-v1-new-key-abc"))
    assert _counts(db) == counts
    [cred] = [c for c in db.credentials if c.name == "voz ord_1"]
    assert cred.credential_data == {"token": "N" * 40}
    assert db.connections[0].credentials == {"api_key": "sk-or-v1-new-key-abc"}


def test_two_orders_get_separate_everything(db):
    one, two = _run(db, _flow_payload()), _run(db, _flow_payload(order_id="ord_2"))
    assert one["workflow_id"] != two["workflow_id"]
    assert len([c for c in db.credentials if c.name.startswith("voz ")]) == 2 and len(db.connections) == 2


@pytest.mark.parametrize("key", ["", "sk-ant-123", "not-a-key", None])
def test_a_key_that_is_not_openrouters_creates_nothing(db, key):
    before = _counts(db)
    report = _run(db, _flow_payload(openrouter_key=key))
    assert report["ok"] is False and "sk-or-" in report["error"] and _counts(db) == before


def test_a_missing_or_unpublished_template_is_refused(db):
    assert _run(db, _flow_payload(template_id=99))["ok"] is False
    db.workflows[0].released_definition_id = None
    report = _run(db, _flow_payload())
    assert report["ok"] is False and "unpublished" in report["error"] and _counts(db) == (1, 0, 1, 1)


def test_a_template_tool_that_does_not_exist_is_refused(db):
    db.definitions[500].workflow_json["nodes"][0]["data"]["tool_uuids"] = ["ghost"]
    report = _run(db, _flow_payload())
    assert report["ok"] is False and "ghost" in report["error"]


# ── set_number ──────────────────────────────────────────────────────────────

def _flow(db):
    return db.workflows[0]


SIP = "ali3fk29dm4x8q"


def test_set_number_routes_a_new_sip_user_to_the_flow_and_a_repeat_finds_it(db):
    payload = {"action": "set_number", "workflow_id": TEMPLATE, "address": SIP, "telephony_config_id": 2,
               "label": "Tienda +34986123456"}
    first = _run(db, payload)
    [number] = db.numbers
    assert first == {"ok": True, "phone_number_id": number.id}
    assert number.address == SIP and number.inbound_workflow_id == TEMPLATE and number.label == "Tienda +34986123456"
    assert _run(db, payload) == first and len(db.numbers) == 1


def test_set_number_reactivates_an_inactive_sip_user_of_the_same_flow(db):
    db.numbers.append(NS(id=7, config_id=2, address=SIP.upper(), is_active=False, inbound_workflow_id=TEMPLATE))
    report = _run(db, {"action": "set_number", "workflow_id": TEMPLATE, "address": SIP, "telephony_config_id": 2})
    assert report == {"ok": True, "phone_number_id": 7} and db.numbers[0].is_active is True


def test_set_number_refuses_a_sip_user_routed_to_another_flow_and_says_it_changed_nothing(db):
    db.workflows.append(NS(id=2, name="Other", status="active", organization_id=ORG, user_id=USER))
    db.numbers.append(NS(id=7, config_id=2, address=SIP, is_active=True, inbound_workflow_id=2))
    report = _run(db, {"action": "set_number", "workflow_id": TEMPLATE, "address": SIP, "telephony_config_id": 2})
    assert report["ok"] is False and report["untouched"] is True and report["error"].startswith("number_taken")
    assert len(db.numbers) == 1 and db.numbers[0].inbound_workflow_id == 2


@pytest.mark.parametrize("address", ["+34986123456", "34986123456", "ali123", "bob3fk29dm4x8q", "", "ali3fk29dm4x8q!",
                                     "ali" + "a" * 41])
def test_set_number_refuses_an_address_that_is_not_a_sip_user(db, address):
    report = _run(db, {"action": "set_number", "workflow_id": TEMPLATE, "address": address, "telephony_config_id": 2})
    assert report["ok"] is False and "not a SIP user" in report["error"] and db.numbers == []


def test_set_number_ignores_a_public_number_even_when_it_is_sent(db):
    report = _run(db, {"action": "set_number", "workflow_id": TEMPLATE, "number": "+34986123456",
                       "telephony_config_id": 2})
    assert report["ok"] is False and db.numbers == []


def test_set_number_refuses_a_missing_or_archived_flow(db):
    payload = {"action": "set_number", "workflow_id": 99, "address": SIP, "telephony_config_id": 2}
    assert _run(db, payload)["ok"] is False
    _flow(db).status = "archived"
    assert _run(db, {**payload, "workflow_id": TEMPLATE})["ok"] is False and db.numbers == []


# ── check_test ──────────────────────────────────────────────────────────────

def _run_row(since, minutes=5, mode="ari", call_type="inbound", seconds=12, usage=True, flow=TEMPLATE):
    return NS(workflow_id=flow, mode=mode, call_type=call_type, created_at=since + timedelta(minutes=minutes),
              usage_info={"call_duration_seconds": seconds} if usage else None)


def test_check_test_counts_only_inbound_phone_calls_since_the_number_was_set_that_lasted_10_seconds(db):
    since = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    db.runs = [
        _run_row(since),                                               # counts
        _run_row(since, call_type=NS(value="inbound"), seconds=10),    # counts: an enum, exactly 10 s
        _run_row(since, minutes=0),                                    # counts: created exactly at since
        _run_row(since, minutes=-1),                                   # before the number was set
        _run_row(since, mode="webrtc"),                                # a test in the browser
        _run_row(since, call_type="outbound"),
        _run_row(since, seconds=9.9),                                  # hung up at once
        _run_row(since, usage=False),
        _run_row(since, flow=2),                                       # another flow
    ]
    report = _run(db, {"action": "check_test", "workflow_id": TEMPLATE, "since": int(since.timestamp())})
    assert report == {"ok": True, "calls": 3}


def test_check_test_on_a_missing_flow_is_refused(db):
    report = _run(db, {"action": "check_test", "workflow_id": 99, "since": 1_700_000_000})
    assert report["ok"] is False and "99" in report["error"]


# ── errors ──────────────────────────────────────────────────────────────────

def test_an_unexpected_error_names_the_step_and_class_never_the_secret(db):
    async def boom(*args, **kwargs):
        raise RuntimeError(f"insert failed for values ({SECRET}, {KEY})")
    db.create_credential = boom
    report = _run(db, _flow_payload())
    assert report["ok"] is False and "RuntimeError" in report["error"] and "create_flow" in report["error"]
    assert SECRET not in repr(report) and KEY not in repr(report)


def test_an_unknown_action_is_refused(db):
    assert _run(db, {"action": "drop_everything"})["ok"] is False
    assert _run(db, {})["ok"] is False


# ── a customer who cancelled ───────────────────────────────────────────────

@pytest.fixture
def leaving(db, monkeypatch):
    """Two customers' flows with a line each, and what ``delete_flow`` runs against the database."""
    for order, flow_id in (("ord_1", 50), ("ord_2", 60)):
        db.workflows.append(NS(id=flow_id, name=f"Recepción Tienda ({order})", status="active", organization_id=ORG))
        db.numbers.append(NS(id=flow_id + 1, config_id=2, address=f"ali{flow_id}", is_active=True, inbound_workflow_id=flow_id))
    db.did, db.rows = [], [{"id": 1, "recording_url": "r1.wav", "transcript_url": None, "open": False}]

    async def sql(_db, statements, params):
        db.did.append((tuple(statements), params))
        return db.rows if statements == [dv.SQL_RUNS] else []
    monkeypatch.setattr(dv, "_sql", sql)
    monkeypatch.setattr(dv, "_remove_objects", lambda keys: db.did.append(("objects", keys)))
    return db


def test_switch_flow_turns_only_that_customers_line_off_and_on(leaving):
    task = {"action": "switch_flow", "workflow_id": 50, "order_id": "ord_1"}
    assert _run(leaving, {**task, "active": False}) == {"ok": True, "numbers": 1}
    assert [n.is_active for n in leaving.numbers] == [False, True]
    assert _run(leaving, {**task, "active": False}) == {"ok": True, "numbers": 0}
    assert _run(leaving, {**task, "active": True})["numbers"] == 1 and leaving.numbers[0].is_active


def test_delete_flow_drops_the_line_then_the_recordings_then_the_rows(leaving):
    report = _run(leaving, {"action": "delete_flow", "workflow_id": 50, "order_id": "ord_1"})
    assert report == {"ok": True, "calls": 1, "files": 1}
    assert [d[0] for d in leaving.did] == [(dv.SQL_DROP_NUMBERS,), (dv.SQL_RUNS,), "objects", dv.SQL_EMPTY]
    assert leaving.did[2][1] == ["r1.wav"]
    assert leaving.did[3][1] == {"flow": 50, "org": ORG, "credential": "voz ord_1", "connection": "OpenRouter ord_1",
                                 "gone": "Baja (ord_1)"}


@pytest.mark.parametrize("still_open", [True, None])
def test_delete_flow_waits_for_an_open_call(leaving, still_open):
    leaving.rows = [{"id": 1, "recording_url": "r1.wav", "transcript_url": None, "open": still_open}]
    report = _run(leaving, {"action": "delete_flow", "workflow_id": 50, "order_id": "ord_1"})
    assert not report["ok"] and "still open" in report["error"] and len(leaving.did) == 2


@pytest.mark.parametrize("flow_id, order", [(TEMPLATE, "ord_1"), (60, "ord_1"), (50, ""), (50, ")"), (999, "ord_1")])
@pytest.mark.parametrize("action", ["switch_flow", "delete_flow"])
def test_only_the_orders_own_flow_is_touched(leaving, action, flow_id, order):
    report = _run(leaving, {"action": action, "workflow_id": flow_id, "order_id": order, "active": False})
    assert not report["ok"] and leaving.did == [] and all(n.is_active for n in leaving.numbers)


def test_every_emptying_statement_names_what_it_is_limited_to():
    for statement in (dv.SQL_DROP_NUMBERS, *dv.SQL_EMPTY):
        assert ":flow" in statement.split("WHERE", 1)[1] or ":org" in statement.split("WHERE", 1)[1]
