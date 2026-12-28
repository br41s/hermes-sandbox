"""Regression lock for auditor model resolution (auditor/llm.py).

The load-bearing properties: env vars win (the CEO's fast-change knobs work),
and an unknown/missing tier falls to the SYSTEM model, never the cheap one —
the real gate must not silently downgrade. The HTTP call itself is not exercised
here (no network); request construction is checked separately.
"""
import json

import pytest

from auditor import llm


def test_env_vars_win(monkeypatch):
    monkeypatch.setenv("HERMES_AUDITOR_SYSTEM_MODEL", "vendor/strong-1")
    monkeypatch.setenv("HERMES_AUDITOR_CONTENT_MODEL", "vendor/cheap-1")
    assert llm.resolve_model("system") == "vendor/strong-1"
    assert llm.resolve_model("content") == "vendor/cheap-1"


def test_defaults_when_unset(monkeypatch):
    monkeypatch.delenv("HERMES_AUDITOR_SYSTEM_MODEL", raising=False)
    monkeypatch.delenv("HERMES_AUDITOR_CONTENT_MODEL", raising=False)
    assert llm.resolve_model("system") == llm.SYSTEM_MODEL_DEFAULT
    assert llm.resolve_model("content") == llm.CONTENT_MODEL_DEFAULT


def test_blank_env_falls_back(monkeypatch):
    monkeypatch.setenv("HERMES_AUDITOR_SYSTEM_MODEL", "   ")
    assert llm.resolve_model("system") == llm.SYSTEM_MODEL_DEFAULT


def test_unknown_tier_uses_system(monkeypatch):
    monkeypatch.setenv("HERMES_AUDITOR_SYSTEM_MODEL", "vendor/strong-1")
    # Anything that isn't "content" must resolve to the system model (fail-safe).
    assert llm.resolve_model("banana") == "vendor/strong-1"
    assert llm.resolve_model("") == "vendor/strong-1"


def test_missing_api_key_raises(monkeypatch):
    # Patch the resolver, not just os.environ: the key now also resolves from
    # $HERMES_HOME/.env, so a delenv alone would false-pass on any machine that
    # happens to have one.
    monkeypatch.setattr(llm, "_env_value", lambda _name: "")
    try:
        llm.review("system", "review this diff")
    except RuntimeError as e:
        assert "OPENROUTER_API_KEY" in str(e)
        assert "did NOT run" in str(e)
    else:
        raise AssertionError("expected RuntimeError when API key is absent")


def test_request_is_well_formed(monkeypatch):
    req = llm._build_request("vendor/strong-1", [{"role": "user", "content": "hi"}], "sk-test")
    assert req.full_url == llm._OPENROUTER_URL
    assert req.get_header("Authorization") == "Bearer sk-test"
    body = json.loads(req.data.decode("utf-8"))
    assert body["model"] == "vendor/strong-1"
    assert body["temperature"] == 0
    assert body["messages"][0]["role"] == "user"


def _body(req):
    return json.loads(req.data.decode("utf-8"))


def test_session_id_emitted_for_sticky_routing():
    # session_id is the OpenRouter sticky-routing key that keeps the cache warm.
    req = llm._build_request("deepseek/deepseek-v4-pro", [{"role": "user", "content": "hi"}],
                             "sk-test", session_id="hermes-auditor-system")
    assert _body(req)["session_id"] == "hermes-auditor-system"


def test_session_id_truncated_to_256():
    req = llm._build_request("deepseek/deepseek-v4-pro", [{"role": "user", "content": "hi"}],
                             "sk-test", session_id="x" * 500)
    assert len(_body(req)["session_id"]) == 256


def test_deepseek_ignores_openinference_and_is_not_pinned():
    # `order: ["deepseek"]` never took effect (the account refuses providers that
    # train on paid prompts) and led routing to OpenInference, whose fp4 endpoint
    # trickles for 10-50 min. Ignore it instead; every other provider stays open.
    req = llm._build_request("deepseek/deepseek-v4-flash", [{"role": "user", "content": "hi"}],
                             "sk-test", session_id="hermes-auditor-system")
    prov = _body(req)["provider"]
    assert prov == {"ignore": ["open-inference"], "data_collection": "deny"}
    assert "order" not in prov and "allow_fallbacks" not in prov


def test_non_deepseek_is_not_pinned():
    # A single-backend model has no backend-local cache to keep warm, so there
    # is nothing to pin to. Deliberately a PLACEHOLDER id, not a live one: this
    # fixture named openrouter/owl-alpha until that model was retired out from
    # under it, and the assertion is about the "not deepseek/*" branch, not
    # about any particular vendor.
    req = llm._build_request("vendor/cheap-1", [{"role": "user", "content": "hi"}],
                             "sk-test", session_id="hermes-auditor-content")
    # Not pinned, but never without the privacy policy.
    assert _body(req)["provider"] == {"data_collection": "deny"}


def test_no_session_id_omits_field():
    # Backwards-compatible: absent session_id => no key in the body.
    req = llm._build_request("vendor/strong-1", [{"role": "user", "content": "hi"}], "sk-test")
    assert "session_id" not in _body(req)


# ── judge timing (report_judge_elapsed) ─────────────────────────────────────
# The gate failed on 2 of 4 PRs on 2026-09-18 and left only `exit 4` behind.
# This module is raw urllib with no Langfuse instrumentation and runs as a
# subprocess, so neither the trace nor agent.log held the duration — deciding
# whether the 300s bound was too tight meant re-running the judge by hand.
# These lock the timing line onto every exit path, and lock stdout clean:
# stdout is the VERDICT the orchestrator parses.

def _run_main(monkeypatch, review_impl):
    """Drive main() past arg parsing and the PR fetch, with review() stubbed."""
    monkeypatch.setattr(llm, "review", review_impl)
    monkeypatch.setattr(llm, "fetch_pr_content", lambda repo, number: ("diff", None))
    return llm.main(["--tier", "system", "--repo", "o/r", "--number", "1"])


def test_elapsed_logged_on_success_and_stdout_is_only_the_verdict(monkeypatch, capsys):
    rc = _run_main(monkeypatch, lambda tier, content: "VERDICT TEXT")
    captured = capsys.readouterr()
    assert rc == 0
    # The orchestrator parses stdout — timing must never land there.
    assert captured.out.strip() == "VERDICT TEXT"
    assert "judge call OK in" in captured.err
    assert "deadline" in captured.err


def test_elapsed_logged_on_timeout(monkeypatch, capsys):
    def _timeout(tier, content):
        raise TimeoutError("judge call exceeded its 300s deadline")

    rc = _run_main(monkeypatch, _timeout)
    captured = capsys.readouterr()
    assert rc == 4
    assert captured.out == ""
    assert "judge call TIMED OUT in" in captured.err


def test_elapsed_logged_on_judge_failure(monkeypatch, capsys):
    def _fail(tier, content):
        raise RuntimeError("HTTP 502 from model")

    rc = _run_main(monkeypatch, _fail)
    captured = capsys.readouterr()
    assert rc == 4
    assert captured.out == ""
    assert "judge call FAILED in" in captured.err


def test_elapsed_reports_percentage_of_the_deadline(monkeypatch, capsys):
    """A call landing near the bound is the only warning the next will exceed it."""
    monkeypatch.setenv("HERMES_AUDITOR_JUDGE_DEADLINE_SECONDS", "10")
    _run_main(monkeypatch, lambda tier, content: "ok")
    assert "deadline 10s" in capsys.readouterr().err


# ── generation bounds (the biglobster#550 gate outage) ──────────────────────
# The judge model is a REASONING model with a 384k-token completion budget. The
# request sent no max_tokens, no reasoning_effort and did not stream, so
# time-to-first-byte was time-to-last-byte and latency had no ceiling: the gate
# timed out on 2 of 4 PRs (2026-09-18) and then on biglobster#550 (2026-09-20),
# a 3-file, +195/-3 prose diff that still burned 100% of a 420s bound. Raising
# the bound 300 -> 420 did not fix it and could not: the tail was unbounded.
# These lock the three properties that bound it.

def test_completion_is_capped_by_default():
    body = _body(llm._build_request("vendor/strong-1", [{"role": "user", "content": "hi"}],
                                    "sk-test"))
    assert body["max_tokens"] == llm.JUDGE_MAX_TOKENS_DEFAULT


def test_reasoning_is_explicitly_disabled_by_default():
    # Explicit, not omitted: deepseek-v4.1-flash reasons by default at effort
    # "high", so a request with neither field gets the LARGEST budget. The
    # 2026-09-20 replay: "low" needed ~22k tokens and 812s; this payload, 39s.
    body = _body(llm._build_request("vendor/strong-1", [{"role": "user", "content": "hi"}],
                                    "sk-test"))
    assert body["reasoning"] == {"enabled": False}
    assert "reasoning_effort" not in body


def test_request_streams():
    # Not for display — so each token is a socket read the per-read timeout can
    # actually see. Non-streamed, the whole generation was one silent wait.
    body = _body(llm._build_request("vendor/strong-1", [{"role": "user", "content": "hi"}],
                                    "sk-test"))
    assert body["stream"] is True


def test_max_tokens_env_override_and_floor(monkeypatch):
    monkeypatch.setenv("HERMES_AUDITOR_JUDGE_MAX_TOKENS", "1234")
    assert llm.judge_max_tokens() == 1234
    # A typo must not cap every verdict into truncation.
    monkeypatch.setenv("HERMES_AUDITOR_JUDGE_MAX_TOKENS", "3")
    assert llm.judge_max_tokens() == 256
    monkeypatch.setenv("HERMES_AUDITOR_JUDGE_MAX_TOKENS", "banana")
    assert llm.judge_max_tokens() == llm.JUDGE_MAX_TOKENS_DEFAULT
    monkeypatch.setenv("HERMES_AUDITOR_JUDGE_MAX_TOKENS", "  ")
    assert llm.judge_max_tokens() == llm.JUDGE_MAX_TOKENS_DEFAULT


def test_reasoning_effort_override_and_escape_hatch(monkeypatch):
    monkeypatch.setenv("HERMES_AUDITOR_JUDGE_REASONING_EFFORT", "high")
    assert llm.judge_reasoning_effort() == "high"
    body = _body(llm._build_request("vendor/strong-1", [{"role": "user", "content": "hi"}],
                                    "sk-test"))
    assert body["reasoning_effort"] == "high"
    assert "reasoning" not in body
    # "none" sends nothing, for a model that would reject the field.
    # _env_value strips, so "" cannot carry that meaning itself.
    monkeypatch.setenv("HERMES_AUDITOR_JUDGE_REASONING_EFFORT", "none")
    assert llm.judge_reasoning_effort() == ""
    body = _body(llm._build_request("vendor/strong-1", [{"role": "user", "content": "hi"}],
                                    "sk-test"))
    assert "reasoning_effort" not in body and "reasoning" not in body
    # Blank and unrecognised fall back to the default — which is "off", not
    # "omit": an unrecognised value used to omit the field and hand this model
    # its default effort, "high".
    for junk in ("   ", "banana"):
        monkeypatch.setenv("HERMES_AUDITOR_JUDGE_REASONING_EFFORT", junk)
        assert llm.judge_reasoning_effort() == llm.JUDGE_REASONING_EFFORT_DEFAULT == "off"


# ── SSE parsing ─────────────────────────────────────────────────────────────

class _FakeResp:
    """Minimal stand-in for the urlopen response: a context manager over lines."""

    def __init__(self, lines):
        self._lines = [l.encode("utf-8") for l in lines]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self._lines)


def _sse(*events):
    return [f"data: {json.dumps(e)}\n" for e in events]


def _chunk(content=None, finish=None):
    delta = {"content": content} if content is not None else {}
    return {"choices": [{"delta": delta, "finish_reason": finish}]}


def test_stream_accumulates_content_and_finish_reason():
    resp = _FakeResp([
        ": OPENROUTER PROCESSING\n",          # keepalive padding — ignored
        "\n",
        *_sse(_chunk("APPR"), _chunk("OVE", finish="stop")),
        "data: [DONE]\n",
    ])
    text, finish, _ = llm._read_stream(resp)
    assert text == "APPROVE"
    assert finish == "stop"


def test_stream_drops_reasoning_tokens():
    # We grade on the conclusion, not the thinking.
    resp = _FakeResp([
        *_sse({"choices": [{"delta": {"reasoning": "hmm..."}, "finish_reason": None}]}),
        *_sse(_chunk("BLOCK", finish="stop")),
    ])
    assert llm._read_stream(resp)[0] == "BLOCK"


def test_stream_error_after_200_raises():
    # A provider can fail mid-stream after the headers said 200. A partial
    # verdict must never reach the orchestrator as a whole one.
    resp = _FakeResp([
        *_sse(_chunk("APPR")),
        *_sse({"error": {"message": "upstream timed out"}}),
    ])
    try:
        llm._read_stream(resp)
    except RuntimeError as e:
        assert "upstream timed out" in str(e)
    else:
        raise AssertionError("expected RuntimeError on a mid-stream error")


# ── fail-closed on a verdict that is not whole ──────────────────────────────
# Both are newly reachable now the completion is capped. Returning either would
# hand the orchestrator text it parses as a review — and a review with no BLOCK
# in it reads as approval.

def _review_over(monkeypatch, lines):
    monkeypatch.setattr(llm, "_env_value", lambda name: "sk-test")
    monkeypatch.setattr(llm.urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResp(lines))
    monkeypatch.setattr(llm, "record_judge_success", lambda: None)
    return llm.review("system", "diff")


def test_truncated_verdict_fails_closed(monkeypatch):
    lines = _sse(_chunk("APPROVE, but I was cut off mid-", finish="length"))
    try:
        _review_over(monkeypatch, lines)
    except RuntimeError as e:
        assert "PARTIAL" in str(e)
        assert "HERMES_AUDITOR_JUDGE_MAX_TOKENS" in str(e)
    else:
        raise AssertionError("a length-truncated verdict must not be returned")


def test_empty_verdict_fails_closed(monkeypatch):
    try:
        _review_over(monkeypatch, _sse(_chunk("", finish="stop")))
    except RuntimeError as e:
        assert "empty verdict" in str(e)
    else:
        raise AssertionError("an empty verdict must not be returned")


@pytest.mark.parametrize("text", [
    "The change adds a helper and a test. Let me look at the error path of",
    "No blockers found. The try block in x.py:12 catches everything.",
    "I need to return a verdict of BLOCK or APPROVE. First, the diff.",
])
def test_an_answer_without_a_verdict_fails_closed(monkeypatch, text):
    """2026-12-28: a model rambled to its end with neither word and the review counted as done."""
    stamped = []
    monkeypatch.setattr(llm, "_env_value", lambda name: "sk-test")
    monkeypatch.setattr(llm.urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResp(_sse(_chunk(text, finish="stop"))))
    monkeypatch.setattr(llm, "record_judge_success", lambda: stamped.append(1))
    monkeypatch.setattr(llm, "fetch_pr_content", lambda repo, number: ("diff", None))
    assert llm.main(["--tier", "system", "--repo", "o/r", "--number", "1"]) == 4
    assert stamped == []


@pytest.mark.parametrize("text", [
    "APPROVE", "**BLOCK**\n\nx.py:3 leaks a token.", "Verdict: approve", "## Verdict\n\n**Blocked**",
    "The verdict is APPROVED.", "- Approve: the change is sound.", "__APPROVE__",
    "Between BLOCK or APPROVE, this one is BLOCK.", "x.py:3 is wrong.\n\nFinal verdict — BLOCK",
])
def test_every_way_of_giving_a_verdict_counts(text):
    assert llm.has_verdict(text)


def test_whole_verdict_is_returned(monkeypatch):
    out = _review_over(monkeypatch, _sse(_chunk("APPROVE — sound change.", finish="stop")))
    assert out == "APPROVE — sound change."


def test_stream_cut_mid_verdict_fails_closed():
    # No finish_reason, no [DONE] — a dropped connection. The text left behind
    # looks like an ordinary short review, which is exactly why this must raise
    # rather than return: a review with no BLOCK in it reads as approval.
    resp = _FakeResp(_sse(_chunk("APPROVE, the change is so")))
    try:
        llm._read_stream(resp)
    except RuntimeError as e:
        assert "PARTIAL" in str(e)
    else:
        raise AssertionError("a cut stream must not return its partial text")


def test_finish_reason_alone_is_a_valid_terminator():
    # A provider may end cleanly without emitting [DONE]; that is not a cut.
    text, finish, _ = llm._read_stream(_FakeResp(_sse(_chunk("APPROVE", finish="stop"))))
    assert (text, finish) == ("APPROVE", "stop")


def test_done_alone_is_a_valid_terminator():
    # ...and the mirror case: [DONE] with no finish_reason on any chunk.
    resp = _FakeResp([*_sse(_chunk("APPROVE")), "data: [DONE]\n"])
    text, finish, _ = llm._read_stream(resp)
    assert (text, finish) == ("APPROVE", None)


# ── usage accounting (FinView#266) ──────────────────────────────────────────
# The cap counts reasoning and verdict together. #266 ended finish_reason=length
# at 8000 on a ~5 KB diff and nothing said which side ate the budget — the two
# need opposite fixes. These lock the frame in, the split out, on every path.

_USAGE = {"prompt_tokens": 1900, "completion_tokens": 8000,
          "completion_tokens_details": {"reasoning_tokens": 7990}}


def test_bounds_fit_the_measured_verdict_only_call():
    # 2026-09-20 replay of the #266 request with reasoning off: 905 completion
    # tokens in 39s (~27 tok/s). The cap must clear that verdict with margin,
    # and the full cap must still fit the deadline at the measured rate — the
    # two are one budget seen from two sides. A "low" call (21868 tokens, 812s)
    # does NOT fit either, which is why reasoning is off.
    assert llm.JUDGE_MAX_TOKENS_DEFAULT >= 4 * 905
    assert llm.JUDGE_DEADLINE_DEFAULT >= llm.JUDGE_MAX_TOKENS_DEFAULT / 27


def test_request_asks_for_the_usage_frame():
    body = _body(llm._build_request("vendor/strong-1", [{"role": "user", "content": "hi"}],
                                    "sk-test"))
    assert body["usage"] == {"include": True}


def test_stream_returns_the_usage_frame():
    resp = _FakeResp([
        *_sse({"choices": [{"delta": {"reasoning": "hmm"}, "finish_reason": None}]}),
        *_sse({"choices": [{"delta": {}, "finish_reason": "length"}], "usage": _USAGE}),
    ])
    assert llm._read_stream(resp) == ("", "length", _USAGE)


def test_stream_without_usage_frame_returns_none():
    assert llm._read_stream(_FakeResp(_sse(_chunk("APPROVE", finish="stop"))))[2] is None


def test_length_error_carries_the_split(monkeypatch, capsys):
    lines = _sse({"choices": [{"delta": {"content": "APPR"}, "finish_reason": "length"}],
                  "usage": _USAGE})
    try:
        _review_over(monkeypatch, lines)
    except RuntimeError as e:
        assert "reasoning=7990" in str(e)
        assert "verdict_chars=4" in str(e)
        assert "HERMES_AUDITOR_JUDGE_REASONING_EFFORT" in str(e)
    else:
        raise AssertionError("a length-truncated verdict must not be returned")
    assert "judge usage" in capsys.readouterr().err


def test_usage_is_logged_on_success_too(monkeypatch, capsys):
    ok = {"prompt_tokens": 1900, "completion_tokens": 700,
          "completion_tokens_details": {"reasoning_tokens": 420}}
    lines = _sse({"choices": [{"delta": {"content": "APPROVE"}, "finish_reason": "stop"}],
                  "usage": ok})
    assert _review_over(monkeypatch, lines) == "APPROVE"
    err = capsys.readouterr().err
    assert "reasoning=420" in err and "verdict_chars=7" in err


def test_missing_usage_frame_logs_na(monkeypatch, capsys):
    assert _review_over(monkeypatch, _sse(_chunk("APPROVE", finish="stop"))) == "APPROVE"
    assert "reasoning=n/a" in capsys.readouterr().err
