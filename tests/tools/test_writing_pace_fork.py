"""One cap of new posts per site, and the focus the writing agents read (writing_pace.py).

What these pin: the cap is the site's and is enforced by the tool on both platforms; the first
two months never go over two a week; a rental from before the cap keeps working uncapped; and
a post that exists is never reported as failed because it could not be counted.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from tools import bl_site_publish_tool as publish
from tools.site_adapters import ledger, writing_pace
from tools.site_adapters import wordpress as wp
from tools.site_adapters import wordpress_publish as wpp

SITE = "https://cliente.example"
NOW = datetime(2026, 12, 21, 3, 1, tzinfo=UTC)
LONG_BODY = " ".join(["palabra"] * publish.MIN_BLOG_POST_WORDS)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A profile home, its ``.env`` as a dict, and a fixed clock."""
    values = {"SITE_POSTS_PER_WEEK": "3", "SITE_START_DATE": "2026-01-01"}
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    monkeypatch.setattr(writing_pace, "hermes_now", lambda: NOW)
    return values


def published(home, *ages):
    """A ledger with one post per age, in days before NOW."""
    folder = home / ledger.LEDGER_DIR
    folder.mkdir(exist_ok=True)
    posts = {str(i): {"slug": f"p{i}", "title": "T", "marked_at": (NOW - timedelta(days=age)).isoformat()}
             for i, age in enumerate(ages)}
    (folder / f"{writing_pace.LEDGER}.json").write_text(json.dumps({"agent": "x", "posts": posts}), encoding="utf-8")


def test_the_cap_counts_the_last_seven_days_only(env, tmp_path):
    published(tmp_path, 0, 6, 7, 30)
    state = writing_pace.pace()
    assert state["max_new_posts_per_week"] == 3 and state["new_posts_last_7_days"] == 2
    assert state["can_publish_new_post"] is True and writing_pace.refusal() is None
    published(tmp_path, 0, 3, 6)
    assert "limit is 3" in writing_pace.refusal() and "[SILENT]" in writing_pace.refusal()


def test_a_weekly_job_is_not_refused_for_running_minutes_earlier(env, tmp_path):
    env["SITE_POSTS_PER_WEEK"] = "1"
    published(tmp_path, 7 - 19 / 1440)  # last Monday at 03:20, and it is Monday 03:01
    assert writing_pace.refusal() is None


@pytest.mark.parametrize(("start", "cap", "until"), [
    ("2026-12-21", 2, "2027-02-18"),
    ("2026-10-23", 2, "2026-12-21"),  # the 60th day is still in
    ("2026-10-22", 7, None),
])
def test_the_first_two_months_never_go_over_two(env, start, cap, until):
    env.update(SITE_POSTS_PER_WEEK="7", SITE_START_DATE=start)
    state = writing_pace.pace()
    assert (state["max_new_posts_per_week"], state["soft_start_until"]) == (cap, until)


def test_the_soft_start_never_raises_a_smaller_choice(env):
    env.update(SITE_POSTS_PER_WEEK="1", SITE_START_DATE="2026-12-21")
    assert writing_pace.weekly_cap() == 1


def test_a_rental_from_before_the_cap_has_none(env, tmp_path):
    env.clear()
    published(tmp_path, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    assert writing_pace.weekly_cap() is None and writing_pace.refusal() is None


def test_a_broken_cap_reads_as_the_careful_one(env):
    env["SITE_POSTS_PER_WEEK"] = "muchos"
    assert writing_pace.weekly_cap() == writing_pace.SOFT_START_MAX


def test_topics_are_trimmed_deduplicated_and_capped():
    raw = "- Reparación de bicicletas\n\n reparación   de bicicletas \n• Eléctricas\n3\n4\n5\n6"
    assert writing_pace.clean_topics(raw) == ["Reparación de bicicletas", "Eléctricas", "3", "4", "5"]
    assert writing_pace.clean_topics(None) == [] and writing_pace.clean_topics("a" * 500) == ["a" * 100]


# ── The tool enforces it ────────────────────────────────────────────────────

@pytest.fixture
def bl_site(env, monkeypatch):
    calls = []
    monkeypatch.setattr(publish, "_get_site_credentials", lambda: (SITE, "pw"))
    monkeypatch.setattr(publish, "_get_jwt", lambda _u, _p: "jwt")
    monkeypatch.setattr(publish, "_http_json", lambda method, url, body=None, token=None: (
        calls.append((method, url)) or {"id": 40 + len(calls), "slug": "s"}))
    return calls


def call(**kwargs):
    return json.loads(publish.bl_site_publish(**kwargs))


def test_the_post_over_the_cap_never_reaches_the_site(bl_site, env, tmp_path, monkeypatch):
    env["SITE_POSTS_PER_WEEK"] = "1"
    monkeypatch.setattr(writing_pace, "hermes_now", lambda: datetime.now(UTC))
    assert "error" not in call(action="create_blog_post", title="Uno", content=LONG_BODY)
    sent = list(bl_site)
    assert "limit is 1" in call(action="create_blog_post", title="Dos", content=LONG_BODY)["error"]
    assert bl_site == sent, "refused before any request"


def test_a_post_that_cannot_be_counted_is_still_reported_as_created(bl_site, monkeypatch):
    monkeypatch.setattr(ledger, "record", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    assert "error" not in call(action="create_blog_post", title="Uno", content=LONG_BODY)


def test_wordpress_shares_the_same_cap(env, tmp_path, monkeypatch):
    env.update(SITE_PLATFORM="wordpress", BL_SITE_URL=SITE, WP_USERNAME="a", WP_APP_PASSWORD="b",
               SITE_POSTS_PER_WEEK="1")
    monkeypatch.setattr(writing_pace, "hermes_now", lambda: datetime.now(UTC))
    posted = []

    def transport(method, url, headers, body):
        if method == "POST" and url.endswith("/wp/v2/posts"):
            posted.append(url)
            return 201, {}, json.dumps({"id": 9, "slug": "uno", "status": "publish", "link": f"{SITE}/uno"}).encode()
        answer = {"id": 1, "capabilities": {"edit_posts": True, "publish_posts": True}} if "users/me" in url else (
            {"name": "T", "home": SITE, "namespaces": ["wp/v2"]} if url.rstrip("/").endswith("/wp-json") else [])
        return 200, {"X-WP-TotalPages": "1"}, json.dumps(answer).encode()

    real = wp.site_from_profile
    monkeypatch.setattr(wpp, "site_from_profile", lambda: real(transport=transport))
    assert "error" not in call(action="create_blog_post", title="Uno", content=LONG_BODY)
    assert "limit is 1" in call(action="create_blog_post", title="Dos", content=LONG_BODY)["error"]
    assert len(posted) == 1


@pytest.mark.parametrize("platform", ["bl-site", "wordpress"])
def test_site_focus_reads_the_profile_and_never_the_site(env, tmp_path, monkeypatch, platform):
    env.update(SITE_PLATFORM=platform, BL_SITE_URL=SITE, BL_SITE_PANEL_PASSWORD="pw")
    for name in ("_get_jwt", "_http_json"):
        monkeypatch.setattr(publish, name, lambda *_a, **_k: pytest.fail("a site request"))
    empty = call(action="site_focus")
    assert empty["success"] is True and empty["topics"] is None and empty["google"] is None
    writing_pace.write_topics(tmp_path, ["Reparación"])
    google = {"measured_at": "2026-12-21", "pages": [{"url": f"{SITE}/a", "impressions": 9, "searches": ["x"]}]}
    (tmp_path / writing_pace.GOOGLE_FILE).write_text(json.dumps(google), encoding="utf-8")
    full = call(action="site_focus")
    assert full["topics"] == ["Reparación"] and full["google"] == google
    assert full["pace"]["max_new_posts_per_week"] == 3
    (tmp_path / writing_pace.GOOGLE_FILE).write_text("{broken", encoding="utf-8")
    assert call(action="site_focus")["google"] is None
