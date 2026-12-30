"""bl-site-package's version, read with our token so its repo can be private."""

import io
import json
import urllib.error

import pytest

from hermes_cli import bl_package_version as bpv
from hermes_cli import bl_site_ops as ops


@pytest.fixture
def github(monkeypatch):
    """GitHub as it answers for a private repo: only ``good`` reads it, anonymous gets a 404."""
    seen = []
    for var in bpv.TOKEN_VARS:
        monkeypatch.delenv(var, raising=False)

    def urlopen(request, timeout=None):
        url = request if isinstance(request, str) else request.full_url
        auth = None if isinstance(request, str) else request.unredirected_hdrs.get("Authorization")
        seen.append((url, auth))
        if auth != "Bearer good":
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return io.BytesIO(json.dumps({"version": "1.60.0"}).encode())
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return seen


def test_a_private_repo_is_read_with_the_first_token_that_can(github, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "without-access")
    monkeypatch.setenv("HERMES_DEPLOY_DRIFT_GITHUB_TOKEN", "good")
    assert ops._package_version("main") == "1.60.0"
    assert [auth for _url, auth in github] == ["Bearer without-access", "Bearer good"]
    assert all(url.startswith("https://api.github.com/") for url, _auth in github)


def test_no_token_that_can_read_it_is_unknown_and_sends_none_to_the_public_address(github, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "without-access")
    assert ops._package_version("main") is None
    assert github[-1] == (ops.PACKAGE_JSON_URL.format(ref="main"), None)
