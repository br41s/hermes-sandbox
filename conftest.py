"""Fork's own pytest guards for the test suite, kept out of upstream's tests/conftest.py so upstream merges do not conflict."""

# pytest loads this root conftest before tests/conftest.py. The guards below
# used to live in that file; two adjustments keep them behaving exactly as
# they did there:
#
# * Scope. They only act on tests under tests/. A root conftest also covers
#   test files elsewhere in the repo (skills/*/tests, plugins/*/tests,
#   onsite-seo/), which never had these guards.
# * Order. Autouse fixtures from an outer conftest set up before those of an
#   inner one, so on their own these would now run before tests/conftest.py's
#   _hermetic_environment. Each guard requests that fixture first, so
#   credentials are scrubbed and HERMES_HOME is isolated before the guard
#   imports anything, as before.

from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent / "tests"

_NETWORK_GUARD_BYPASS_MARK = "network_guard_bypass"
_DEP_INSTALL_GUARD_BYPASS_MARK = "dep_install_guard_bypass"


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        f"{_NETWORK_GUARD_BYPASS_MARK}: bypass the outbound-network guard "
        "(only for tests that genuinely need a real remote connection; "
        "prefer @pytest.mark.integration for anything hitting live services).",
    )
    config.addinivalue_line(
        "markers",
        f"{_DEP_INSTALL_GUARD_BYPASS_MARK}: bypass the lazy-installer guard "
        "(only for tests of dep_ensure's install-script resolution itself).",
    )


def _guarded_suite_test(request) -> bool:
    """True for a test under tests/, after tests/conftest's hermetic env is set up."""
    try:
        path = Path(str(request.node.path)).resolve()
    except Exception:
        return False
    if not path.is_relative_to(_TESTS_DIR):
        return False
    request.getfixturevalue("_hermetic_environment")
    return True


# ── Outbound-network guard ─────────────────────────────────────────────────
#
# Unit tests must never touch the real network. When one does (an unmocked
# fetch_models_dev(), a GitHub API poll, a skills-hub download), two bad
# things happen: the suite's result depends on network weather, and on a
# slow link the call can block a whole ``pytest tests/`` run indefinitely —
# observed 2026-07-01 hanging >20 min inside an established TLS connection
# that neither ``--timeout`` (signal can't interrupt the blocking C read)
# nor ``-m 'not integration'`` caught.
#
# This fixture patches ``socket.socket.connect``/``connect_ex`` to reject
# any non-loopback destination with a loud RuntimeError naming the test,
# so network leaks fail fast and identify themselves instead of hanging.
# Loopback and AF_UNIX are allowed — plenty of tests spin up local servers.
# Real integration tests opt out with ``@pytest.mark.integration`` (already
# deselected by default) or ``@pytest.mark.network_guard_bypass``.

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "::", ""}


def _is_local_address(address) -> bool:
    # AF_UNIX sockets pass a str/bytes path, not a (host, port) tuple.
    if isinstance(address, (str, bytes)):
        return True
    if isinstance(address, tuple) and address:
        host = address[0]
        if isinstance(host, bytes):
            try:
                host = host.decode("ascii", "replace")
            except Exception:
                return False
        if not isinstance(host, str):
            return False
        return (host in _LOOPBACK_HOSTS or host.startswith("127.") or _is_discard_only(host)
                or host.split("%", 1)[0] in _own_interface_addresses())
    return False


# A private-LAN address (RFC 1918, link-local, ULA) answers "no route to host", what a CI runner
# answers for the LAN hosts upstream tests name (an Ollama box at 10.0.0.155, 192.168.1.50):
# unreachable, not a leak. Code that handles an unreachable endpoint then behaves as it would there.
def _is_private_lan_address(address) -> bool:
    import ipaddress

    if not (isinstance(address, tuple) and address and isinstance(address[0], str)):
        return False
    try:
        ip = ipaddress.ip_address(address[0].split("%", 1)[0])
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback


# Upstream tests that use the real network in upstream's own CI, which allows it: each was
# traced to a live call its own mocks do not cover (Nous connector service, models.dev, GitHub
# releases, PyPI/python-build-standalone, a Debian mirror). Exempt by test id, so the rest of
# each file stays guarded. A fork test never belongs here: mock it instead.
_UPSTREAM_NETWORK_TESTS = frozenset({
    "tests/tui_gateway/test_connector_accounts_rpc.py::test_account_connect_with_an_alias_mints_that_account",
    "tests/tui_gateway/test_connector_accounts_rpc.py::test_rename_to_a_name_another_account_holds_is_alias_taken",
    "tests/tui_gateway/test_connector_operation_rpc.py::test_panel_connect_reissues_only_a_dead_link",
    "tests/tui_gateway/test_connector_operation_rpc.py::test_a_failed_reissue_leaves_the_row_failed_with_no_link",
    "tests/tools/test_multiplex_tool_cache_scope.py::test_home_keyed_caches_serve_each_profile_its_own_config",
    "tests/hermes_cli/test_model_validation.py::TestValidateRequestedModelNousPortalRecommendations"
    "::test_non_nous_provider_does_not_consult_portal_feed",
    "tests/hermes_cli/test_source_channel_integration.py::test_missing_channel_cannot_fall_back_to_main",
    "tests/pm/test_pip_check.py::test_build_accepts_the_override_and_check_still_rejects_what_it_does_not_cover",
    "tests/pm/test_pip_check.py::test_requirements_builds_from_an_overridden_lock_apply_its_overrides",
    "tests/pm/test_pip_check.py::test_streamed_check_still_sees_failures_ahead_of_a_long_expected_report",
    "tests/scripts/test_termux_runtime_libs.py::test_failed_download_identifies_the_pin_without_publishing",
    "tests/hermes_cli/test_plugin_update_scan_override.py"
    "::test_subdirectory_update_asks_before_a_caution_scan_and_never_accepts_dangerous",
})


# The host's own interface addresses: a connect there never leaves the machine. Upstream tests
# reach a real non-loopback interface on purpose (tests/gateway/test_native_http_auth.py proves a
# peer's actual socket address, not a forged one, decides admission).
_OWN_INTERFACE_ADDRESSES = None


def _own_interface_addresses() -> frozenset:
    global _OWN_INTERFACE_ADDRESSES
    if _OWN_INTERFACE_ADDRESSES is None:
        try:
            import psutil

            _OWN_INTERFACE_ADDRESSES = frozenset(
                info.address.split("%", 1)[0]
                for entries in psutil.net_if_addrs().values() for info in entries
                if isinstance(getattr(info, "address", None), str))
        except Exception:
            _OWN_INTERFACE_ADDRESSES = frozenset()
    return _OWN_INTERFACE_ADDRESSES


# RFC 6666 discard-only prefix: never routed, so a connect there can reach nothing.
# Tests use it on purpose as an IPv6 black hole (e.g. the Happy Eyeballs race in
# tests/agent/test_codex_happy_eyeballs.py), and blocking it only tests the guard.
_DISCARD_ONLY_V6 = None


def _is_discard_only(host: str) -> bool:
    global _DISCARD_ONLY_V6
    import ipaddress

    if _DISCARD_ONLY_V6 is None:
        _DISCARD_ONLY_V6 = ipaddress.ip_network("100::/64")
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]) in _DISCARD_ONLY_V6
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def _network_guard(request, monkeypatch):
    """Fail fast on any outbound (non-loopback) socket connection."""
    if not _guarded_suite_test(request):
        yield
        return
    if request.node.get_closest_marker(_NETWORK_GUARD_BYPASS_MARK) or \
            request.node.get_closest_marker("integration") or \
            request.node.nodeid.split("[", 1)[0] in _UPSTREAM_NETWORK_TESTS:
        yield
        return

    import errno as _errno
    import socket as _socket_mod

    real_connect = _socket_mod.socket.connect
    real_connect_ex = _socket_mod.socket.connect_ex
    test_id = request.node.nodeid

    def _reject(address):
        raise RuntimeError(
            f"Outbound network connection to {address!r} blocked in unit "
            f"test {test_id}. Mock the call, or mark the test with "
            f"@pytest.mark.integration / @pytest.mark.{_NETWORK_GUARD_BYPASS_MARK}."
        )

    def guarded_connect(self, address):
        if _is_local_address(address):
            return real_connect(self, address)
        if _is_private_lan_address(address):
            raise OSError(_errno.EHOSTUNREACH, f"No route to host {address!r} (test suite is offline)")
        _reject(address)

    def guarded_connect_ex(self, address):
        if _is_local_address(address):
            return real_connect_ex(self, address)
        if _is_private_lan_address(address):
            return _errno.EHOSTUNREACH
        _reject(address)

    monkeypatch.setattr(_socket_mod.socket, "connect", guarded_connect)
    monkeypatch.setattr(_socket_mod.socket, "connect_ex", guarded_connect_ex)
    yield


# ── Lazy-installer guard ───────────────────────────────────────────────────
#
# ``hermes_cli.dep_ensure.ensure_dependency`` shells out to install.sh /
# install.ps1, which runs REAL ``npm install`` (global into $HERMES_HOME and,
# in git checkouts, at the repo root — mutating package-lock.json and
# node_modules/). Production code calls it lazily when a dependency is
# missing, e.g. ``_find_agent_browser()`` when agent-browser isn't on PATH —
# so any test that reaches such a path on a dev machine without the dep
# silently kicks off a multi-minute live installer (observed 2026-07-01:
# a 20+ minute npm install inside ``pytest tests/``, plus an unwanted
# package-lock.json rewrite). npm runs in a subprocess, so the socket-level
# network guard above cannot catch it.
#
# Stub the install-script lookup so ensure_dependency degrades to its
# graceful "no install script found" → False path. Tests of dep_ensure
# itself patch ``_find_install_script`` explicitly and are unaffected.


@pytest.fixture(autouse=True)
def _lazy_install_guard(request, monkeypatch):
    """Prevent ensure_dependency() from running real installers in tests."""
    if not _guarded_suite_test(request):
        yield
        return
    if request.node.get_closest_marker(_DEP_INSTALL_GUARD_BYPASS_MARK):
        yield
        return
    try:
        import hermes_cli.dep_ensure as _dep_ensure
    except Exception:
        yield
        return
    monkeypatch.setattr(
        _dep_ensure, "_find_install_script", lambda *a, **k: (None, None)
    )
    yield


# ── Doctor IPv6 probe ──────────────────────────────────────────────────────
#
# v2026.9.24's ``hermes doctor`` IPv6-route probe (doctor_connectivity) opens a
# raw TCP connection to OpenRouter whenever an AAAA record resolves. It catches
# only OSError, so the network guard's RuntimeError failed every doctor test on
# CI runners, which resolve AAAA but have no IPv6 route. Upstream's own CI never
# notices: the connect fails fast with ENETUNREACH there. Reproduce exactly that
# here, the "no IPv6 route" answer, instead of weakening the guard. The probe's
# own tests patch ``_tcp_connect`` themselves, after this, and are unaffected.


@pytest.fixture(autouse=True)
def _doctor_ipv6_probe_offline(request, monkeypatch):
    """Answer doctor's IPv6 connect like a host with no IPv6 route."""
    if not _guarded_suite_test(request):
        yield
        return
    try:
        import hermes_cli.doctor_connectivity as _conn
    except Exception:
        yield
        return
    import errno as _errno

    def _no_route(*_a, **_k):
        raise OSError(_errno.ENETUNREACH, "Network is unreachable (test suite is offline)")

    monkeypatch.setattr(_conn, "_tcp_connect", _no_route)
    yield


# ── The bundled dsml_tool_calls plugin's middleware ─────────────────────────
#
# Upstream modules that need a request path with no plugin between the builder and the wire.
# The fork bundles ``dsml_tool_calls``, an ``llm_execution`` middleware, so that path is never bare.
_FORK_LLM_MIDDLEWARE_OFF = frozenset({"test_miss"})


@pytest.fixture(autouse=True)
def _fork_hide_bundled_llm_middleware(request, monkeypatch):
    if request.module is None or request.module.__name__.rsplit(".", 1)[-1] not in _FORK_LLM_MIDDLEWARE_OFF:
        yield
        return
    from hermes_cli.middleware import LLM_EXECUTION_MIDDLEWARE as kind
    from hermes_cli.plugins import _delivery_manager

    # Drops only the bundled plugin's callback: a middleware the test registers itself still counts.
    manager = _delivery_manager()
    kept = [cb for cb in manager._middleware.get(kind, ()) if "dsml_tool_calls" not in getattr(cb, "__module__", "")]
    monkeypatch.setitem(manager._middleware, kind, kept)
    yield


# ── The bundled shorts plugin's toolset ────────────────────────────────────
#
# Upstream modules that assert a session's exact default toolsets. The fork bundles the
# ``shorts`` plugin, whose toolset is on by default like any plugin's (the rented ``shorts``
# agent relies on that through the cron default), so these see it unless it is hidden.
# Upstream's own test environment bundles no plugin that registers a toolset.
_FORK_PLUGIN_TOOLSETS_OFF = frozenset({
    "test_session_policy_coding_posture", "test_follow_profile_followups", "test_gui_surface_toolsets",
})


@pytest.fixture(autouse=True)
def _fork_hide_bundled_plugin_toolsets(request, monkeypatch):
    if request.module is None or request.module.__name__.rsplit(".", 1)[-1] not in _FORK_PLUGIN_TOOLSETS_OFF:
        yield
        return
    # Upstream v0.23.6 moved the resolver to tools.toolsets, which reads keys and default platforms
    # together through _plugin_toolset_view.
    from tools import toolsets

    real_keys, real_view = toolsets._get_plugin_toolset_keys, toolsets._plugin_toolset_view
    monkeypatch.setattr(toolsets, "_get_plugin_toolset_keys", lambda: set(real_keys()) - {"shorts"})

    def _view():
        keys, scoped = real_view()
        return set(keys) - {"shorts"}, scoped

    monkeypatch.setattr(toolsets, "_plugin_toolset_view", _view)
    from hermes_cli import tools_config  # binds its own copy of the key reader at import
    monkeypatch.setattr(tools_config, "_get_plugin_toolset_keys", lambda: set(real_keys()) - {"shorts"})
    yield



# ── Upstream's CI-layout tests (owner, 2026-10-23: keep the fork's ci.yml) ───
#
# The fork runs its own .github/workflows/ci.yml and keeps its own tests.yml and docker.yml;
# upstream's orchestrator is .github/workflows/ci.yaml, which the fork does not have. These
# upstream tests assert that layout (ci.yaml's job graph, its e2e/upgrade/release lanes,
# upstream's tests.yml and docker.yml steps), so they cannot pass here and say nothing about
# the fork's CI. Removed at collection by test function, with this note, instead of deleting
# upstream's files (which would conflict on every sync). Every case of each was failing on
# the missing ci.yaml or on the fork's own workflows (PR 489). Re-check this list on each
# upstream merge: remove an entry upstream deleted, add one only for the same reason.
_UPSTREAM_CI_LAYOUT_TESTS = frozenset({
    "tests/ci/test_classify_changes.py"
    "::test_ci_jobs_only_gate_on_detect_outputs_that_detect_actually_declares",
    "tests/ci/test_classify_changes.py::test_real_update_suites_gate_the_merge_when_their_lane_fires",
    # upstream v0.23.x: reads the sparse checkout of upstream's ci.yaml detect job (fork: ci.yml).
    "tests/ci/test_classify_changes.py::test_classifier_runs_in_the_detect_jobs_sparse_checkout",
    # upstream v0.23.x: read upstream's ci.yaml orchestrator or its staged-release docker.yml; the fork
    # runs ci.yml and its own docker.yml.
    "tests/ci/test_canary_e2e.py::test_artifacts_are_named_for_the_commit_under_test",
    "tests/ci/test_ci_concurrency_cancel.py::test_only_pr_and_side_branch_dispatch_runs_are_superseded",
    "tests/ci/test_docker_release_concurrency.py::test_release_calls_are_isolated_by_caller_run_and_phase",
    "tests/ci/test_docker_release_concurrency.py::test_standalone_calls_keep_ref_or_pr_scoped_concurrency",
    "tests/ci/test_timings_report_running_job.py::test_ci_yaml_cuts_the_gate_at_a_step_it_runs_before_the_report",
    "tests/ci/test_tree_guard_routing.py::test_a_one_file_pr_runs_every_tree_guard_once",
    "tests/ci/test_update_ci_routing.py::test_a_canary_e2e_run_reaches_every_e2e_suite",
    "tests/ci/test_clean_worktree_check.py::test_every_checkout_job_ends_with_the_clean_worktree_step",
    "tests/ci/test_e2e_tmux_required.py::test_the_e2e_job_requires_tmux",
    "tests/ci/test_live_comment.py::test_the_merge_gate_never_shows_as_a_job_in_the_comment",
    "tests/ci/test_stable_release_commit_threading.py::test_every_call_forwards_the_commit",
    "tests/ci/test_stable_release_commit_threading.py::test_every_checkout_follows_the_commit_input",
    "tests/ci/test_stable_release_commit_threading.py::test_every_reusable_lane_accepts_a_commit",
    "tests/ci/test_stable_release_commit_threading.py"
    "::test_no_lane_shares_a_concurrency_group_with_pushes_to_the_default_branch",
    "tests/ci/test_stable_release_commit_threading.py"
    "::test_no_lane_uses_the_controller_commit_as_the_commit_under_test",
    "tests/ci/test_stable_release_graph.py::test_all_applicable_ci_jobs_are_aggregated",
    "tests/ci/test_stable_release_graph.py::test_docker_dev_stamp_checkout_has_release_history",
    "tests/ci/test_stable_release_graph.py::test_docker_recovery_refuses_to_replace_a_divergent_version_tag",
    "tests/ci/test_stable_release_graph.py"
    "::test_packaged_stamp_writers_receive_versions_without_rewriting_python_metadata",
    "tests/ci/test_stable_release_graph.py::test_release_gates_extract_consumer_facing_versions",
    "tests/ci/test_update_ci_routing.py::test_every_detect_output_a_lane_sets_is_consumed_by_some_job",
    "tests/ci/test_update_ci_routing.py"
    "::test_every_set_lane_reaches_its_consumer_whatever_the_other_lanes_say",
    "tests/ci/test_update_ci_routing.py::test_marker_corpus_change_runs_every_language_that_reads_it",
    "tests/ci/test_update_ci_routing.py::test_pull_requests_and_main_pushes_never_run_e2e",
    "tests/ci/test_update_ci_routing.py::test_replay_rejects_ineffective_required_step",
    "tests/ci/test_update_ci_routing.py::test_replay_uses_executed_gate_output",
    "tests/ci/test_update_ci_routing.py::test_selection_receipt_does_not_require_the_native_jobs_venv",
    "tests/ci/test_update_ci_routing.py::test_strict_acceptance_dispatch_reaches_every_e2e_suite",
    "tests/ci/test_update_ci_routing.py::test_update_owner_change_dispatches_its_suites_end_to_end",
    "tests/ci/test_update_ci_routing.py::test_update_path_change_reaches_the_suites_that_consume_it",
    "tests/ci/test_update_ci_routing.py::test_update_path_change_selects_every_suite_that_exercises_it",
    "tests/ci/test_update_transitive_routing.py"
    "::test_second_hop_update_change_dispatches_real_update_consumers",
    # upstream v1.0.x: read upstream's ci.yaml (the Windows ARM64 leg, the release sequencer's and
    # release resume's view of its jobs); the fork runs ci.yml.
    "tests/ci/test_update_ci_routing.py"
    "::test_windows_arm64_is_path_gated_on_prs_and_fails_open_on_push_and_release",
    "tests/scripts/test_release_resume.py"
    "::test_a_retry_run_alone_decides_the_claims_state_and_its_auto_waivers",
    "tests/scripts/test_release_resume.py::test_a_branch_dispatched_lookalike_run_never_decides_the_claim",
    "tests/scripts/test_release_resume.py"
    "::test_a_retry_gate_reads_reused_jobs_as_passed_and_auto_waives_a_red_leg",
    "tests/scripts/test_release_sequencer.py::test_the_pass_that_observes_a_failure_reruns_it_once_only_for_infra",
    "tests/scripts/test_release_sequencer.py::test_a_publish_that_died_before_the_retarget_is_repaired",
    # upstream v1.0.x: the release waiver/publishable/failure-report gates, the CI budget check and the
    # required-results gate read upstream's ci.yaml job graph; test_gha_expr reads the cache keys of
    # upstream's staged-release docker.yml. The fork runs ci.yml and its own docker.yml.
    "tests/ci/test_check_ci_budgets.py"
    "::test_ci_budget_workflow_step_guards_with_hash_files_and_runs_cleanly",
    "tests/ci/test_check_ci_budgets.py"
    "::test_every_ci_workflow_job_is_budgeted_or_explicitly_exempt",
    "tests/ci/test_required_results.py::test_gate_scripts_run_from_the_gate_jobs_sparse_checkout",
    "tests/scripts/test_release_failure_report.py"
    "::test_only_a_blocking_infra_red_reruns_and_auto_waived_legs_never_do",
    "tests/scripts/test_release_failure_report.py"
    "::test_relabelling_a_verdict_changes_only_the_report_text",
    "tests/scripts/test_release_failure_report.py"
    "::test_the_acceptance_gate_passes_a_red_test_leg_and_writes_the_failure_report",
    "tests/scripts/test_release_failure_report.py"
    "::test_verdicts_separate_auto_waived_legs_from_blocking_jobs",
    "tests/scripts/test_release_publishable.py"
    "::test_a_run_still_finishing_after_its_tests_needs_accept_pending_not_accept_waived",
    "tests/scripts/test_release_publishable.py"
    "::test_a_run_still_testing_is_publishable_once_its_publishable_gate_passed",
    "tests/scripts/test_release_publishable.py"
    "::test_the_pending_report_and_release_note_name_every_pending_and_failed_test",
    "tests/scripts/test_release_waiver.py"
    "::test_a_job_is_a_waivable_leg_exactly_when_nothing_but_an_aggregator_waits_on_it",
    "tests/scripts/test_release_waiver.py"
    "::test_a_red_best_effort_job_never_blocks_the_auto_waive_of_a_flaky_leg",
    "tests/scripts/test_release_waiver.py"
    "::test_a_red_test_leg_is_auto_waived_and_a_red_build_still_blocks",
    "tests/scripts/test_release_waiver.py::test_a_waived_red_caller_needs_a_listed_red_it_names",
    "tests/scripts/test_release_waiver.py"
    "::test_a_waived_run_that_ends_red_is_green_for_publication_only_while_every_red_is_waived",
    "tests/scripts/test_release_waiver.py"
    "::test_auto_waive_never_empties_a_platforms_update_coverage",
    "tests/scripts/test_release_waiver.py"
    "::test_only_an_executed_leg_is_waivable_and_its_lanes_gate_is_excused_only_alongside_it",
    "tests/scripts/test_release_waiver.py"
    "::test_planners_are_refused_and_reusable_workflow_legs_are_waivable",
    "tests/scripts/test_release_waiver.py"
    "::test_publication_reads_the_attempts_waivers_and_skips_a_malformed_one",
    "tests/scripts/test_release_waiver.py"
    "::test_waive_records_the_waiver_on_the_finished_attempt_then_reruns_its_failed_jobs",
    "tests/scripts/test_release_waiver.py"
    "::test_waive_refuses_a_build_job_and_a_green_or_absent_job",
    "tests/scripts/test_stable_release.py"
    "::test_a_not_applicable_windows_arm_reads_as_skipped_never_as_a_pass",
    # upstream v1.0.8: reads the buildx cache-key steps of upstream's docker.yml (the fork's has none).
    "tests/ci/test_cache_write_scopes.py::test_image_builds_share_one_layer_disk_per_image_across_events",
    # upstream v1.1.x: the PR deflake lane and the advisory perf jobs of upstream's ci.yaml, and the release
    # failure report's reading of that job graph; the fork runs ci.yml (owner's OK, 2026-12-28).
    "tests/ci/test_stable_release_graph.py::test_an_advisory_ci_job_can_never_fail_a_release",
    "tests/ci/test_update_ci_routing.py::test_pr_deflake_requires_a_known_file_list",
    "tests/ci/test_update_ci_routing.py"
    "::test_pr_desktop_core_deflake_runs_only_for_pr_touched_core_specs_and_never_on_push_or_release",
    "tests/scripts/test_release_failure_report.py"
    "::test_only_network_errors_in_the_failed_build_step_can_trigger_a_rerun",
    "tests/scripts/test_release_failure_report.py::test_shared_start_error_blocks_shared_end_rerun",
})


def pytest_collection_modifyitems(config, items):
    removed = [item for item in items if item.nodeid.split("[", 1)[0] in _UPSTREAM_CI_LAYOUT_TESTS]
    if removed:
        config.hook.pytest_deselected(items=removed)
        items[:] = [item for item in items if item not in removed]
