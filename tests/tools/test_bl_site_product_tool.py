"""Behaviour tests for the product-sheet write tool.

The tool is the only path a rented agent has into a client's product pages, so
what matters is not that it can POST — it is which things it refuses to carry.
Identifiers and the change-detection fingerprint are the site's to stamp; a
sheet is a draft unless publication is asked for explicitly; and the publishing
gate's refusal has to arrive as readable instructions rather than an HTTP code,
or the agent cannot act on it.
"""

import json
import urllib.error

import pytest


@pytest.fixture
def as_tool():
    """Run a test's direct calls as if the registry had dispatched them.

    The tool refuses scripted callers, and a test is one. The refusal has its
    own test below; everything else is about the logic behind it.
    """
    from tools.bl_site_product_tool import _AS_TOOL

    token = _AS_TOOL.set(True)
    yield
    _AS_TOOL.reset(token)


@pytest.fixture(autouse=True)
def _dispatched_as_tool(as_tool):
    yield

from tools import bl_site_product_tool as mod

SITE = "https://cliente.example"
FEED_SHEET = {
    "sku": "78276",
    "feed": {
        "name": "Destructora de documentos fellowes 99ci",
        "gtin": "50043859629256",
        "mpn": "4691001",
        "features": [{"name": "Marca", "value": "Fellowes"}],
    },
    "content": None,
    "drifted": False,
}


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setattr(mod, "_get_site_credentials", lambda: (SITE, "panel-pw"))
    monkeypatch.setattr(mod, "_get_jwt", lambda _u, _p: "jwt-token")


def wire(monkeypatch, response=None, error=None):
    """Capture what the tool sends, and control what comes back."""
    sent = {}

    def _request(method, url, token, body=None):
        sent["method"], sent["url"], sent["body"] = method, url, body
        if error is not None:
            raise error
        return response if response is not None else {}

    monkeypatch.setattr(mod, "_request", _request)
    return sent


def test_reports_a_profile_without_a_site(monkeypatch):
    monkeypatch.setattr(mod, "_get_site_credentials", lambda: (None, None))
    assert "BL_SITE_URL" in mod.bl_site_product(action="next_product")


def wire_routes(monkeypatch, routes):
    """Answer each request by the first route fragment its URL contains."""
    urls = []

    def _request(method, url, token, body=None):
        urls.append(url)
        for fragment, response in routes.items():
            if fragment in url:
                return response
        raise AssertionError(f"unexpected request to {url}")

    monkeypatch.setattr(mod, "_request", _request)
    return urls


def test_next_product_hands_over_one_product_with_its_facts(monkeypatch):
    # One product, its material already attached: there is no list to iterate
    # over and no second call needed before work can start.
    urls = wire_routes(
        monkeypatch,
        {
            "/queue": {
                "pending": [{"sku": "78276"}],
                "review": [{"sku": "99999"}],
                "totals": {"owned": 12},
            },
            "/78276": FEED_SHEET,
        },
    )

    result = json.loads(mod.bl_site_product(action="next_product"))

    assert result["sku"] == "78276"
    assert result["kind"] == "pending"
    assert result["feed"] == FEED_SHEET["feed"]
    assert result["totals"] == {"owned": 12}
    assert "next_product" in result["next_step"]
    # Never asks for more than the one product it is about to hand over.
    assert any("limit=1" in u for u in urls)


def test_next_product_falls_back_to_a_drifted_sheet(monkeypatch):
    # Nothing unwritten left: re-checking a sheet the feed moved under is the
    # next most valuable thing to do, not a reason to stop.
    wire_routes(
        monkeypatch,
        {
            "/queue": {"pending": [], "review": [{"sku": "78276"}], "totals": {}},
            "/78276": FEED_SHEET,
        },
    )

    result = json.loads(mod.bl_site_product(action="next_product"))
    assert result["kind"] == "review"
    assert result["sku"] == "78276"


def test_next_product_says_so_when_the_queue_is_empty(monkeypatch):
    # An empty queue is an outcome to report, not an error to work around.
    wire_routes(
        monkeypatch, {"/queue": {"pending": [], "review": [], "totals": {"owned": 90}}}
    )

    result = json.loads(mod.bl_site_product(action="next_product"))
    assert result["done"] is True
    assert result["product"] is None
    assert result["totals"] == {"owned": 90}


def test_get_sheet_returns_the_feed_material(monkeypatch):
    wire(monkeypatch, response=FEED_SHEET)
    result = json.loads(mod.bl_site_product(action="get_sheet", sku="78276"))

    assert result["feed"]["gtin"] == "50043859629256"
    assert result["feed"]["features"] == [{"name": "Marca", "value": "Fellowes"}]


def test_writing_saves_a_draft_by_default(monkeypatch):
    # A half-written sheet reaching a visitor is worse than an unwritten one.
    sent = wire(monkeypatch, response={"status": "enriched"})
    mod.bl_site_product(
        action="write_sheet", sku="78276", display_name="T", description_md="B"
    )

    assert sent["method"] == "PUT"
    assert sent["body"]["status"] == "enriched"


def test_publishing_is_explicit(monkeypatch):
    sent = wire(monkeypatch, response={"status": "owned"})
    mod.bl_site_product(
        action="write_sheet", sku="78276", display_name="T", description_md="B", publish=True
    )

    assert sent["body"]["status"] == "owned"


def test_never_submits_identifiers_or_the_fingerprint(monkeypatch):
    # These are the site's to stamp. If the tool could carry them, an agent
    # could assert a barcode the feed already knows, or pin a stale
    # fingerprint and blind change-detection on that sheet permanently.
    sent = wire(monkeypatch, response={"status": "owned"})
    mod.bl_site_product(
        action="write_sheet", sku="78276", display_name="T", description_md="B", publish=True
    )

    for forbidden in ("gtin", "mpn", "source_fingerprint"):
        assert forbidden not in sent["body"]


def test_evidence_is_only_sent_when_given(monkeypatch):
    sent = wire(monkeypatch, response={"status": "enriched"})
    mod.bl_site_product(action="write_sheet", sku="78276", description_md="B")
    assert "evidence" not in sent["body"]

    mod.bl_site_product(
        action="write_sheet", sku="78276", description_md="B", evidence=["https://x.test/a"]
    )
    assert sent["body"]["evidence"] == ["https://x.test/a"]


def test_a_refused_publication_comes_back_as_instructions(monkeypatch):
    # The gate's 422 lists what is missing. If that arrived as "HTTP 422" the
    # agent would have nothing to act on and would likely retry unchanged.
    import io

    err = urllib.error.HTTPError(
        f"{SITE}/api/product-content/78276",
        422,
        "Unprocessable",
        {},
        io.BytesIO(
            json.dumps(
                {
                    "error": "La ficha aún no cumple los requisitos",
                    "blockers": ["falta el cuerpo (description_md)"],
                }
            ).encode()
        ),
    )
    # Exercise the real _request so the HTTPError handling is what is tested.
    monkeypatch.setattr(
        mod.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(err)
    )

    out = mod.bl_site_product(
        action="write_sheet", sku="78276", display_name="T", description_md="B", publish=True
    )
    assert "description_md" in out


def test_requires_a_sku(monkeypatch):
    wire(monkeypatch, response={})
    assert "sku" in mod.bl_site_product(action="get_sheet")
    assert "sku" in mod.bl_site_product(action="write_sheet", display_name="T")


def test_requires_something_to_write(monkeypatch):
    wire(monkeypatch, response={})
    out = mod.bl_site_product(action="write_sheet", sku="78276")
    assert "display_name" in out or "description_md" in out


def test_rejects_an_unknown_action(monkeypatch):
    wire(monkeypatch, response={})
    assert "desconocida" in mod.bl_site_product(action="delete_everything")


def test_skipping_records_why(monkeypatch):
    # Skipping is the correct outcome for a product with nothing to write from.
    # Recording it is what stops the same product leading the batch tomorrow.
    sent = wire(monkeypatch, response={"status": "skipped"})
    mod.bl_site_product(
        action="skip_sheet", sku="78276", reason="el feed solo trae la marca"
    )

    assert sent["body"] == {
        "status": "skipped",
        "skip_reason": "el feed solo trae la marca",
    }


def test_skipping_demands_a_reason(monkeypatch):
    # A skip with no reason is indistinguishable from the agent giving up, and
    # leaves nobody able to see which gaps are the distributor's fault.
    wire(monkeypatch, response={})
    assert "reason" in mod.bl_site_product(action="skip_sheet", sku="78276")


def test_skipping_needs_a_sku(monkeypatch):
    wire(monkeypatch, response={})
    assert "sku" in mod.bl_site_product(action="skip_sheet", reason="sin datos")


def test_skipping_never_carries_a_body(monkeypatch):
    # A skipped product must not leave half-written prose behind on the sheet.
    sent = wire(monkeypatch, response={"status": "skipped"})
    mod.bl_site_product(action="skip_sheet", sku="78276", reason="sin datos")

    assert "description_md" not in sent["body"]
    assert "display_name" not in sent["body"]


def test_a_partial_write_carries_only_what_it_changes(monkeypatch):
    # Reported by hermes-auditor on #181. write_sheet accepts either field
    # alone, and sending the other as null asks the site to erase it — on a
    # published sheet that is a product page losing its name.
    sent = wire(monkeypatch, response={"status": "owned"})

    mod.bl_site_product(action="write_sheet", sku="78276", description_md="Solo cuerpo.")
    assert "display_name" not in sent["body"]
    assert sent["body"]["description_md"] == "Solo cuerpo."

    mod.bl_site_product(action="write_sheet", sku="78276", display_name="Solo título")
    assert "description_md" not in sent["body"]
    assert sent["body"]["display_name"] == "Solo título"


def test_a_full_write_still_carries_both(monkeypatch):
    sent = wire(monkeypatch, response={"status": "owned"})
    mod.bl_site_product(
        action="write_sheet", sku="78276", display_name="T", description_md="B", publish=True
    )

    assert sent["body"]["display_name"] == "T"
    assert sent["body"]["description_md"] == "B"
    assert sent["body"]["status"] == "owned"


def test_bl_site_product_refuses_to_run_from_a_script():
    # The boundary that the prompt could not hold. A cron agent wrote
    # /opt/data/product_batch.py and drove this function in a loop: terminal
    # blocked the heredoc, execute_code blocked outright, but running a file it
    # had just written was uncovered, and a whole batch went through with no
    # per-product judgement. Telling it not to only moved the attempt.
    from tools.bl_site_product_tool import _AS_TOOL

    # Step outside the tool-call context the other tests run in — a script has
    # no such context, which is the whole point.
    token = _AS_TOOL.set(False)
    try:
        out = mod.bl_site_product(action="next_product")
    finally:
        _AS_TOOL.reset(token)
    assert "no desde un script" in out


def test_bl_site_product_works_when_dispatched_as_a_tool(monkeypatch):
    # The same call must still work through the registry, or the guard would
    # break the agent it is meant to keep honest.
    import types

    from tools.registry import registry

    mod.register(types.SimpleNamespace(register_tool=registry.register))

    seen = {}

    def fake(*a, **k):
        seen["ran"] = True
        return "ok"

    monkeypatch.setattr(mod, "bl_site_product", fake)
    entry = registry.get_entry("bl_site_product")
    entry.handler({"action": "verify"})
    assert seen.get("ran") is True


# --- next_product: what Google already shows goes first ---------------------


@pytest.fixture
def google_first(tmp_path, monkeypatch):
    """A profile home with a list, and a site whose priority endpoint ``answer`` plays."""
    monkeypatch.setattr(mod, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(mod, "_no_priority", {})
    wire_routes(monkeypatch, {"/queue": {"pending": [{"sku": "78276"}]}, "/78276": FEED_SHEET})

    def start(skus, answer):
        (tmp_path / mod.PRODUCTS_FILE).write_text(json.dumps({"skus": skus}), encoding="utf-8")
        sent = []

        def request_json(method, url, *, body, **_kw):
            assert (method, url) == ("PUT", f"{SITE}/api/product-content/priority")
            sent.append(body["skus"])
            return answer(body["skus"])

        monkeypatch.setattr(mod, "request_json", request_json)
        return sent

    return start


def next_sku():
    return json.loads(mod.bl_site_product(action="next_product"))["sku"]


def test_the_first_batch_with_work_left_is_the_priority_list(google_first):
    skus = [str(n) for n in range(450)]
    sent = google_first(skus, lambda batch: {"waiting": 0 if "0" in batch else 3})
    assert next_sku() == "78276"
    assert sent == [skus[:200], skus[200:400]]


def test_a_product_the_shop_dropped_is_left_out_not_fatal(google_first):
    def answer(batch):
        if "2" in batch:
            raise RuntimeError(f"HTTP 400 from {SITE}/x: " + json.dumps({"error": "no existe", "unknown": ["2"]}))
        return {"waiting": 2}

    sent = google_first(["1", "2", "3"], answer)
    assert next_sku() == "78276"
    assert sent == [["1", "2", "3"], ["1", "3"]]


@pytest.mark.parametrize("error", [RuntimeError("HTTP 404 from x: {}"), urllib.error.URLError("refused")])
def test_a_site_that_refuses_the_list_still_hands_out_work_and_is_asked_once(google_first, error):
    def answer(_batch):
        raise error

    sent = google_first(["1"], answer)
    assert [next_sku(), next_sku()] == ["78276", "78276"]
    assert len(sent) == 1
