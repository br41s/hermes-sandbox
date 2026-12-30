"""``add_agents``: a second order for a site that already has agents adds jobs, nothing else.

The profile's ``.env`` is its running agents' too: its credentials, OpenRouter key and publish
mode stay, and only a key the new agents need and the file lacks is appended. Its running jobs
are untouched (their cached prompts stay valid). On WordPress only the profile's own user may
add agents, since they run on the owner's OpenRouter key.
"""
from pathlib import Path

import pytest

import scripts.provision_bl_client as mod
from scripts.provision_bl_client import AGENT_SOURCES, AddRefused, add_agents, provision
from tests.private_prompts import stand_ins


@pytest.fixture(autouse=True)
def private_prompts(tmp_path_factory, monkeypatch):
    return stand_ins(tmp_path_factory.mktemp("privado"), monkeypatch)


@pytest.fixture
def rental(tmp_path, monkeypatch, private_prompts):
    """A bl-site rental running Website Maintenance, as ``provision`` leaves it."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(mod, "add_refusal", lambda present, new, platform: None)
    result = provision(slug="bl-acme", client_name="Acme", site_url="https://acme.example", panel_password="pw",
                       openrouter_key="sk-or-client", agents=["maintenance"], skip_key_check=True,
                       report_email="ana@acme.example")
    return result


def _jobs(profile_dir):
    import cron.jobs as cron_jobs

    with cron_jobs.use_cron_store(Path(profile_dir)):
        return cron_jobs.load_jobs()


def test_adding_an_agent_creates_its_job_and_leaves_the_running_one_alone(rental):
    before = _jobs(rental["profile_dir"])
    env_before = Path(rental["env_path"]).read_text(encoding="utf-8")
    result = add_agents("bl-acme", ["gap-hunter"], client_name="Acme", skip_key_check=True)
    after = _jobs(rental["profile_dir"])
    assert result["profile"] == "bl-acme" and result["added_to_existing"] is True
    assert [j for j in after if j["id"] == before[0]["id"]] == before  # byte for byte the same job
    (new,) = [j for j in after if j["id"] != before[0]["id"]]
    assert new["prompt_source"] == AGENT_SOURCES["gap-hunter"][0]
    env_after = Path(rental["env_path"]).read_text(encoding="utf-8")
    assert env_after.startswith(env_before)  # only the first writer's weekly cap and its start date are new
    assert [line.partition("=")[0] for line in env_after.removeprefix(env_before).splitlines()] == [
        "SITE_POSTS_PER_WEEK", "SITE_START_DATE"]


def _env(rental):
    lines = Path(rental["env_path"]).read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


def test_a_second_writer_adds_its_pace_to_the_sites_total(rental):
    add_agents("bl-acme", ["gap-hunter"], client_name="Acme", skip_key_check=True, runs_per_week=2)
    env_path = Path(rental["env_path"])
    env_path.write_text(env_path.read_text(encoding="utf-8").replace(
        f"SITE_START_DATE={_env(rental)['SITE_START_DATE']}", "SITE_START_DATE=2026-01-01"), encoding="utf-8")
    add_agents("bl-acme", ["product-articles"], client_name="Acme", skip_key_check=True, runs_per_week=1,
               topics=["Papelería"])
    env = _env(rental)
    assert env["SITE_POSTS_PER_WEEK"] == "3" and env["SITE_START_DATE"] == "2026-01-01"
    assert env_path.read_text(encoding="utf-8").count("SITE_POSTS_PER_WEEK=") == 1
    assert "Papelería" in (Path(rental["profile_dir"]) / "site_topics.json").read_text(encoding="utf-8")


def test_a_rental_from_before_the_cap_is_never_throttled_by_a_new_writer(rental):
    add_agents("bl-acme", ["gap-hunter"], client_name="Acme", skip_key_check=True)
    env_path = Path(rental["env_path"])
    env_path.write_text("".join(line for line in env_path.read_text(encoding="utf-8").splitlines(True)
                                if not line.startswith("SITE_")), encoding="utf-8")
    add_agents("bl-acme", ["product-articles"], client_name="Acme", skip_key_check=True)
    assert "SITE_POSTS_PER_WEEK" not in _env(rental)


def test_an_agent_that_writes_no_posts_leaves_the_cap_alone(rental):
    add_agents("bl-acme", ["seo"], client_name="Acme", skip_key_check=True)
    assert "SITE_POSTS_PER_WEEK" not in _env(rental)


def test_the_policy_sees_what_the_profile_already_runs(rental, monkeypatch):
    seen = []
    monkeypatch.setattr(mod, "add_refusal", lambda present, new, platform: seen.append((present, new, platform)))
    add_agents("bl-acme", ["seo"], client_name="Acme", skip_key_check=True)
    assert seen == [({"maintenance"}, ["seo"], "bl-site")]


def test_a_refusal_creates_nothing(rental, monkeypatch):
    monkeypatch.setattr(mod, "add_refusal", lambda present, new, platform: "already_present")
    with pytest.raises(AddRefused) as refused:
        add_agents("bl-acme", ["maintenance"], client_name="Acme", skip_key_check=True)
    assert refused.value.code == "already_present"
    assert len(_jobs(rental["profile_dir"])) == 1


def test_a_missing_key_is_appended_and_a_present_one_never_replaced(rental):
    env_path = Path(rental["env_path"])
    add_agents("bl-acme", ["geo-scout", "shorts"], client_name="Acme Shop", skip_key_check=True,
               pexels_key="px-new", report_email="otra@acme.example")
    text = env_path.read_text(encoding="utf-8")
    assert "PEXELS_API_KEY=px-new" in text and "FAL_KEY" not in text and "CUSTOMER_NAME=Acme Shop" in text
    assert "MAINT_REPORT_EMAIL=ana@acme.example" in text and "otra@acme.example" not in text
    assert text.count("OPENROUTER_API_KEY=") == 1 and "OPENROUTER_API_KEY=sk-or-client" in text


def test_a_writer_added_to_a_draft_profile_brings_the_mail_keys(rental):
    env_path = Path(rental["env_path"])
    env_path.write_text(env_path.read_text(encoding="utf-8").replace("MAINT_REPORT_EMAIL=ana@acme.example\n", "")
                        + "SITE_PUBLISH_MODE=draft\n", encoding="utf-8")
    add_agents("bl-acme", ["gap-hunter"], client_name="Acme Shop", skip_key_check=True,
               report_email="ana@acme.example", customer_lang="en")
    text = env_path.read_text(encoding="utf-8")
    assert "MAINT_REPORT_EMAIL=ana@acme.example" in text
    assert "CUSTOMER_NAME=Acme Shop" in text and "CUSTOMER_LANG=en" in text


def test_shorts_needs_no_pexels_key(rental):
    """Mixkit's free footage needs no key: Social Shorts is added with OpenRouter alone."""
    add_agents("bl-acme", ["shorts"], client_name="Acme", skip_key_check=True)
    assert len(_jobs(rental["profile_dir"])) == 2
    assert "PEXELS_API_KEY" not in Path(rental["env_path"]).read_text(encoding="utf-8")


def test_drop_refused_adds_what_it_can_and_names_the_rest(rental, monkeypatch):
    monkeypatch.setattr(mod, "add_refusal", lambda present, new, platform: "already_present" if set(new) & present else None)
    result = add_agents("bl-acme", ["maintenance", "geo-scout"], client_name="Acme", skip_key_check=True,
                        drop_refused=True)
    assert result["dropped"] == {"maintenance": "already_present"}
    assert len(_jobs(rental["profile_dir"])) == 2


def test_drop_refused_with_nothing_left_adds_nothing(rental, monkeypatch):
    monkeypatch.setattr(mod, "add_refusal", lambda present, new, platform: "already_present" if set(new) & present else None)
    result = add_agents("bl-acme", ["maintenance"], client_name="Acme", skip_key_check=True, drop_refused=True)
    assert result["jobs"] == [] and result["dropped"] == {"maintenance": "already_present"}
    assert len(_jobs(rental["profile_dir"])) == 1


def test_a_profile_without_a_site_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "profiles" / "team").mkdir(parents=True)
    with pytest.raises(AddRefused) as refused:
        add_agents("team", ["seo"], client_name="X", skip_key_check=True)
    assert refused.value.code == "no_profile"


def test_on_wordpress_only_the_profiles_own_user_adds_agents(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(mod, "add_refusal", lambda present, new, platform: None)
    home = tmp_path / "profiles" / "bl-wp"
    home.mkdir(parents=True)
    (home / ".env").write_text("BL_SITE_URL=https://wp.example\nSITE_PLATFORM=wordpress\nWP_USERNAME=ana\n"
                               "WP_APP_PASSWORD=x\nOPENROUTER_API_KEY=sk-or\n")
    with pytest.raises(AddRefused) as refused:
        add_agents("bl-wp", ["seo"], client_name="X", wp_user="editor", skip_key_check=True)
    assert refused.value.code == "not_owner" and _jobs(home) == []
    add_agents("bl-wp", ["seo"], client_name="X", wp_user="ana", skip_key_check=True)
    assert [j["prompt_source"] for j in _jobs(home)] == ["onsite-seo/wordpress-seo-agent.prompt"]


@pytest.mark.parametrize(("present", "new", "expected"), [
    ({"maintenance"}, ["seo"], None),
    ({"maintenance"}, ["seo", "maintenance"], "already_present"),
    (set(), ["seo", "seo"], "already_present"),
    ({"maintenance"}, ["site-setup"], "site_setup_on_live_site"),
    ({"site-setup"}, ["onboarding-content"], "exclusive_agents"),
    ({"maintenance"}, ["onboarding-content"], "needs_old_site"),
])
def test_the_refusal_policy(present, new, expected):
    assert mod.add_refusal(present, new, "bl-site") == expected
