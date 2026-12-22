"""The rentable-agent catalog has to stay wired to real files.

A rental is sold before it is provisioned, so a typo'd prompt path or a missing
prompt file would surface as a paid client with a cron job that cannot run —
which is exactly the failure the schedule/one-shot split makes unrecoverable
for one-shot agents (they auto-remove after their single run).
"""

import json
from pathlib import Path

import pytest
import hermes_yaml as yaml

from scripts.provision_bl_client import (
    AGENT_MODEL_PINS,
    AGENT_SOURCES,
    AGENTS_REQUIRING_OLD_SITE,
    DAILY_ONLY_AGENTS,
    DEFAULT_MAINT_READY_HOUR,
    DEFAULT_MAINT_TZ,
    DEFAULT_RUNS_PER_WEEK,
    KeyValidationError,
    MUTUALLY_EXCLUSIVE_AGENTS,
    _write_config,
    article_runs,
    pick_maintenance_schedule,
    pick_stagger_schedule,
    provision,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("agent_key", sorted(AGENT_SOURCES))
def test_every_agent_prompt_file_exists(agent_key):
    source, display_name, schedule_kind, _toolsets = AGENT_SOURCES[agent_key]
    path = REPO_ROOT / source
    assert path.is_file(), f"{agent_key} points at a missing prompt: {source}"
    assert path.read_text(encoding="utf-8").strip()
    assert display_name
    assert schedule_kind in {"daily", "once"}


def test_maintenance_is_a_recurring_daily_agent():
    source, display_name, schedule_kind, _toolsets = AGENT_SOURCES["maintenance"]
    assert source == "maintenance/bl-site-package-maintenance.prompt"
    assert display_name == "Website Maintenance"
    # Availability and publish-drift checks are only meaningful checked often;
    # a one-shot or weekly cadence would let a site sit broken for days.
    assert schedule_kind == "daily"


def test_maintenance_needs_no_old_site_url():
    # It only ever reads the client's own site, so ordering it must never be
    # blocked on the client having had a previous website.
    assert "maintenance" not in AGENTS_REQUIRING_OLD_SITE
    assert "maintenance" not in MUTUALLY_EXCLUSIVE_AGENTS


def test_maintenance_is_staggered_off_peak_like_the_other_daily_agents():
    schedule = pick_stagger_schedule("bl-cliente-garcia", "maintenance")
    minute, hour, *rest = schedule.split()
    assert rest == ["*", "*", "*"]
    assert 2 <= int(hour) <= 5
    assert 0 <= int(minute) <= 59
    # Different agents for the same client must not all fire at once.
    assert schedule != pick_stagger_schedule("bl-cliente-garcia", "gap-hunter")


def test_runs_per_week_spreads_distinct_days_and_seven_is_daily():
    # Every agent can run daily (what we sell); a new client starts at 2 runs a
    # week because most businesses do better that way (CEO, 2026-11-01).
    assert DEFAULT_RUNS_PER_WEEK == 2
    daily = pick_stagger_schedule("bl-cliente-garcia", "gap-hunter", 7)
    assert daily == pick_stagger_schedule("bl-cliente-garcia", "gap-hunter")
    assert daily.split()[2:] == ["*", "*", "*"]
    for n in range(1, 7):
        minute, hour, dom, month, dow = pick_stagger_schedule("bl-cliente-garcia", "gap-hunter", n).split()
        days = [int(d) for d in dow.split(",")]
        assert (dom, month) == ("*", "*")
        assert len(set(days)) == n and all(0 <= d <= 6 for d in days)
        # Same minute and hour as the daily slot: only the days change.
        assert (minute, hour) == tuple(daily.split()[:2])
    two = [int(d) for d in pick_stagger_schedule("bl-cliente-garcia", "gap-hunter", 2).split()[4].split(",")]
    assert (two[1] - two[0]) % 7 in (3, 4)  # spread across the week, not back to back


def test_runs_per_week_out_of_range_is_refused():
    with pytest.raises(ValueError):
        pick_stagger_schedule("bl-cliente-garcia", "gap-hunter", 0)
    with pytest.raises(ValueError):
        pick_stagger_schedule("bl-cliente-garcia", "gap-hunter", 8)


def test_maintenance_ignores_runs_per_week():
    # Its daily run is the availability check itself; see the test above.
    assert DAILY_ONLY_AGENTS == {"maintenance"}


def test_pick_maintenance_schedule_lands_before_the_ready_hour():
    # The daily live tests must be in the client's inbox before staff arrive,
    # so the job runs in the hour before the ready hour, in a 15-minute window
    # that keeps clients from all firing at once.
    schedule = pick_maintenance_schedule("bl-cliente-garcia")
    minute, hour, dom, month, dow = schedule.split()
    assert (dom, month, dow) == ("*", "*", "*")
    assert hour == str(DEFAULT_MAINT_READY_HOUR - 1)
    assert 30 <= int(minute) <= 44
    # Deterministic per slug, and the hash still lets two clients differ.
    assert schedule == pick_maintenance_schedule("bl-cliente-garcia")
    minutes = {pick_maintenance_schedule(f"bl-cliente-{i}") for i in range(20)}
    assert len(minutes) > 1


@pytest.mark.parametrize("ready_hour", [0, 24])
def test_pick_maintenance_schedule_refuses_an_impossible_ready_hour(ready_hour):
    # 00:xx has no "hour before" inside the same day and 24:xx is not an hour.
    with pytest.raises(ValueError):
        pick_maintenance_schedule("bl-cliente-garcia", ready_hour)


def test_maintenance_prompt_states_its_boundaries():
    text = (REPO_ROOT / AGENT_SOURCES["maintenance"][0]).read_text(encoding="utf-8")
    # The price tier is only defensible if the scope stays closed: these are
    # the claims the prompt must keep making, in the same spirit as the
    # Site Launch prompt's "fuera del alcance del producto" rule.
    assert "bl_site_health" in text
    assert "fuera del alcance del producto" in text
    assert "record_report" in text
    # It must never claim to patch a shared codebase per client.
    assert "No puedes parchear dependencias" in text


# --- Product Sheet Writer: works from the feed, never from recall -----------


def test_product_sheets_is_a_recurring_daily_agent():
    source, display_name, schedule_kind, _toolsets = AGENT_SOURCES["product-sheets"]
    assert source == "product-sheets/bl-site-package-product-sheets.prompt"
    assert display_name == "Product Sheet Writer"
    # The queue is thousands of products long and a run takes seven, so this is
    # open-ended work: it stops on its own once every sellable product has a
    # sheet or a recorded reason for not having one.
    assert schedule_kind == "daily"


def test_product_sheets_per_run_count_fits_the_iteration_budget():
    # The prompt names how many products a run takes, and the agent follows it
    # exactly: on 2026-10-13 it closed 10 sheets in 85 of 90 iterations and the
    # incident watcher paged (its threshold is 95% of the cap). Over the prior
    # 20 days, 7 of 165 runs hit the 90 cap mid-product and lost that research.
    # Worst observed cost was ~11 iterations per product (403s, mismatches),
    # plus tool_describe and the final report. The count must leave a run that
    # finishes by choice, under the watcher's threshold, in the bad case.
    import re
    source = AGENT_SOURCES["product-sheets"][0]
    text = (REPO_ROOT / source).read_text(encoding="utf-8")
    match = re.search(r"completar \*\*(\d+) productos\*\*", text)
    assert match, "the prompt must state the per-run product count"
    per_run = int(match.group(1))
    worst_iterations_per_product = 11
    overhead = 2  # tool_describe at the start, the report at the end
    watcher_threshold = int(90 * 0.95)  # incidents.sweep RUNAWAY_FRACTION
    assert per_run * worst_iterations_per_product + overhead < watcher_threshold


def test_product_sheets_needs_no_old_site_url_and_no_extra_key():
    # It reads the client's own catalogue and the distributor feed behind it,
    # so ordering it must not depend on a previous website or a BYOK key.
    assert "product-sheets" not in AGENTS_REQUIRING_OLD_SITE
    assert "product-sheets" not in MUTUALLY_EXCLUSIVE_AGENTS


def test_product_sheets_is_staggered_off_peak_like_the_other_daily_agents():
    schedule = pick_stagger_schedule("bl-cliente-garcia", "product-sheets")
    _minute, hour, *rest = schedule.split()
    assert rest == ["*", "*", "*"]
    assert 2 <= int(hour) <= 5
    assert schedule != pick_stagger_schedule("bl-cliente-garcia", "gap-hunter")


def test_product_sheets_prompt_forbids_inventing_product_facts():
    text = (REPO_ROOT / AGENT_SOURCES["product-sheets"][0]).read_text(encoding="utf-8")
    # This is the whole safety case for letting a model write, unattended,
    # about thousands of products a client actually sells. A published false
    # specification is the one failure here that reaches a customer as a lie,
    # so the rule is pinned rather than left to survive future prompt edits.
    assert "No inventes un solo dato" in text
    # It must name the concrete temptations, not just the principle: the
    # failure mode is a model completing a product it half-recognises.
    assert "aunque creas conocer la marca" in text
    # Passing over a product must stay an acceptable outcome, or the model
    # will pad a sheet to avoid looking unproductive.
    assert "skip_sheet" in text


def test_product_sheets_prompt_requires_verifying_a_source_before_using_it():
    text = (REPO_ROOT / AGENT_SOURCES["product-sheets"][0]).read_text(encoding="utf-8")
    # An earlier version of this prompt banned web search outright, and a test
    # here pinned that ban. It was the wrong policy: the product exists to
    # enrich a sheet beyond what the distributor supplies, and the distributor
    # is not the only source of truth about a product it merely resells.
    #
    # What has to hold instead is that nothing external is used until the
    # identity gate has confirmed the page is about this exact article. The
    # gate returns no content at all on a rejection, so there is nothing to
    # quote — but the prompt must still send the agent through it.
    assert "web_search" in text
    assert "product_enrich" in text
    assert "verify" in text
    # The near-miss is the danger: same maker, same family, one letter apart.
    assert "se *parece*" in text or "se parece" in text


def test_product_sheets_prompt_forbids_scripting_the_tools():
    text = (REPO_ROOT / AGENT_SOURCES["product-sheets"][0]).read_text(encoding="utf-8")
    # A run under the research workflow wrote /opt/data/product_job.py and tried
    # to drive bl_site_product from Python: terminal refused the heredoc,
    # execute_code is blocked for cron jobs with no approver, and the pass
    # produced zero sheets. Describing a repetitive procedure invites a model to
    # automate it, so the prompt has to close that door explicitly.
    assert "No escribas scripts" in text
    assert "execute_code" in text
    # The wording moved when the batch became a one-at-a-time cursor; what has
    # to survive is that the prompt says work happens per product, not in bulk.
    assert "un producto cada vez" in text


def test_product_sheets_prompt_forbids_shrinking_a_sheet():
    text = (REPO_ROOT / AGENT_SOURCES["product-sheets"][0]).read_text(encoding="utf-8")
    # The first production run rewrote ten sheets to roughly half the length of
    # the text they replaced, because the prompt carried a 120-250 word cap.
    # Improving a sheet means it ends up more complete, never less.
    assert "nunca encoge" in text
    assert "más corta" in text
    # And the cap that caused it must not come back.
    assert "120 y 250 palabras" not in text


# --- Product Guide Agent: guides on the client's own catalogue ---------------


def test_product_guides_need_no_old_site_url():
    # It was first written to send traffic back to a distributor-hosted store;
    # it now works only from the client's own catalogue, so ordering it must
    # never depend on a previous website.
    assert "product-articles" not in AGENTS_REQUIRING_OLD_SITE
    text = (REPO_ROOT / AGENT_SOURCES["product-articles"][0]).read_text(encoding="utf-8")
    assert "OLD_SITE_URL" not in text


def test_product_guides_can_reach_the_tool_their_prompt_publishes_with():
    _source, display_name, schedule_kind, toolsets = AGENT_SOURCES["product-articles"]
    assert display_name == "Product Guide Agent"
    assert schedule_kind == "daily"
    # None meant the cron default, which has no bl_site_publish: the agent
    # could never have published a single guide.
    assert toolsets and "bl_site_publish" in toolsets


def test_product_guides_prompt_keeps_its_safety_rules():
    text = (REPO_ROOT / AGENT_SOURCES["product-articles"][0]).read_text(encoding="utf-8")
    # The CTA goes to the client's own product sheet, as an absolute URL.
    assert "{BL_SITE_URL}/productos/{slug}" in text
    # Prices and stock move several times a day; a static article must not
    # freeze them.
    assert "Precios y stock: no los escribas" in text
    # The site parses exactly this heading for FAQPage rich results.
    assert "## Preguntas frecuentes" in text
    # Posts go live with no review, so the run is capped.
    assert "UNA guía por ejecución" in text


def test_product_guides_prompt_asks_for_the_sections_good_guides_have():
    text = (REPO_ROOT / AGENT_SOURCES["product-articles"][0]).read_text(encoding="utf-8")
    # The quick verdict readers and AI answers lift, and per-product pros/cons
    # drawn from the product page.
    assert "**Si tienes prisa:**" in text
    assert "**Lo mejor:**" in text and "**A tener en cuenta:**" in text
    # Honest method: the guide compares specifications, nobody tested anything,
    # and it must never pretend otherwise.
    assert "«Cómo hemos elegido»" in text
    assert "Nunca digas ni insinúes que se han probado" in text
    # Sources are cited, and a competing shop is never one of them.
    assert "## Fuentes" in text
    assert "Nunca otra tienda" in text
    # Length band set by the CEO (2026-10-09, widened 2026-10-10 for five
    # products and the opinions section).
    assert "1500–3000 palabras" in text


def test_product_guides_prompt_photos_picks_and_opinions():
    text = (REPO_ROOT / AGENT_SOURCES["product-articles"][0]).read_text(encoding="utf-8")
    # Two fixed picks in a "how to choose" guide, on different products.
    assert "**La mejor (gama alta):**" in text
    assert "**La mejor calidad-precio:**" in text
    assert "**4 o 5 productos**" in text
    # Real catalogue photos, linked by their exact catalogue URL (the site keeps
    # an <img> only for /uploads/ or an exact catalogue image, bl-site-package
    # >= 1.19.0), never downloaded (the distributor's CDN refuses non-browser
    # fetches), sized to fit a phone, and never AI-generated.
    assert 'width="320"' in text
    assert "tal cual, sin cambiar ni un carácter" in text
    assert "No subas la foto con `upload_image`" in text
    assert "Nunca generes una foto de producto con `image_generate`" in text
    # Opinions are summarised in words only: no scores (CEO, 2026-10-10), the
    # exact model, negatives included, and the provenance line.
    assert "**Sin notas, sin estrellas, sin porcentajes.**" in text
    # The article names the kind of source, never the shop (no free advertising
    # for the client's competitors); the exact URLs go to the unpublished run
    # report so every summary stays auditable (CEO, 2026-10-10).
    assert "Di el **tipo** de fuente, nunca su nombre" in text
    assert "las URL exactas de donde salen" in text


def test_product_guides_prompt_buy_button_and_shop_only_links():
    text = (REPO_ROOT / AGENT_SOURCES["product-articles"][0]).read_text(encoding="utf-8")
    # The photo links to the product page and a buy button sits under it; the
    # site (bl-site-package >= 1.20.0) turns the button into the current price
    # or "Agotado · ver alternativas", so the agent never writes a price.
    assert '<a href="/productos/SLUG"><img src="IMAGE_URL"' in text
    assert '<a href="/productos/SLUG" class="guide-buy">Ver precio y comprar</a>' in text
    assert "nombre **en texto, sin enlace**" in text
    # Product links only ever lead to the client's shop (CEO, 2026-10-12): no
    # manufacturer, brand or other shop product pages, not even in Fuentes,
    # where only standards, public bodies and consumer associations are linked.
    assert "**Los productos solo se enlazan a la tienda.**" in text
    assert "**Solo se enlazan normas, organismos públicos y\n    asociaciones de consumidores**" in text
    assert "No\n     verificamos que procedan de compradores del producto." in text


# --- Social Shorts: Mixkit's free footage, a Pexels key only if given ---------


def test_shorts_is_a_recurring_daily_agent():
    source, display_name, schedule_kind, _toolsets = AGENT_SOURCES["shorts"]
    assert source == "shorts/bl-site-package-shorts.prompt"
    assert display_name == "Social Shorts"
    # Goes [SILENT] once every post carries the sentinel, so daily is safe.
    assert schedule_kind == "daily"


def test_shorts_needs_no_old_site_url():
    # It only reads the client's own blog.
    assert "shorts" not in AGENTS_REQUIRING_OLD_SITE
    assert "shorts" not in MUTUALLY_EXCLUSIVE_AGENTS


def test_ordering_shorts_without_a_pexels_key_provisions_on_mixkit(tmp_path, monkeypatch):
    """One key for the customer, OpenRouter's: no Pexels key, no PEXELS_API_KEY in the profile."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    result = provision(
        slug="bl-test-no-pexels",
        client_name="Test",
        site_url="https://client.example",
        panel_password="pw",
        openrouter_key="sk-or-client",
        agents=["shorts"],
        skip_key_check=True,
    )
    assert "PEXELS_API_KEY" not in _env(Path(result["env_path"]))


def test_pexels_key_is_not_read_from_the_environment(monkeypatch):
    """The CLI flag must not default to PEXELS_API_KEY in the environment.

    That default is the shared-key behaviour in disguise: omit the flag on a
    rental and the client's stock searches silently bill to BigLobster's
    200/hour. Provisioning has to be told the client's key explicitly.
    """
    import argparse
    import inspect

    import scripts.provision_bl_client as mod

    monkeypatch.setenv("PEXELS_API_KEY", "biglobster-shared-key")
    source = inspect.getsource(mod.main)
    assert 'os.environ.get("PEXELS_API_KEY")' not in source

    parser = argparse.ArgumentParser()
    # Re-declare exactly as main() does and confirm the default stays None.
    parser.add_argument("--pexels-key", default=None)
    assert parser.parse_args([]).pexels_key is None


# --- Translation Reviewer: review translated rows on a stronger model --------


def test_translation_reviewer_is_a_daily_agent_with_a_narrow_toolset():
    source, display_name, schedule_kind, toolsets = AGENT_SOURCES["translation-reviewer"]
    assert source == "translation/bl-site-package-translation-reviewer.prompt"
    assert display_name == "Translation Reviewer"
    # It reviews ONE translated post per run, so daily is safe; a single-
    # language site answers [SILENT] every run.
    assert schedule_kind == "daily"
    # `file` is its ledger; no web (it judges language, not facts) and no
    # terminal.
    assert toolsets == ["bl_site_publish", "file", "todo"]
    # It only reads the client's own blog and needs no BYOK key of its own.
    assert "translation-reviewer" not in AGENTS_REQUIRING_OLD_SITE


def _provision_with_model_checks(tmp_path, monkeypatch, agents, slug):
    """Provision with the key/model checks ON, but every validator stubbed out."""
    import scripts.provision_bl_client as mod

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for name, value in _SERVICE_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mod, "_validate_openrouter_key", lambda _key: None)
    validated = []
    monkeypatch.setattr(mod, "_validate_model_call", lambda _key, m: validated.append(m))
    result = provision(
        slug=slug, client_name="Acme", site_url="https://acme.example",
        panel_password="pw", openrouter_key="sk-or-test", agents=agents,
        skip_key_check=False,
    )
    return mod, result, validated


def test_the_reviewer_is_validated_on_and_pinned_to_its_stronger_model(tmp_path, monkeypatch):
    """The reviewer runs on a stronger model than the profile default, still on
    the client's key — and that model is proven callable before anything exists."""
    import cron.jobs as cron_jobs

    mod, result, validated = _provision_with_model_checks(
        tmp_path, monkeypatch, ["translation-reviewer"], "bl-reviewer"
    )

    assert mod.DEFAULT_MODEL in validated
    assert "moonshotai/kimi-k3.1-pro" in validated

    (created,) = result["jobs"]
    assert created["model"] == "moonshotai/kimi-k3.1-pro"
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        jobs = {j["id"]: j for j in cron_jobs.load_jobs()}
    job = jobs[created["job_id"]]
    assert job["model"] == "moonshotai/kimi-k3.1-pro"
    assert job["provider"] == "openrouter"


def test_an_agent_without_a_pin_validates_and_pins_nothing_extra(tmp_path, monkeypatch):
    """Only the pinned agent's model is validated; every other job follows the
    profile default."""
    import scripts.provision_bl_client as mod

    _mod, result, validated = _provision_with_model_checks(
        tmp_path, monkeypatch, ["gap-hunter"], "bl-gap"
    )

    assert validated == [mod.DEFAULT_MODEL]
    (created,) = result["jobs"]
    assert "model" not in created
    assert "provider" not in created


def test_a_pinned_model_that_fails_validation_stops_before_anything_is_created(tmp_path, monkeypatch):
    """A bad pin is the same guarantee the base model check gives: provisioning
    fails before the profile or any job exists."""
    import scripts.provision_bl_client as mod

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for name, value in _SERVICE_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mod, "_validate_openrouter_key", lambda _key: None)

    def _validate(_key, model):
        if model == "moonshotai/kimi-k3.1-pro":
            raise KeyValidationError("model not callable on this key")

    monkeypatch.setattr(mod, "_validate_model_call", _validate)

    with pytest.raises(KeyValidationError):
        provision(
            slug="bl-bad-pin", client_name="Acme", site_url="https://acme.example",
            panel_password="pw", openrouter_key="sk-or-test",
            agents=["translation-reviewer"], skip_key_check=False,
        )
    assert not (tmp_path / "profiles" / "bl-bad-pin").exists()


# --- Every rented profile is written with web.search_backend: ddgs (#174) ---
#
# Every profile _write_config() writes IS a rented tenant — it's only ever
# called from provision(), never for a BigLobster-owned profile — so this
# is unconditional, not gated on which agents were ordered. Belt to
# docker/cont-init.d/03-biglobster-config's boot-time reconcile (suspenders):
# this makes a brand-new client's FIRST job (as soon as 5 minutes after
# provisioning) correct immediately, without waiting for a container
# restart to backfill it.

def test_write_config_pins_ddgs_as_the_web_search_backend(tmp_path):
    _write_config(tmp_path, model="deepseek/deepseek-v4-flash")
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    # Never Exa for search — that's the leak this pin exists to prevent. search_backend is read
    # first and strictly (tools/web_tools.py _get_search_backend), so the boot's fleet-wide
    # `web.backend: exa`, which provisioning now writes too, never decides a tenant's search.
    assert cfg["web"]["search_backend"] == "ddgs"


# --- Stage 3 step 1.5: a new rental's jobs live in its own cron store ---------

_SERVICE_ENV = {
    "HERMES_MAX_ITERATIONS": "90",                       # INJECT: must arrive
    "HERMES_CRON_MAX_RUNTIME": "1800",                   # cron tuning: must arrive
    "EXA_API_KEY": "exa-BIGLOBSTER",                     # TENANT_EXCLUDE: never
    "OPENROUTER_API_KEY": "or-BIGLOBSTER",               # TENANT_EXCLUDE: client keeps its own
    "HERMES_LANGFUSE_PUBLIC_KEY": "pk-lf-BIGLOBSTER",    # TENANT_EXCLUDE: never
    "HERMES_LANGFUSE_SECRET_KEY": "sk-lf-BIGLOBSTER",
    "HERMES_RENTAL_LANGFUSE_PUBLIC_KEY": "pk-lf-RENTAL",
    "HERMES_RENTAL_LANGFUSE_SECRET_KEY": "sk-lf-RENTAL",
    "BL_SITE_AUTOMATION_KEY": "automation-SHARED",       # RENTAL_PASSTHROUGH: must arrive
    "TYPESAFE_API_KEY": "ts-SHARED",
}


def _provision_rental(tmp_path, monkeypatch, slug="bl-acme", **extra):
    import scripts.provision_bl_client as mod

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for name, value in _SERVICE_ENV.items():
        monkeypatch.setenv(name, value)
    return provision(
        slug=slug, client_name="Acme", site_url="https://acme.example", panel_password="pw",
        openrouter_key="sk-or-client", agents=["maintenance"], skip_key_check=True, **extra,
    )


def _env(path):
    from hermes_cli.fork_ext.boot_reconcile import _parse_env_lines
    return _parse_env_lines(path.read_text(encoding="utf-8"))


def test_a_new_rental_gets_its_jobs_in_its_own_store(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs

    result = _provision_rental(tmp_path, monkeypatch)
    profile_dir = Path(result["profile_dir"])
    with cron_jobs.use_cron_store(profile_dir):
        jobs = {j["id"]: j for j in cron_jobs.load_jobs()}
    (created,) = result["jobs"]
    assert created["job_id"] in jobs
    assert not jobs[created["job_id"]].get("profile"), "the old fork shape"
    assert jobs[created["job_id"]]["prompt_source"] == AGENT_SOURCES["maintenance"][0]
    # Nothing in BigLobster's own store.
    assert not (tmp_path / "cron" / "jobs.json").exists() or not cron_jobs.load_jobs()


def test_maintenance_job_is_scheduled_for_the_clients_timezone(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs

    result = _provision_rental(tmp_path, monkeypatch, slug="bl-maint-tz")
    (created,) = result["jobs"]
    # 05:3x in the client's own zone, so the TEST e-mails land before 06:00.
    assert created["timezone"] == DEFAULT_MAINT_TZ
    assert created["schedule"] == pick_maintenance_schedule("bl-maint-tz")
    minute, hour = created["schedule"].split()[:2]
    assert hour == str(DEFAULT_MAINT_READY_HOUR - 1)
    assert 30 <= int(minute) <= 44
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        jobs = {j["id"]: j for j in cron_jobs.load_jobs()}
    assert jobs[created["job_id"]]["timezone"] == DEFAULT_MAINT_TZ
    # The tool reads the zone from the profile .env when the job runs.
    assert _env(Path(result["env_path"]))["MAINT_TZ"] == DEFAULT_MAINT_TZ


def test_a_new_rental_env_is_synced_like_a_boot_would(tmp_path, monkeypatch):
    result = _provision_rental(tmp_path, monkeypatch)
    env = _env(Path(result["env_path"]))
    assert env["HERMES_MAX_ITERATIONS"] == "90"
    assert env["HERMES_CRON_MAX_RUNTIME"] == "1800"
    assert env["OPENROUTER_API_KEY"] == "sk-or-client"
    assert "EXA_API_KEY" not in env
    assert env["HERMES_LANGFUSE_PUBLIC_KEY"] == "pk-lf-RENTAL"
    assert env["HERMES_LANGFUSE_SECRET_KEY"] == "sk-lf-RENTAL"
    assert env["LANGFUSE_PUBLIC_KEY"] == "" and env["LANGFUSE_SECRET_KEY"] == ""
    assert env["BL_SITE_AUTOMATION_KEY"] == "automation-SHARED"
    assert env["TYPESAFE_API_KEY"] == "ts-SHARED"
    assert "BIGLOBSTER" not in Path(result["env_path"]).read_text(encoding="utf-8")


def test_the_next_boot_changes_nothing_in_a_new_rental_env(tmp_path, monkeypatch):
    """Parity: provisioning and boot_reconcile.sync_envs must write the same file."""
    import os

    from hermes_cli.fork_ext import boot_reconcile as br

    result = _provision_rental(tmp_path, monkeypatch)
    env_path = Path(result["env_path"])
    before = _env(env_path)
    br.sync_envs(tmp_path, dict(os.environ))
    assert _env(env_path) == before


# --- A new rental's config.yaml carries the boot's keys from its first job --------------------
# The canary (bl-canario, 2026-12-16) was provisioned 14 minutes after a boot, and its Site Launch
# job fired 5 minutes later on the bare config _write_config used to leave: no image_gen.provider
# (image_generate had no backend, so the agent scripted the OpenRouter plugin from its terminal),
# no provider_routing.data_collection (every call went out without `deny`), no Langfuse plugin
# (the run left no trace). The next boot would have written all of them.

def _config(result):
    return yaml.safe_load((Path(result["profile_dir"]) / "config.yaml").read_text(encoding="utf-8"))


def test_a_new_rental_makes_images_on_its_own_openrouter_key(tmp_path, monkeypatch):
    result = _provision_rental(tmp_path, monkeypatch)
    cfg = _config(result)
    # No model here: the plugin takes the service env's OPENROUTER_IMAGE_MODEL first.
    assert cfg["image_gen"] == {"provider": "openrouter"}
    # The key the plugin resolves is the client's own: TENANT_EXCLUDE keeps ours out.
    assert _env(Path(result["env_path"]))["OPENROUTER_API_KEY"] == "sk-or-client"


def test_a_new_rental_sends_data_collection_deny_from_its_first_job(tmp_path, monkeypatch):
    cfg = _config(_provision_rental(tmp_path, monkeypatch))
    assert cfg["provider_routing"]["data_collection"] == "deny"
    assert "observability/langfuse" in cfg["plugins"]["enabled"]
    assert cfg["agent"]["max_turns"] == 90
    assert cfg["skills"]["write_approval"] is True
    assert cfg["web"]["search_backend"] == "ddgs"


def test_a_rental_has_no_fal_path_to_provision():
    """A rented client pays its images on its own OpenRouter key only (Brais, 2026-12-16)."""
    import inspect

    import scripts.provision_bl_client as mod

    for fn in (mod.provision, mod.add_agents, mod._write_env, mod._write_config):
        assert not {"fal_key", "image_model", "byok_images"} & set(inspect.signature(fn).parameters), fn
    cli = inspect.getsource(mod.main)
    assert '"--fal-key"' not in cli and '"--image-model"' not in cli


def test_the_next_boot_changes_nothing_in_a_new_rental_config(tmp_path, monkeypatch):
    """Parity: provisioning and boot_reconcile.reconcile_configs must write the same config."""
    import os

    from hermes_cli.fork_ext import boot_reconcile as br

    result = _provision_rental(tmp_path, monkeypatch)
    before = _config(result)
    br.reconcile_configs(tmp_path, dict(os.environ), served=set())
    assert _config(result) == before


def test_a_rental_with_a_telegram_target_is_refused_before_anything_exists(tmp_path, monkeypatch):
    """From its own store a rental delivers through a profile route or nowhere."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    with pytest.raises(ValueError, match="deliver 'local' only"):
        provision(slug="bl-acme", client_name="Acme", site_url="https://acme.example",
                  panel_password="pw", openrouter_key="sk-or-client", agents=["maintenance"],
                  deliver="telegram", skip_key_check=True)
    assert not (tmp_path / "profiles" / "bl-acme").exists()


def test_an_invalid_maintenance_timezone_is_refused_before_anything_exists(tmp_path, monkeypatch):
    """A bad zone must fail before the profile or its jobs exist.

    Otherwise the client is provisioned and the maintenance job only discovers
    the typo on its first run, after the sale is already live.
    """
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    with pytest.raises(ValueError, match="Not/AZone"):
        provision(slug="bl-acme", client_name="Acme", site_url="https://acme.example",
                  panel_password="pw", openrouter_key="sk-or-client", agents=["maintenance"],
                  maint_tz="Not/AZone", skip_key_check=True)
    assert not (tmp_path / "profiles" / "bl-acme").exists()


# ── Publish mode (docs/platform-agnostic-agents.md, phase 0) ────────────────

def test_a_rental_publishes_live_unless_told_otherwise(tmp_path, monkeypatch):
    """No new line in a default rental's .env: it reads exactly as before."""
    result = _provision_rental(tmp_path, monkeypatch, slug="bl-live")
    env = _env(Path(result["env_path"]))
    assert "SITE_PUBLISH_MODE" not in env
    assert "SITE_PLATFORM" not in env


def test_a_draft_rental_records_its_choice(tmp_path, monkeypatch):
    result = _provision_rental(tmp_path, monkeypatch, slug="bl-draft", publish_mode="draft")
    assert _env(Path(result["env_path"]))["SITE_PUBLISH_MODE"] == "draft"


def test_an_unknown_publish_mode_is_refused_before_anything_exists(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="--publish-mode"):
        _provision_rental(tmp_path, monkeypatch, slug="bl-typo", publish_mode="borrador")
    assert not (tmp_path / "profiles" / "bl-typo").exists()


def test_the_next_boot_keeps_a_draft_rentals_choice(tmp_path, monkeypatch):
    import os

    from hermes_cli.fork_ext import boot_reconcile as br

    result = _provision_rental(tmp_path, monkeypatch, slug="bl-draft-boot", publish_mode="draft")
    env_path = Path(result["env_path"])
    before = _env(env_path)
    br.sync_envs(tmp_path, dict(os.environ))
    assert _env(env_path) == before
    assert before["SITE_PUBLISH_MODE"] == "draft"


# ── WordPress (docs/platform-agnostic-agents.md, phase 1) ──────────────────────

def _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp", **extra):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for name, value in _SERVICE_ENV.items():
        monkeypatch.setenv(name, value)
    kwargs = dict(
        slug=slug, client_name="Tienda", site_url="https://tienda.example", panel_password="",
        openrouter_key="sk-or-client", agents=["gap-hunter"], skip_key_check=True,
        platform="wordpress", wp_user="agentes", wp_app_password="abcd efgh ijkl mnop",
    )
    kwargs.update(extra)
    return provision(**kwargs)


def test_a_wordpress_rental_signs_in_with_its_application_password(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs
    import scripts.provision_bl_client as mod

    result = _provision_wordpress(tmp_path, monkeypatch)
    env = _env(Path(result["env_path"]))
    assert env["SITE_PLATFORM"] == "wordpress"
    assert env["BL_SITE_URL"] == "https://tienda.example", "BL_SITE_URL marks the tenant for billing"
    assert env["WP_USERNAME"] == "agentes" and env["WP_APP_PASSWORD"] == "abcd efgh ijkl mnop"
    assert "BL_SITE_PANEL_PASSWORD" not in env
    assert result["platform"] == "wordpress"
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        (job,) = cron_jobs.load_jobs()
    assert job["prompt_source"] == "gap-hunter/wordpress-gap-hunter.prompt"
    assert "terminal" not in job["enabled_toolsets"]
    assert "WordPress" in (Path(result["profile_dir"]) / "SOUL.md").read_text(encoding="utf-8")


def test_a_wordpress_site_rents_checks_only_maintenance(tmp_path, monkeypatch):
    """Website Maintenance on WordPress reads and reports; nothing in its job writes to the site."""
    import cron.jobs as cron_jobs

    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-maint", agents=["maintenance"],
                                  maint_tz="Europe/Lisbon")
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        (job,) = cron_jobs.load_jobs()
    assert job["prompt_source"] == "maintenance/wordpress-maintenance.prompt"
    assert job["enabled_toolsets"] == ["bl_site_health", "todo"]
    assert job["timezone"] == "Europe/Lisbon"
    assert job["schedule"]["expr"] == pick_maintenance_schedule("bl-wp-maint")
    assert _env(Path(result["env_path"]))["MAINT_TZ"] == "Europe/Lisbon"


def test_a_wordpress_rental_can_rent_the_content_updater(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs

    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-cu", agents=["content-updater"])
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        (job,) = cron_jobs.load_jobs()
    assert job["prompt_source"] == "content-updater/wordpress-content-updater.prompt"
    assert job["enabled_toolsets"] == ["bl_site_publish", "web", "file", "todo"]


def test_a_wordpress_rental_can_rent_the_seo_agent_without_a_shell(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs

    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-seo", agents=["gap-hunter", "seo"])
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        jobs = {job["prompt_source"]: job for job in cron_jobs.load_jobs()}
    seo = jobs["onsite-seo/wordpress-seo-agent.prompt"]
    assert seo["enabled_toolsets"] == ["bl_site_publish"], "bl_site_redirect rides in this toolset"
    assert "onsite-seo/bl-site-package-seo-agent.prompt" not in jobs


def test_a_wordpress_rental_can_rent_the_infographic_engineer(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs

    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-infog", agents=["infographic"])
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        (job,) = cron_jobs.load_jobs()
    assert job["prompt_source"] == "infographic/wordpress-infographic-engineer.prompt"
    assert "site_infographic" in job["enabled_toolsets"] and "image_gen" in job["enabled_toolsets"]
    assert not {"terminal", "file"} & set(job["enabled_toolsets"]), "nothing reaches the site but the tool's figure"


@pytest.mark.parametrize("extra, message", [
    ({"agents": ["site-setup"]}, "for a wordpress site"),
    ({"wp_app_password": None}, "--wp-app-password"),
    ({"site_url": "http://tienda.example"}, "https://"),
    ({"platform": "shopify"}, "--platform"),
])
def test_a_wordpress_rental_that_cannot_work_is_refused_before_anything_exists(tmp_path, monkeypatch, extra, message):
    with pytest.raises(ValueError, match=message):
        _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-bad", **extra)
    assert not (tmp_path / "profiles" / "bl-wp-bad").exists()


def test_the_wordpress_user_must_be_able_to_write_posts(monkeypatch):
    import scripts.provision_bl_client as mod
    from tools.site_adapters import wordpress as wp

    real = wp.WordPressSite

    def site(answer):
        def transport(method, url, headers, body):
            if url.endswith("/wp-json/"):
                return 200, {}, b'{"namespaces": ["wp/v2"]}'
            return answer
        return lambda url, user, pw: real(url, user, pw, transport)

    monkeypatch.setattr(mod.wp_adapter, "WordPressSite",
                        site((200, {}, b'{"capabilities": {"read": true}}')))
    with pytest.raises(mod.KeyValidationError, match="edit_posts or upload_files"):
        mod._validate_wordpress("https://tienda.example", "agentes", "pw")
    monkeypatch.setattr(mod.wp_adapter, "WordPressSite",
                        site((401, {}, b'{"code": "incorrect_password", "message": "no"}')))
    with pytest.raises(mod.KeyValidationError, match="refused the Application Password"):
        mod._validate_wordpress("https://tienda.example", "agentes", "pw")
    monkeypatch.setattr(mod.wp_adapter, "WordPressSite",
                        site((200, {}, b'{"capabilities": {"edit_posts": true, "upload_files": true}}')))
    mod._validate_wordpress("https://tienda.example", "agentes", "pw")


def test_the_next_boot_keeps_a_wordpress_rentals_keys(tmp_path, monkeypatch):
    import os

    from hermes_cli.fork_ext import boot_reconcile as br

    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-boot")
    env_path = Path(result["env_path"])
    before = _env(env_path)
    br.sync_envs(tmp_path, dict(os.environ))
    assert _env(env_path) == before


def test_a_wordpress_rental_can_rent_social_shorts(tmp_path, monkeypatch):
    """Its own prompt (a ledger, not the sentinel), no terminal; a Pexels key only when given."""
    import cron.jobs as cron_jobs

    nokey = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-shorts-nokey", agents=["shorts"])
    assert "PEXELS_API_KEY" not in _env(Path(nokey["env_path"]))

    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-shorts", agents=["shorts"],
                                  pexels_key="px-client")
    assert _env(Path(result["env_path"]))["PEXELS_API_KEY"] == "px-client"
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        (job,) = cron_jobs.load_jobs()
    assert job["prompt_source"] == "shorts/wordpress-shorts.prompt"
    assert job["deliver"] == "local"
    assert {"bl_site_publish", "shorts", "video_gen", "file"} <= set(job["enabled_toolsets"])
    assert "terminal" not in job["enabled_toolsets"]
# ── WordPress Product Guide: only for a shop with products ─────────────────

def _store_site(products, namespaces=("wp/v2", "wc/store/v1")):
    """A WordPressSite factory answering the index and the Store API products list."""
    from tools.site_adapters import wordpress as wp

    def transport(method, url, headers, body):
        if url.endswith("/wp-json/"):
            return 200, {}, json.dumps({"namespaces": list(namespaces)}).encode()
        if "/wc/store/v1/products" in url:
            return 200, {}, json.dumps(products).encode()
        return 404, {}, b'{"code": "rest_no_route", "message": "no"}'

    real = wp.WordPressSite
    return lambda url, user, pw: real(url, user, pw, transport)


def test_the_product_guide_is_a_wordpress_lane_without_terminal():
    import scripts.provision_bl_client as mod

    source, display, kind, toolsets = mod.WORDPRESS_AGENT_SOURCES["product-articles"]
    assert source == "product-articles/wordpress-product-articles.prompt"
    assert (display, kind) == ("Product Guide Agent", "daily")
    assert "terminal" not in toolsets and "bl_site_publish" in toolsets
    assert mod.AGENT_SOURCES["product-articles"][0] == "product-articles/bl-site-package-product-articles.prompt"


@pytest.mark.parametrize("products, namespaces", [
    ([], ("wp/v2", "wc/store/v1")),
    ([{"id": 1}], ("wp/v2",)),
])
def test_the_product_guide_is_refused_on_a_site_without_a_catalogue(monkeypatch, products, namespaces):
    import scripts.provision_bl_client as mod

    monkeypatch.setattr(mod.wp_adapter, "WordPressSite", _store_site(products, namespaces))
    with pytest.raises(ValueError, match="WooCommerce con productos"):
        mod._check_catalogue("wordpress", "https://tienda.example", "agentes", "pw", ["gap-hunter", "product-articles"])


def test_the_catalogue_is_checked_only_for_agents_that_need_it(monkeypatch):
    import scripts.provision_bl_client as mod

    monkeypatch.setattr(mod.wp_adapter, "WordPressSite", lambda *a: pytest.fail("no site read needed"))
    mod._check_catalogue("wordpress", "https://tienda.example", "agentes", "pw", ["gap-hunter"])
    mod._check_catalogue("bl-site", "https://tienda.example", None, None, ["product-articles"])
    monkeypatch.undo()
    monkeypatch.setattr(mod.wp_adapter, "WordPressSite", _store_site([{"id": 1}]))
    mod._check_catalogue("wordpress", "https://tienda.example", "agentes", "pw", ["product-articles"])


def test_a_wordpress_product_guide_without_products_creates_nothing(tmp_path, monkeypatch):
    """With the keys checked (the connect page's path), the refusal comes before the profile."""
    import scripts.provision_bl_client as mod

    for check in ("_validate_openrouter_key", "_validate_model_call", "_validate_agent_pins", "_validate_site_login"):
        monkeypatch.setattr(mod, check, lambda *a, **k: None)
    monkeypatch.setattr(mod.wp_adapter, "WordPressSite", _store_site([]))
    with pytest.raises(ValueError, match="Guía de producto"):
        _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-noshop", agents=["product-articles"],
                             skip_key_check=False)
    assert not (tmp_path / "profiles" / "bl-wp-noshop").exists()


def test_a_wordpress_shop_rents_the_product_guide(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs

    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-guide", agents=["gap-hunter", "product-articles"])
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        jobs = {job["prompt_source"]: job for job in cron_jobs.load_jobs()}
    guide = jobs["product-articles/wordpress-product-articles.prompt"]
    assert "terminal" not in guide["enabled_toolsets"]
    assert guide["name"] == "Product Guide Agent — Tienda"


# ── First article right away (the connect page) ────────────────────────────────

def test_the_cadence_can_start_on_the_setup_day():
    for runs in range(1, 7):
        for day in range(7):
            days = [int(d) for d in pick_stagger_schedule("bl-wp", "gap-hunter", runs, first_day=day).split()[4].split(",")]
            assert day in days and len(days) == runs
    assert pick_stagger_schedule("bl-wp", "gap-hunter", 7, first_day=3).endswith("* * *")
    with pytest.raises(ValueError):
        pick_stagger_schedule("bl-wp", "gap-hunter", 2, first_day=7)


def _freeze(monkeypatch, when):
    import cron.jobs as cron_jobs
    import scripts.provision_bl_client as mod

    monkeypatch.setattr(cron_jobs, "_hermes_now", lambda: when)
    monkeypatch.setattr(mod, "hermes_now", lambda: when)


@pytest.mark.parametrize("hour", [1, 15, 23])
@pytest.mark.parametrize("runs", [1, 2, 7])
def test_the_first_article_starts_in_five_minutes_and_the_cadence_follows(tmp_path, monkeypatch, hour, runs):
    from datetime import UTC, datetime, timedelta

    import cron.jobs as cron_jobs

    setup = datetime(2026, 12, 12, hour, 0, tzinfo=UTC)  # a Saturday
    _freeze(monkeypatch, setup)
    result = _provision_wordpress(tmp_path, monkeypatch, slug=f"bl-wp-{hour}-{runs}", runs_per_week=runs,
                                  first_article_now=True)
    (created,) = result["jobs"]
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        jobs = {job["id"]: job for job in cron_jobs.load_jobs()}
    first, recurring = jobs[created["first_run_job_id"]], jobs[created["job_id"]]
    assert first["schedule"]["kind"] == "once" and first["repeat"]["times"] == 1
    assert first["prompt_source"] == recurring["prompt_source"] == "gap-hunter/wordpress-gap-hunter.prompt"
    assert first["enabled_toolsets"] == recurring["enabled_toolsets"]
    first_at = datetime.fromisoformat(first["next_run_at"])
    assert first_at - setup == timedelta(minutes=5)
    if runs < 7:
        assert "6" in recurring["schedule"]["expr"].split()[4].split(","), "Saturday starts the cadence"
    gap = datetime.fromisoformat(recurring["next_run_at"]) - first_at
    interval = timedelta(days=7 / runs)
    assert interval / 3 <= gap <= interval + timedelta(days=1)


def test_without_the_connect_page_there_is_one_job_and_no_early_article(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs

    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-webhook")
    assert "first_run_job_id" not in result["jobs"][0]
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        assert len(cron_jobs.load_jobs()) == 1


def test_only_article_agents_get_a_first_article(tmp_path, monkeypatch):
    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-mix", agents=["gap-hunter", "maintenance", "seo"],
                                  first_article_now=True)
    gap_hunter, maintenance, seo = result["jobs"]
    assert "first_run_job_id" in gap_hunter
    assert "first_run_job_id" not in maintenance and "first_run_job_id" not in seo


def test_a_one_shot_agent_runs_once_not_every_five_minutes():
    """A bare "5m" is a recurring interval: Site Launch would rewrite the site every 5 minutes."""
    from cron.jobs import parse_schedule
    from scripts.provision_bl_client import FIRST_ARTICLE_DELAY, ONBOARDING_CONTENT_DELAY

    for delay in (ONBOARDING_CONTENT_DELAY, FIRST_ARTICLE_DELAY):
        assert parse_schedule(delay)["kind"] == "once"


# ── Website Maintenance's report address (tools/maintenance_mail.py) ───────────

def test_a_wordpress_maintenance_rental_gets_its_report_address(tmp_path, monkeypatch):
    result = _provision_wordpress(tmp_path, monkeypatch, agents=["maintenance"],
                                  report_email="cliente@tienda.example")
    env = _env(Path(result["env_path"]))
    assert env["MAINT_REPORT_EMAIL"] == "cliente@tienda.example"
    assert result["maintenance_report_email"] == "set"


def test_a_wordpress_maintenance_rental_without_an_address_says_so(tmp_path, monkeypatch):
    result = _provision_wordpress(tmp_path, monkeypatch, agents=["maintenance"])
    assert "MAINT_REPORT_EMAIL" not in _env(Path(result["env_path"]))
    assert result["maintenance_report_email"].startswith("NOT SET")


def test_the_report_address_is_written_only_for_maintenance(tmp_path, monkeypatch):
    result = _provision_wordpress(tmp_path, monkeypatch, report_email="cliente@tienda.example")
    assert "MAINT_REPORT_EMAIL" not in _env(Path(result["env_path"]))
    assert result["maintenance_report_email"] is None


@pytest.mark.parametrize("bad", ["no es un correo", "a@b.example, c@d.example", "x@y\nBL_SITE_URL=https://evil"])
def test_a_malformed_report_address_is_refused_before_anything_exists(tmp_path, monkeypatch, bad):
    with pytest.raises(ValueError, match="report-email"):
        _provision_wordpress(tmp_path, monkeypatch, agents=["maintenance"], report_email=bad)
    assert not (tmp_path / "profiles" / "bl-wp").exists()


QUESTIONNAIRE = {"company_name": "Acme", "sector": "Instalaciones", "notify_email": "hola@acme.example"}


def test_a_bl_site_maintenance_rental_reports_to_its_notify_email(tmp_path, monkeypatch):
    result = _provision_rental(tmp_path, monkeypatch, questionnaire=dict(QUESTIONNAIRE))
    assert _env(Path(result["env_path"]))["MAINT_REPORT_EMAIL"] == "hola@acme.example"
    assert result["maintenance_report_email"] == "set"


def test_an_explicit_report_address_wins_over_the_notify_email(tmp_path, monkeypatch):
    result = _provision_rental(tmp_path, monkeypatch, questionnaire=dict(QUESTIONNAIRE),
                               report_email="dueno@acme.example")
    assert _env(Path(result["env_path"]))["MAINT_REPORT_EMAIL"] == "dueno@acme.example"


def test_a_bl_site_rental_without_an_address_falls_back_to_notify(tmp_path, monkeypatch):
    result = _provision_rental(tmp_path, monkeypatch)
    assert "MAINT_REPORT_EMAIL" not in _env(Path(result["env_path"]))
    assert "site's own notify" in result["maintenance_report_email"]


# ── The Off-Site GEO Scout's customer lane (tools/geo_scout_tool.py) ─────────────

def test_the_geo_scout_is_rentable_on_both_platforms_with_one_prompt():
    import scripts.provision_bl_client as mod

    assert mod.WORDPRESS_AGENT_SOURCES["geo-scout"] == mod.AGENT_SOURCES["geo-scout"]
    source, display, kind, toolsets = mod.AGENT_SOURCES["geo-scout"]
    assert source == "offsite-geo/customer-geo-scout.prompt"
    assert source != "offsite-geo/geo-scout.prompt", "BigLobster's own scout stays its own job"
    assert (display, kind) == ("Off-Site GEO Scout", "daily")
    # No shell, no file tools, nothing that writes to the site.
    assert toolsets == ["geo_scout", "web"]


def test_the_geo_scout_runs_once_a_week_whatever_the_order_says():
    import scripts.provision_bl_client as mod

    schedule, timezone = mod._job_schedule("bl-wp", "geo-scout", "daily", 5, 6, "Europe/Madrid", False)
    assert timezone is None
    assert len(schedule.split()[4].split(",")) == 1
    assert mod.WEEKLY_ONLY_AGENTS == {"geo-scout"}


def test_a_geo_scout_rental_gets_its_address_name_language_and_zone(tmp_path, monkeypatch):
    import cron.jobs as cron_jobs

    result = _provision_wordpress(tmp_path, monkeypatch, agents=["geo-scout"], report_email="dueno@tienda.example",
                                  client_name="Tienda\nBL_SITE_URL=https://evil", customer_lang="en")
    env = _env(Path(result["env_path"]))
    assert env["MAINT_REPORT_EMAIL"] == "dueno@tienda.example"
    assert env["CUSTOMER_NAME"] == "Tienda BL_SITE_URL=https://evil", "one line, no extra key"
    assert env["BL_SITE_URL"] == "https://tienda.example"
    assert env["CUSTOMER_LANG"] == "en" and env["MAINT_TZ"] == "Europe/Madrid"
    assert result["maintenance_report_email"] == "set"
    with cron_jobs.use_cron_store(Path(result["profile_dir"])):
        (job,) = cron_jobs.load_jobs()
    assert job["enabled_toolsets"] == ["geo_scout", "web"] and job["deliver"] == "local"


def test_a_geo_scout_rental_without_an_address_says_nobody_gets_it(tmp_path, monkeypatch):
    result = _provision_wordpress(tmp_path, monkeypatch, agents=["geo-scout"])
    assert "MAINT_REPORT_EMAIL" not in _env(Path(result["env_path"]))
    assert "GEO Scout e-mails nobody" in result["maintenance_report_email"]


def test_other_agents_get_no_customer_name(tmp_path, monkeypatch):
    env = _env(Path(_provision_wordpress(tmp_path, monkeypatch)["env_path"]))
    assert "CUSTOMER_NAME" not in env and "CUSTOMER_LANG" not in env and "MAINT_TZ" not in env


# ── The e-mails about the customer's articles (tools/content_mail.py) ─────────────

@pytest.mark.parametrize("agents, mode", [(["gap-hunter"], "draft"), (["content-updater"], "live")])
def test_a_rental_mailed_about_its_articles_gets_address_name_and_language(tmp_path, monkeypatch, agents, mode):
    result = _provision_wordpress(tmp_path, monkeypatch, agents=agents, publish_mode=mode,
                                  report_email="dueno@tienda.example", customer_lang="en")
    env = _env(Path(result["env_path"]))
    assert env["MAINT_REPORT_EMAIL"] == "dueno@tienda.example"
    assert env["CUSTOMER_NAME"] == "Tienda" and env["CUSTOMER_LANG"] == "en"
    assert "MAINT_TZ" not in env
    assert result["maintenance_report_email"] == "set"


# --- The written config keeps its schema stamp (Smart Servicios, 2026-12-21) ---
#
# An unstamped config.yaml reads as a home from before every core split: the left-core migrator
# installed plugins into the new rental and its config never migrated.

def test_write_config_stamps_a_new_file(tmp_path):
    from hermes_cli.config import DEFAULT_CONFIG

    _write_config(tmp_path, model="deepseek/deepseek-v4-flash")
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["_config_version"] == DEFAULT_CONFIG["_config_version"]
    assert cfg["model"]["default"] == "deepseek/deepseek-v4-flash"


def test_write_config_keeps_the_stamp_profile_create_wrote(tmp_path):
    (tmp_path / "config.yaml").write_text("_config_version: 7\nmodel:\n  default: seed/model\n",
                                          encoding="utf-8")
    _write_config(tmp_path, model="deepseek/deepseek-v4-flash")
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["_config_version"] == 7  # its own migrations bring it forward, as for any home
    assert cfg["model"]["default"] == "deepseek/deepseek-v4-flash"


def test_write_config_disables_the_plugins_a_rental_never_uses(tmp_path):
    from hermes_cli.fork_ext.config_pins import TENANT_DISABLED_PLUGINS

    _write_config(tmp_path, model="deepseek/deepseek-v4-flash")
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert set(TENANT_DISABLED_PLUGINS) <= set(cfg["plugins"]["disabled"])


# ── OpenRouter refusals: a spending limit is not a bad key ─────────────────

def _http_error(code: int, body: str):
    import io
    import urllib.error

    return urllib.error.HTTPError("https://openrouter.ai", code, "x", {}, io.BytesIO(body.encode()))


@pytest.mark.parametrize("code,body,budget", [
    (403, '{"error":{"message":"Workspace daily budget of $2.00 exceeded"}}', True),
    (403, '{"error":{"message":"Key limit exceeded"}}', True),
    (402, '{"error":{"message":"Insufficient credits"}}', True),
    (401, '{"error":{"message":"User not found"}}', False),
    (403, '{"error":{"message":"Forbidden"}}', False),
])
def test_a_spending_limit_is_told_apart_from_a_rejected_key(code, body, budget):
    from scripts import provision_bl_client as prov

    error = prov._openrouter_refusal(_http_error(code, body), "Model 'm' is not callable on this key")
    assert isinstance(error, prov.KeyValidationError)
    assert isinstance(error, prov.KeyBudgetError) is budget
    assert f"HTTP {code}" in str(error) and body[:20] in str(error)


# ── the site's own model: OpenRouter can refuse it for one account ─────────

def _model_calls(monkeypatch, refused: dict):
    from scripts import provision_bl_client as prov

    calls = []

    def call(key, model):
        calls.append(model)
        if model in refused:
            raise refused[model]
    monkeypatch.setattr(prov, "_validate_model_call", call)
    monkeypatch.setattr(prov, "default_model", lambda: "deepseek/fleet")
    return calls


def test_the_site_keeps_its_own_model_when_the_key_can_call_it(monkeypatch):
    from scripts import provision_bl_client as prov

    calls = _model_calls(monkeypatch, {})
    assert prov._site_agent_model("sk-or-x") == (None, "") and calls == [prov.SITE_AGENT_MODEL]


def test_a_refused_site_model_falls_back_to_the_fleet_model(monkeypatch):
    """bl-prueba-smart2, 2026-12-21: Haiku answered 403 (provider ToS) on the customer's account, so
    every translation failed and /es and /en were 404s."""
    from scripts import provision_bl_client as prov

    tos = prov.KeyValidationError("HTTP 403 — prohibited due to a violation of provider Terms Of Service")
    _model_calls(monkeypatch, {prov.SITE_AGENT_MODEL: tos})
    model, note = prov._site_agent_model("sk-or-x")
    assert model == "deepseek/fleet" and "Terms Of Service" in note and "deepseek/fleet instead" in note


def test_both_refused_keeps_the_default_and_says_so(monkeypatch):
    from scripts import provision_bl_client as prov

    no = prov.KeyValidationError("HTTP 403 — nope")
    _model_calls(monkeypatch, {prov.SITE_AGENT_MODEL: no, "deepseek/fleet": no})
    model, note = prov._site_agent_model("sk-or-x")
    assert model is None and "could not be used either" in note


def test_a_spending_limit_on_the_site_model_is_not_hidden(monkeypatch):
    from scripts import provision_bl_client as prov

    _model_calls(monkeypatch, {prov.SITE_AGENT_MODEL: prov.KeyBudgetError("HTTP 402")})
    with pytest.raises(prov.KeyBudgetError):
        prov._site_agent_model("sk-or-x")


def test_the_site_model_mirrors_the_sites_default():
    """bl-site-package's DEFAULT_AGENT_MODEL; a change there must change this too."""
    from scripts import provision_bl_client as prov

    assert prov.SITE_AGENT_MODEL == "anthropic/claude-haiku-5.5"


def test_the_weekly_total_is_the_sites_not_each_agents():
    assert article_runs(["gap-hunter", "maintenance"], 3) == {"gap-hunter": 3}
    assert sum(article_runs(["gap-hunter", "product-articles", "seo"], 3).values()) == 3
    assert article_runs(["gap-hunter", "product-articles"], 1) == {"gap-hunter": 1, "product-articles": 1}
    assert article_runs(["seo"], 3) == {}


def test_a_new_rental_gets_its_cap_start_date_and_topics(tmp_path, monkeypatch):
    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-cap", agents=["gap-hunter", "product-articles"],
                                  runs_per_week=4, topics=["Papelería", " papelería ", "Tinta"])
    env = Path(result["env_path"]).read_text(encoding="utf-8")
    assert "SITE_POSTS_PER_WEEK=4\n" in env and "SITE_START_DATE=20" in env
    assert result["topics"] == ["Papelería", "Tinta"]
    saved = json.loads((Path(result["profile_dir"]) / "site_topics.json").read_text(encoding="utf-8"))
    assert saved == {"topics": ["Papelería", "Tinta"]}
    days = [job["schedule"].split()[4].split(",") for job in result["jobs"]]
    assert [len(d) for d in days] == [2, 2]


def test_a_rental_with_no_writer_has_no_cap(tmp_path, monkeypatch):
    result = _provision_wordpress(tmp_path, monkeypatch, slug="bl-wp-nocap", agents=["maintenance"])
    assert "SITE_POSTS_PER_WEEK" not in Path(result["env_path"]).read_text(encoding="utf-8")
