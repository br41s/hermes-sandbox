"""Social Shorts on WordPress: the done-ledger lives in the profile home, never on the site.

On bl-site the shorts agent marks a post by appending ``<!-- shorts:auto -->`` to its body.
On WordPress that would rewrite a post the owner wrote, so ``list_processed`` and
``mark_processed`` keep the record in ``<profile home>/site_ledgers/<agent>.json`` instead.
What these pin: neither action sends a single write to WordPress; only published posts
are offered, oldest first, even past the first pages of a large blog; and a broken ledger
fails loudly instead of reading as "nothing done" (which would redo every post).
"""

import json

import pytest

from tests.tools.test_site_adapters_wordpress_fork import SITE, FakeWP, call, wire
from tools.site_adapters import ledger


@pytest.fixture
def env(monkeypatch):
    values = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE,
              "WP_USERNAME": "agentes", "WP_APP_PASSWORD": "abcd efgh ijkl mnop"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    return values


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "get_hermes_home", lambda: tmp_path)
    return tmp_path


def _posts(*ids):
    return [{"id": i, "slug": f"post-{i}", "title": {"rendered": f"Post {i}"},
             "link": f"https://tienda.example/post-{i}/"} for i in ids]


def _no_writes(fake):
    assert [c for c in fake.calls if c["method"] != "GET"] == []


def test_list_processed_offers_published_posts_oldest_first(env, home, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("GET", "/wp/v2/posts"): _posts(3, 5, 9)}))
    result = call(action="list_processed", author="shorts")
    assert result["success"] and result["processed_count"] == 0
    assert [p["id"] for p in result["unprocessed"]] == [3, 5, 9]
    assert result["unprocessed"][0]["url"] == "https://tienda.example/post-3/"
    (request,) = fake.sent("GET", "/wp/v2/posts")
    assert request["query"]["status"] == "publish", "the owner's drafts are not the agent's to use"
    assert (request["query"]["orderby"], request["query"]["order"]) == ("date", "asc")
    _no_writes(fake)


def test_mark_processed_records_in_the_profile_home_and_writes_nothing(env, home, monkeypatch):
    post = {"id": 5, "slug": "post-5", "status": "publish", "title": {"raw": "Post 5"},
            "content": {"raw": "<p>Texto del dueño</p>"}}
    fake = wire(monkeypatch, FakeWP({("GET", "/wp/v2/posts/5"): post,
                                     ("GET", "/wp/v2/posts"): _posts(3, 5, 9)}))
    result = call(action="mark_processed", post_id="5", author="shorts")
    assert result["success"] and result["processed_count"] == 1
    assert "Nothing was written to the site" in result["note"]
    stored = json.loads((home / "site_ledgers" / "shorts.json").read_text(encoding="utf-8"))
    assert stored["posts"]["5"]["slug"] == "post-5"
    _no_writes(fake)

    again = call(action="mark_processed", post_id="5", author="shorts")
    assert again["processed_count"] == 1, "marking twice is harmless"
    assert [p["id"] for p in call(action="list_processed", author="shorts")["unprocessed"]] == [3, 9]
    _no_writes(fake)


def test_a_large_blog_pages_on_past_the_posts_already_done(env, home, monkeypatch):
    for i in range(1, 101):
        ledger.record("shorts", i, f"post-{i}", None)
    pages = {"1": _posts(*range(1, 101)), "2": _posts(101, 102)}

    def answer(request):
        return pages[request["query"]["page"]]

    class Paged(FakeWP):
        def __call__(self, method, url, headers, body):
            status, _headers, raw = super().__call__(method, url, headers, body)
            return status, {"X-WP-TotalPages": "2"}, raw

    fake = wire(monkeypatch, Paged({("GET", "/wp/v2/posts"): answer}))
    result = call(action="list_processed", author="shorts")
    assert [p["id"] for p in result["unprocessed"]] == [101, 102]
    assert result["processed_count"] == 100
    assert len(fake.sent("GET", "/wp/v2/posts")) == 2


@pytest.mark.parametrize("author", [None, "", "../soul", "Shorts", "a/b"])
def test_the_ledger_needs_a_plain_agent_name(env, home, monkeypatch, author):
    fake = wire(monkeypatch, FakeWP())
    result = call(action="list_processed", author=author)
    assert "author" in result["error"]
    assert not (home / "site_ledgers").exists()
    assert fake.calls == []


def test_a_broken_ledger_fails_loudly_instead_of_redoing_every_post(env, home, monkeypatch):
    (home / "site_ledgers").mkdir()
    (home / "site_ledgers" / "shorts.json").write_text("{not json", encoding="utf-8")
    wire(monkeypatch, FakeWP({("GET", "/wp/v2/posts"): _posts(1)}))
    result = call(action="list_processed", author="shorts")
    assert "not a ledger file" in result["error"]

