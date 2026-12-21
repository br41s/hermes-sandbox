"""The test selector on this checkout's real tree: a fork change must stay change-scoped.

tests/ci/test_select_tests.py checks the selector's rules on toy repositories. This file
checks the outcome they exist for. On 2026-12-15 an upstream merge added a test fixture
that names ~60 modules in ``sys.modules.get("...")`` resets, and a logging table already
named ``hermes_cli.web_server`` as a logger prefix. With lazy imports counted transitively
on top, a one-line change to a fork webhook selected 100% of the suite, and every PR ran
the full ~40-minute suite for days before anyone noticed. Nothing failed: the selector
fails open by design. This test is what fails instead, on main's full run after the merge
that brings the next hub.

It builds the whole import graph (~13,000 files) once, about a minute on a CI runner.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PATH = _REPO_ROOT / "scripts" / "ci" / "select_tests.py"


@pytest.fixture(scope="module")
def tree_select():
    spec = importlib.util.spec_from_file_location("select_tests_tree_fork", _PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
        rtp = mod.run_tests_parallel
        py_files = mod._git_ls_files(_REPO_ROOT, "*.py")
        all_files = mod._git_ls_files(_REPO_ROOT)
        test_files = [
            Path(rtp._format_file(path, _REPO_ROOT)).as_posix()
            for path in rtp._discover_files([_REPO_ROOT / root for root in rtp._DEFAULT_ROOTS])
        ]
        # Equal weights: the share is then a file count, independent of the duration cache.
        durations = dict.fromkeys(test_files, 1.0)
        # Parse the tree once for every case: the graph does not depend on the diff. This
        # module object is private to this fixture, so the memo cannot leak.
        parse_graph, graphs = mod._parse_graph, {}

        def parse_once(repo_root, py_paths, module_paths, known, changed_set, moves):
            if "graph" not in graphs:
                graphs["graph"] = parse_graph(repo_root, py_paths, module_paths, known, set(), moves)
            eager, lazy, texts = graphs["graph"]
            return {k: set(v) for k, v in eager.items()}, {k: set(v) for k, v in lazy.items()}, texts

        mod._parse_graph = parse_once

        def run(changed: list[str]):
            return mod.select(
                changed,
                repo_root=_REPO_ROOT,
                py_files=py_files,
                all_files=all_files,
                test_files=test_files,
                durations=durations,
                full_slices=8,
            )

        yield run, len(test_files)
    finally:
        sys.modules.pop(spec.name, None)


# A fork route module that the dashboard imports eagerly (the worst ordinary case: every
# test that loads the web server reaches it) and a bundled plugin module (a typical leaf).
@pytest.mark.parametrize("changed,max_share", [
    (["hermes_cli/bl_rental_webhook.py"], 0.30),
    (["plugins/shorts/critic.py"], 0.05),
])
def test_a_fork_change_stays_change_scoped(tree_select, changed, max_share):
    run, total = tree_select
    for path in changed:
        assert (_REPO_ROOT / path).is_file(), f"{path} moved: pick another module for this test"
    result = run(changed)
    assert result.mode == "selected", (
        f"{changed} ran the full suite ({result.reason}). A new import hub probably joined the "
        "graph: trace it from the changed module back to the tests (scripts/ci/select_tests.py "
        "_reachable) and, if its module names are data, add it to DATA_STRING_FILES."
    )
    assert len(result.files) <= max_share * total, (
        f"{changed} selected {len(result.files)} of {total} test files"
    )
