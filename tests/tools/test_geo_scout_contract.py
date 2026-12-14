"""The Off-Site GEO Scout's two lanes must not drift apart.

BigLobster's own scout (``offsite-geo/geo-scout.prompt``, the ``biglobster`` store) pitches
BigLobster and delivers to Telegram. The customer lane (``offsite-geo/customer-geo-scout.prompt``,
``AGENT_SOURCES["geo-scout"]`` on both platforms) pitches the customer's business and delivers
by e-mail through ``geo_scout send_brief``. The method they share, the draft-only rule and the
postability check, is pinned here word for word; the customer lane must carry nothing of
BigLobster's own configuration.
"""

from pathlib import Path

import pytest

from scripts.provision_bl_client import AGENT_SOURCES

ROOT = Path(__file__).resolve().parents[2]
BIGLOBSTER = ROOT / "offsite-geo" / "geo-scout.prompt"
CUSTOMER = ROOT / AGENT_SOURCES["geo-scout"][0]

SHARED_SECTIONS = (
    ("   Before committing, OPEN each top candidate's live page and VERIFY it is",
     "   Verify by READING the live page, not a search snippet."),
    ("   Never pick a Reddit thread or subreddit:", "no session of ours can check it."),
)
SHARED_LINES = (
    "This is a single bounded run, NOT a loop. Find exactly ONE opportunity and stop.",
    "Your tool-iteration budget is finite; do not sweep the whole web.",
    "1. DRAFT ONLY. Never post, comment, reply, DM, submit, register, or log in to",
    "   any external platform. You produce text for a human to post. No exceptions.",
    "   can crawl count — no Slack, Discord, Facebook groups or login-walled forums.",
)


def _section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin) + len(end)]


@pytest.mark.parametrize("start, end", SHARED_SECTIONS)
def test_the_customer_lane_shares_the_method_word_for_word(start, end):
    biglobster, customer = BIGLOBSTER.read_text(encoding="utf-8"), CUSTOMER.read_text(encoding="utf-8")
    assert _section(customer, start, end) == _section(biglobster, start, end)


@pytest.mark.parametrize("line", SHARED_LINES)
def test_the_shared_lines_are_in_both_lanes(line):
    for prompt in (BIGLOBSTER, CUSTOMER):
        assert line in prompt.read_text(encoding="utf-8").splitlines(), prompt.name


def test_the_customer_lane_carries_none_of_biglobsters_configuration():
    customer = CUSTOMER.read_text(encoding="utf-8")
    for own in ("biglobster.top", "BRAND_SOURCE", "CHANNELS_OWNED", "Asia/Bangkok", "exclusiones.md",
                "offsite-geo-ledger.md", "--deliver", "exclusiones ok"):
        assert own not in customer, own


def test_the_customer_lane_ends_in_the_email_tool_and_never_writes_the_site():
    customer = CUSTOMER.read_text(encoding="utf-8")
    assert "geo_scout action 'context'" in customer and "geo_scout action 'send_brief'" in customer
    for writer in ("bl_site_publish", "write_file", "send_message", "curl"):
        assert writer not in customer, writer
