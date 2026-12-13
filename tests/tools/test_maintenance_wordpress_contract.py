"""The WordPress Website Maintenance lane (scripts/provision_bl_client.py
WORDPRESS_AGENT_SOURCES["maintenance"]) against the bl-site one and against the tool.

A cron agent reads only its frozen prompt, so these pin what it is told:

* the paragraphs that describe the product, not the platform, word for word with the
  bl-site prompt, so the two lanes cannot drift apart on honesty or the monthly stamp;
* checks only: no write tool, no shell; forms and orders checked without a test submission
  or an order, and the agent is told so;
* the customer e-mails are the tool's, word for word the same instructions in both lanes;
* every field its table names is one ``wordpress_health.run_check`` returns (or the tool
  adds), and every sign-in problem the tool can name has its instruction.
"""

import re
from pathlib import Path

from scripts.provision_bl_client import AGENT_SOURCES, REPO_ROOT, WORDPRESS_AGENT_SOURCES
from tests.tools.test_site_adapters_wordpress_health_fork import FakeWP, check, pages_for, recent
from tools import maintenance_report
from tools.site_adapters import wordpress_critical as wpc
from tools.site_adapters import wordpress_health as wph

BL_SITE = Path(REPO_ROOT, AGENT_SOURCES["maintenance"][0]).read_text(encoding="utf-8")
WORDPRESS = Path(REPO_ROOT, WORDPRESS_AGENT_SOURCES["maintenance"][0]).read_text(encoding="utf-8")

# (start, end) markers of each passage the two lanes must share exactly.
SHARED = (
    ("[IMPORTANT: You are running as a scheduled cron job.", "\n\n"),
    ("Si hubo CUALQUIER incidencia de disponibilidad", "\n\n"),
    ("Después de redactarlo, llama a `bl_site_health`", "\n\n"),
    ("Nota honesta sobre el nº 1", "\n\n"),
    ("## LA REVISIÓN NO LA HACES TÚ — la hace `bl_site_health`", "Lo que devuelve"),
    ("## LOS CORREOS AL CLIENTE LOS ENVÍA LA HERRAMIENTA", "## CUÁNDO CALLAR"),
)

# Keys the tool adds around run_check (bl_site_health_tool._wordpress_check).
TOOL_KEYS = {"history", "report_due", "report_period", "daily_critical", "customer_emails"}


def _section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin + len(start))]


def test_the_shared_passages_are_word_for_word():
    for start, end in SHARED:
        assert _section(WORDPRESS, start, end) == _section(BL_SITE, start, end), start


def test_checks_only_no_write_tool_and_no_shell():
    _source, _display, kind, toolsets = WORDPRESS_AGENT_SOURCES["maintenance"]
    assert kind == "daily"
    assert set(toolsets) == {"bl_site_health", "todo"}
    for writer in ("bl_site_publish", "update_blog_post", "update_page_text", "upload_image", "/api/"):
        assert writer not in WORDPRESS, writer
    assert "daily_tests" not in WORDPRESS, "there is no form or order test mode on WordPress"
    assert "solo de revisión" in WORDPRESS
    assert "no\nmandamos mensajes de prueba" in WORDPRESS and "ni hacemos pedidos" in WORDPRESS


def test_every_field_in_the_table_is_one_the_tool_returns():
    report = check(FakeWP(posts=recent()), pages_for(recent()))
    table = re.findall(r"^\| `([a-z_]+)(?:\.[a-z_]+)?`", WORDPRESS, re.MULTILINE)
    assert len(table) >= 10
    assert set(table) <= set(report) | TOOL_KEYS


def test_every_sign_in_problem_has_an_instruction():
    for problem in {*wph._AUTH_PROBLEMS.values(), "rest_api_unreachable"}:
        assert f"`{problem}`" in WORDPRESS, problem


def test_it_never_claims_an_update_is_pending():
    assert "No digas que hay actualizaciones pendientes" in WORDPRESS
    assert "Escritorio → Actualizaciones" in WORDPRESS
    for item in ("record_report", "report_due", "not_checked"):
        assert item in WORDPRESS


def test_every_critical_reason_the_tool_can_give_has_an_instruction():
    reasons = {"endpoint_down", "rest_blocked", "form_deleted", *wpc._ORDER_REASONS,
               "skipped", "unknown", "not_found", "tel", "mailto", "whatsapp", "missing"}
    for reason in reasons:
        assert f"`{reason}`" in WORDPRESS, reason
    assert set(wpc._FORM_REASONS) == {"endpoint_down", "rest_blocked", "form_deleted"}


def test_not_checked_no_longer_hides_the_daily_critical_points():
    report = check(FakeWP(posts=recent()), pages_for(recent()))
    assert "daily_form_and_order_tests" not in report["not_checked"]
    assert {"form_test_submissions", "placed_orders_and_payments"} <= set(report["not_checked"])


def test_both_lanes_name_every_email_error_the_tool_can_give():
    for code in (*maintenance_report.NOT_ATTEMPTED, "customer_emails"):
        assert f"`{code}`" in WORDPRESS and f"`{code}`" in BL_SITE, code
