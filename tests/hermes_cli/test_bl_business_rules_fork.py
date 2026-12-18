"""WordPress business rules stored per rental profile (hermes_cli/bl_business_rules.py).

Normalization is shared with the bl-site panel and the lead bot: every text field is cut to its
limit and stripped of control characters, ``takes_orders`` is a strict boolean, and empty rules
leave no record behind. The state file sits under HERMES_HOME with mode 0600.
"""

import asyncio
import stat

import pytest

from hermes_cli import bl_business_rules as rules


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def test_normalize_cuts_each_field_at_its_limit_and_handles_accents():
    raw = {field: "x" * 5000 for field in rules.TEXT_FIELDS}
    raw["notes"] = "á" * 2000
    clean = rules.normalize(raw)
    assert set(clean) == set(rules.FIELDS)
    for field, limit in rules.LIMITS.items():
        assert len(clean[field]) == limit
    assert clean["notes"] == "á" * 1500


@pytest.mark.parametrize("value,expected", [
    (True, True), ("1", True), ("on", True), ("true", True), ("yes", True),
    (" ON ", True), ("True", True), ("0", False), ("", False), (None, False),
    (False, False), (1, False), (["true"], False), ("no", False),
])
def test_takes_orders_is_true_only_for_the_known_truthy_values(value, expected):
    assert rules.normalize({"takes_orders": value})["takes_orders"] is expected


def test_normalize_drops_control_characters_but_keeps_newlines_and_turns_non_strings_empty():
    clean = rules.normalize({
        "sells": "  caf\x00é\r\ny\x0b\x7f z  ",
        "payment": "uno\r\ndos\rtres",
        "handoff": 42,
        "never_promise": None,
        "orders_how": ["no"],
    })
    assert clean["sells"] == "café\ny z"
    assert clean["payment"] == "uno\ndos\ntres"
    assert clean["handoff"] == "" and clean["never_promise"] == "" and clean["orders_how"] == ""


def test_save_and_load_round_trip_and_state_file_is_0600(home):
    raw = {"sells": "  Café de especialidad  ", "takes_orders": "on", "payment": "Transferencia",
           "notes": "x" * 1700}
    saved = asyncio.run(rules.save("bl-tienda", raw, now=1700000000))
    assert saved["sells"] == "Café de especialidad" and saved["takes_orders"] is True
    assert len(saved["notes"]) == 1500
    loaded = rules.load("bl-tienda")
    assert loaded == saved
    assert "updated_at" not in loaded
    state = rules.rental._load_state(rules.FILENAME)
    assert state["profiles"]["bl-tienda"]["updated_at"] == 1700000000
    path = home / rules.FILENAME
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_saving_empty_rules_removes_the_record(home):
    asyncio.run(rules.save("bl-tienda", {"sells": "Café", "takes_orders": "yes"}))
    assert rules.load("bl-tienda") is not None
    assert asyncio.run(rules.save("bl-tienda", {"sells": "  ", "takes_orders": "no"})) is None
    assert rules.load("bl-tienda") is None
    assert "bl-tienda" not in (rules.rental._load_state(rules.FILENAME).get("profiles") or {})


@pytest.mark.parametrize("profile", ["default", "../x"])
def test_save_refuses_reserved_or_escaping_profile_names(home, profile):
    with pytest.raises(ValueError):
        asyncio.run(rules.save(profile, {"sells": "Café"}))
    assert not (home / rules.FILENAME).exists()


def test_load_of_a_missing_file_is_none(home):
    assert not (home / rules.FILENAME).exists()
    assert rules.load("bl-tienda") is None
