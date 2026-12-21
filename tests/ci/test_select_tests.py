"""Tests for scripts/ci/select_tests.py.

Each case builds a tiny fake repository under ``tmp_path`` and calls
``select()`` with explicit file lists, so the assertions are about the
selector's graph and its fail-open rules, never about this checkout's tree.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "select_tests.py"
_spec = importlib.util.spec_from_file_location("select_tests", _PATH)
_mod = importlib.util.module_from_spec(_spec)
# Register before exec so @dataclass can find the module that defines it.
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)
select = _mod.select
parse_changed = _mod.parse_changed
ALWAYS_RUN = _mod.ALWAYS_RUN


def _write_repo(tmp_path: Path, files: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    for relative, text in files.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    all_files = sorted(files)
    py_files = [path for path in all_files if path.endswith(".py")]
    test_files = [
        path
        for path in py_files
        if Path(path).name.startswith("test_")
        and not ({"e2e", "integration", "docker"} & set(path.split("/")))
    ]
    return all_files, py_files, test_files


def _select(
    tmp_path: Path,
    files: dict[str, str],
    changed: list[str],
    *,
    durations: dict[str, float] | None = None,
    moves: dict[str, str] | None = None,
    full_slices: int = 8,
):
    all_files, py_files, test_files = _write_repo(tmp_path, files)
    return select(
        changed,
        repo_root=tmp_path,
        py_files=py_files,
        all_files=all_files,
        test_files=test_files,
        durations=durations or {},
        full_slices=full_slices,
        moves={} if moves is None else moves,
    )


def test_chain_selects_transitive_dependent(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": "import pkg.b\n",
        "pkg/b.py": "",
        "tests/test_a.py": "import pkg.a\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/b.py"], durations={"tests/test_a.py": 0.1}
    )
    assert result.mode == "selected"
    assert result.files == ["tests/test_a.py"]


def test_bare_sibling_helper_import_keeps_the_edge(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/x.py": "",
        "tests/gateway/peer_helper.py": "import pkg.x\n",
        "tests/gateway/test_b.py": "import peer_helper\n",
        "tests/test_z.py": "",
    }
    result = _select(tmp_path, files, ["pkg/x.py"], durations={"tests/gateway/test_b.py": 0.1})
    assert result.files == ["tests/gateway/test_b.py"]


def test_from_import_resolves_the_submodule(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": "from pkg import mod\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/mod.py"], durations={"tests/test_a.py": 0.1}
    )
    assert result.files == ["tests/test_a.py"]


def test_relative_import_resolves_against_the_package(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": "from . import b\n",
        "pkg/b.py": "",
        "tests/test_a.py": "import pkg.a\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/b.py"], durations={"tests/test_a.py": 0.1}
    )
    assert result.files == ["tests/test_a.py"]


def test_import_inside_a_function_counts(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": "def load():\n    import pkg.b\n",
        "pkg/b.py": "",
        "tests/test_a.py": "import pkg.a\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/b.py"], durations={"tests/test_a.py": 0.1}
    )
    assert result.files == ["tests/test_a.py"]


def test_string_patch_target_is_a_dependency(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": (
            "from unittest import mock\n\n\n"
            "def test_x():\n"
            '    with mock.patch("pkg.mod.func"):\n'
            "        pass\n"
        ),
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/mod.py"], durations={"tests/test_a.py": 0.1}
    )
    assert result.files == ["tests/test_a.py"]


def test_a_lazy_import_counts_one_hop_but_not_two(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": "def load():\n    import pkg.b\n",
        "pkg/b.py": "def load():\n    import pkg.c\n",
        "pkg/c.py": "",
        "tests/test_a.py": "import pkg.a\n",
        "tests/test_b.py": "import pkg.b\n",
        "tests/test_z.py": "",
    }
    durations = {"tests/test_a.py": 0.1, "tests/test_b.py": 0.1, "tests/test_z.py": 10.0}
    result = _select(tmp_path, files, ["pkg/c.py"], durations=durations)
    assert result.files == ["tests/test_b.py"]


def test_eager_edges_around_one_lazy_edge_all_count(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": "import pkg.b\n",
        "pkg/b.py": "def load():\n    import pkg.c\n",
        "pkg/c.py": "import pkg.d\n",
        "pkg/d.py": "",
        "tests/test_a.py": "import pkg.a\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/d.py"], durations={"tests/test_a.py": 0.1, "tests/test_z.py": 10.0}
    )
    assert result.files == ["tests/test_a.py"]


def test_a_type_checking_import_is_lazy(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import pkg.b\n",
        "pkg/b.py": "def load():\n    import pkg.c\n",
        "pkg/c.py": "",
        "tests/test_a.py": "import pkg.a\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/c.py"], durations={"tests/test_a.py": 0.1, "tests/test_z.py": 10.0}
    )
    assert result.files == []


@pytest.mark.parametrize("line", [
    'sys.modules.get("pkg.mod")',
    'sys.modules.pop("pkg.mod", None)',
    'sys.modules["pkg.mod"]',
    '"pkg.mod" in sys.modules',
    'logging.getLogger("pkg.mod")',
])
def test_a_string_that_cannot_import_is_not_a_dependency(tmp_path, line):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": f"import logging\nimport sys\n\n\ndef test_x():\n    {line}\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/mod.py"], durations={"tests/test_a.py": 0.1, "tests/test_z.py": 10.0}
    )
    assert result.files == []


def test_a_data_string_file_keeps_its_imports_but_not_its_strings(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "pkg/real.py": "",
        "hermes_logging.py": 'import pkg.real\nPREFIXES = {"gui": ("pkg.mod",)}\n',
        "tests/test_a.py": "import hermes_logging\n",
        "tests/test_z.py": "",
    }
    durations = {"tests/test_a.py": 0.1, "tests/test_z.py": 10.0}
    assert _select(tmp_path, files, ["pkg/mod.py"], durations=durations).files == []
    assert _select(tmp_path, files, ["pkg/real.py"], durations=durations).files == ["tests/test_a.py"]


def test_changing_a_package_init_selects_submodule_importers(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/sub.py": "",
        "tests/test_a.py": "import pkg.sub\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/__init__.py"], durations={"tests/test_a.py": 0.1}
    )
    assert result.files == ["tests/test_a.py"]


def test_conftest_import_selects_every_test_below_it(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/c.py": "",
        "tests/conftest.py": "import pkg.c\n",
        "tests/test_a.py": "",
        "tests/sub/test_b.py": "",
        "tests_extra/test_decoy.py": "",
    }
    result = _select(
        tmp_path,
        files,
        ["pkg/c.py"],
        durations={"tests/test_a.py": 0.1, "tests/sub/test_b.py": 0.1},
    )
    assert result.mode == "selected"
    assert result.files == ["tests/sub/test_b.py", "tests/test_a.py"]


@pytest.mark.parametrize("files,changed,needle", [
    ({"tests/conftest.py": ""}, ["tests/conftest.py"], "tests/conftest.py"),
    ({"pyproject.toml": ""}, ["pyproject.toml"], "pyproject.toml"),
    (
        {".github/workflows/x.yml": ""},
        [".github/workflows/x.yml"],
        ".github/workflows/x.yml",
    ),
    ({"tests/helpers.py": ""}, ["tests/helpers.py"], "tests/helpers.py"),
    ({"pkg/__init__.py": ""}, ["missing.py"], "missing.py"),
    ({"pkg/__init__.py": ""}, [], "no diff"),
])
def test_full_suite_triggers(tmp_path, files, changed, needle):
    result = _select(tmp_path, files, changed)
    assert result.mode == "full"
    assert result.files == []
    assert result.slices == 8
    assert needle in result.reason


def test_a_changed_test_file_is_selected(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": "import pkg.mod\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["tests/test_a.py"], durations={"tests/test_a.py": 0.1}
    )
    assert result.mode == "selected"
    assert "tests/test_a.py" in result.files


def test_a_changed_e2e_file_is_not_in_the_unit_set(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": "import pkg.mod\n",
        "tests/test_z.py": "",
        "tests/e2e/test_x.py": "import pkg.mod\n",
    }
    result = _select(tmp_path, files, ["tests/e2e/test_x.py"])
    assert result.mode == "selected"
    assert "tests/e2e/test_x.py" not in result.files


def test_readme_only_selects_always_run_entries(tmp_path):
    files = {
        "README.md": "",
        "tests_extra/test_decoy.py": "",
        **{path: "" for path in ALWAYS_RUN},
    }
    result = _select(
        tmp_path,
        files,
        ["README.md"],
        durations={path: 0.1 for path in ALWAYS_RUN},
    )
    assert result.mode == "selected"
    assert result.files == sorted(ALWAYS_RUN)


def test_data_file_selects_dependents_of_its_owner_directory(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "pkg/data.json": "{}",
        "tests/test_a.py": "import pkg.mod\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path, files, ["pkg/data.json"], durations={"tests/test_a.py": 0.1}
    )
    assert result.files == ["tests/test_a.py"]


def test_orphan_data_file_is_matched_by_its_tree_not_owned_by_root_modules(tmp_path):
    # PR #564: social/community.prompt has no Python beside it; the root modules that every
    # test imports must not become its owner, or one prompt edit runs the whole suite.
    files = {
        "run_agent.py": "",
        "social/community.prompt": "x",
        "tests/test_root.py": "import run_agent\n",
        "tests/test_prompts.py": "PROMPTS = 'social/'\n",
        "tests/test_z.py": "",
    }
    result = _select(tmp_path, files, ["social/community.prompt"])
    assert result.mode == "selected"
    assert result.files == ["tests/test_prompts.py"]


def test_e2e_helper_does_not_widen_the_unit_run(tmp_path):
    files = {"tests/e2e/core/_helpers.py": "", "tests/test_a.py": "", "tests/test_z.py": ""}
    result = _select(tmp_path, files, ["tests/e2e/core/_helpers.py"])
    assert result.mode == "selected" and result.files == []


def test_unique_basename_mention_selects_a_test(tmp_path):
    files = {
        "data/unique_name.json": "{}",
        "data/loader.py": "",
        "tests/test_a.py": 'NAME = "unique_name.json"\n',
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path,
        files,
        ["data/unique_name.json"],
        durations={"tests/test_a.py": 0.1},
    )
    assert "tests/test_a.py" in result.files


def test_non_unique_basename_mention_is_ignored(tmp_path):
    files = {
        "a/config.yaml": "",
        "b/config.yaml": "",
        "a/mod.py": "",
        "b/mod.py": "",
        "tests/test_a.py": 'NAME = "config.yaml"\n',
        "tests/test_z.py": "",
    }
    result = _select(tmp_path, files, ["a/config.yaml"])
    assert result.mode == "selected"
    assert "tests/test_a.py" not in result.files


def test_moved_module_name_resolves_to_its_current_module(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": "import oldpkg.mod\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path,
        files,
        ["pkg/mod.py"],
        durations={"tests/test_a.py": 0.1},
        moves={"oldpkg.mod": "pkg.mod"},
    )
    assert result.files == ["tests/test_a.py"]


def test_selection_over_the_time_share_runs_the_full_suite(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": "import pkg.mod\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path,
        files,
        ["pkg/mod.py"],
        durations={"tests/test_a.py": 10.0, "tests/test_z.py": 1.0},
    )
    assert result.mode == "full"
    assert result.files == []
    assert "% of suite time" in result.reason


def test_slices_scale_with_the_selected_time(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": "import pkg.mod\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path,
        files,
        ["pkg/mod.py"],
        durations={"tests/test_a.py": 1.0, "tests/test_z.py": 24.0},
        full_slices=8,
    )
    assert result.mode == "selected"
    # 4% of the suite at a fifth of a full slice's load each: ceil(8 * 0.04 / 0.2) = 2.
    assert result.slices == 2


def test_a_selection_near_the_full_share_gets_every_slice(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": "import pkg.mod\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path,
        files,
        ["pkg/mod.py"],
        durations={"tests/test_a.py": 2.0, "tests/test_z.py": 8.0},
        full_slices=8,
    )
    assert result.mode == "selected"
    assert result.slices == 8


def test_slices_never_drop_below_one(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "tests/test_a.py": "import pkg.mod\n",
        "tests/test_z.py": "",
    }
    result = _select(
        tmp_path,
        files,
        ["pkg/mod.py"],
        durations={"tests/test_a.py": 0.01, "tests/test_z.py": 100.0},
        full_slices=8,
    )
    assert result.mode == "selected"
    assert result.slices == 1


@pytest.mark.parametrize("raw", [None, "", "[]", "not json", '{"a": 1}', "[1]"])
def test_parse_changed_rejects_unusable_input(raw):
    assert parse_changed(raw) is None


def test_parse_changed_reads_a_json_list():
    assert parse_changed('["a.py"]') == ["a.py"]
