"""A rented tenant's OpenRouter images are billed to its own key, or not made at all (fork).

Rentals without a FAL key generate images through the OpenRouter plugin (boot_reconcile keeps
``image_gen.provider: openrouter`` on them; provisioning writes it too since 2026-12-16). The
gateway's launch profile is BigLobster's, with BigLobster's ``OPENROUTER_API_KEY`` in the process
env. Under multiplex a routed profile's scope is its own ``.env`` only, so:

- a tenant with its own key signs every image request with it, with ``data_collection: deny``;
- a tenant without one has no backend: ``is_available()`` is False and ``generate`` refuses
  before any request, never falling back to the launch profile's key.
"""

from __future__ import annotations

import pytest

_LAUNCH_KEY = "sk-or-BIGLOBSTER"
_TENANT_KEY = "sk-or-tenant-own"


class _Sent(Exception):
    """Raised by the recording ``post_json`` so no request ever leaves the test."""


@pytest.fixture
def homes(tmp_path, monkeypatch):
    from agent import secret_scope

    root = tmp_path / ".hermes"
    paid = root / "profiles" / "bl-paid"
    keyless = root / "profiles" / "bl-keyless"
    for home in (root, paid, keyless):
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.yaml").write_text(
            "provider_routing:\n  data_collection: deny\nimage_gen:\n  provider: openrouter\n",
            encoding="utf-8")
    (root / ".env").write_text(f"OPENROUTER_API_KEY={_LAUNCH_KEY}\n", encoding="utf-8")
    (paid / ".env").write_text(f"BL_SITE_URL=https://paid.example\nOPENROUTER_API_KEY={_TENANT_KEY}\n",
                               encoding="utf-8")
    (keyless / ".env").write_text("BL_SITE_URL=https://keyless.example\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.setenv("OPENROUTER_API_KEY", _LAUNCH_KEY)  # exported at gateway start
    for name in ("OPENROUTER_BASE_URL", "OPENAI_BASE_URL", "OPENAI_API_KEY",
                 "OPENROUTER_IMAGE_MODEL", "OPENROUTER_IMAGE_FALLBACK_MODEL"):
        monkeypatch.delenv(name, raising=False)
    was_active = secret_scope.is_multiplex_active()
    secret_scope.set_multiplex_active(True)
    try:
        yield {"paid": paid, "keyless": keyless}
    finally:
        secret_scope.set_multiplex_active(was_active)


@pytest.fixture
def sent(monkeypatch):
    import plugins.image_gen.openrouter as plugin

    calls: list[dict] = []

    def _record(url, *, headers, payload, **_kw):
        calls.append({"url": url, "headers": headers, "payload": payload})
        raise _Sent

    monkeypatch.setattr(plugin, "post_json", _record)
    return calls


def _provider():
    from plugins.image_gen.openrouter import OpenRouterCompatImageProvider

    # Chat surface only: no Image API catalog fetch (network) in a unit test.
    return OpenRouterCompatImageProvider(
        provider_name="openrouter", display_name="OpenRouter", runtime_name="openrouter",
        config_key="openrouter", model_env_var="OPENROUTER_IMAGE_MODEL", setup_schema=None)


def test_a_tenant_signs_its_images_with_its_own_key_and_deny(homes, sent):
    from agent.runtime_scope import bind_profile_scope

    with bind_profile_scope(homes["paid"], hydrate_secrets=False):
        provider = _provider()
        assert provider.is_available()
        with pytest.raises(_Sent):
            provider.generate("a bicycle shop", model="google/gemini-3-pro-image")

    (call,) = sent
    assert call["headers"]["Authorization"] == f"Bearer {_TENANT_KEY}"
    assert call["payload"]["provider"]["data_collection"] == "deny"


def test_a_tenant_without_a_key_refuses_and_never_uses_the_launch_key(homes, sent):
    from agent.runtime_scope import bind_profile_scope

    with bind_profile_scope(homes["keyless"], hydrate_secrets=False):
        provider = _provider()
        assert not provider.is_available()
        result = provider.generate("a bicycle shop", model="google/gemini-3-pro-image")

    assert result["success"] is False
    assert result["error_type"] == "missing_api_key"
    assert sent == []


def test_the_service_image_model_wins_over_a_profile_pin_in_a_tenant_scope(homes, monkeypatch):
    """Why boot no longer writes an image model into profiles: under multiplex the plugin reads
    ``OPENROUTER_IMAGE_MODEL`` from the process env first, so a per-profile pin never runs."""
    from agent.runtime_scope import bind_profile_scope

    (homes["paid"] / "config.yaml").write_text(
        "image_gen:\n  provider: openrouter\n  model: fal-ai/bytedance/seedream/v4/text-to-image\n"
        "  openrouter:\n    model: x-ai/grok-imagine-image-quality\n", encoding="utf-8")
    monkeypatch.setenv("OPENROUTER_IMAGE_MODEL", "microsoft/mai-image-2.7-flash")
    with bind_profile_scope(homes["paid"], hydrate_secrets=False):
        assert _provider()._resolve_model_chain() == ["microsoft/mai-image-2.7-flash"]
