#!/usr/bin/env python3
"""Select the Python test files a pull request's changed files can affect.

Reads a JSON list of changed paths from ``CHANGED_FILES`` and answers which
files from the full-run test set a PR actually needs. CI can then hand that
list to ``scripts/run_tests_parallel.py --files-from`` instead of slicing all
~9,000 test files.

The selector walks the import graph: a test is selected when it transitively
imports a changed module (or a module that a changed data file sits beside).
String constants are scanned too, because ``mock.patch("a.b.c")`` and
``importlib.import_module("a.b")`` name a dependency without an import
statement.

Contract — *fail open, never closed*. A narrow answer is only safe when the
selector is sure; anything it cannot prove narrow must become the full suite,
exactly as CI runs it today:

* An empty diff means we have no information (push, manual dispatch, or the
  compare API's 300-file cap), so everything runs.
* A file that defines how tests are collected, sliced, or imported can change
  every test's behaviour, however small the edit looks.
* A test helper (a ``.py`` under ``tests/`` without the ``test_`` prefix) is
  imported by tests that do not name it in ``test_files``, so it is untouchable.
* A path missing from ``git ls-files`` was deleted or is the old side of a
  rename; the surviving file's tests are not knowable from the diff alone.
* A source file that will not parse cannot contribute graph edges, so we
  cannot claim to know its dependents.
* When the selected files carry more than ``FULL_SHARE`` of the suite's
  estimated wall time, slicing is pointless: run the suite.

The graph only ever *adds* edges (parent packages, conftests, string
mentions). Over-selecting costs runner minutes; under-selecting costs a red
``main``, which is the trade this module exists to avoid.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import math
import os
import posixpath
import subprocess
import sys
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

# scripts/ci is not a package, so resolve the repo root and scripts/ the way
# classify_changes.py does before importing either sibling.
_REPO_ROOT = Path(__file__).resolve().parents[2]
for _entry in (str(_REPO_ROOT), str(_REPO_ROOT / "scripts")):
    if _entry not in sys.path:
        sys.path.append(_entry)

import run_tests_parallel
from hermes_agent.compat.finder import current_name
from hermes_agent.compat.moves import MOVES

_spec = importlib.util.spec_from_file_location(
    "select_tests_classify_changes",
    _REPO_ROOT / "scripts" / "ci" / "classify_changes.py",
)
classify_changes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(classify_changes)

_py_irrelevant = classify_changes._py_irrelevant
_is_catalog_data = classify_changes._is_catalog_data
original_path = classify_changes.original_path


@dataclass(frozen=True)
class Selection:
    """The selector's answer; ``files`` is empty exactly when ``mode == "full"``."""

    mode: str
    reason: str
    files: list[str]
    slices: int


# Tests that must see every PR whatever its diff: the plugin loader, the tool
# registry and toolsets, and the discovery guard are the harness that every
# other test runs through. A change anywhere can break them, and no import
# edge points back to them. The boundary lint reads the whole tree as text, so
# five plugin PRs in a row merged green and left main red (2026-12-29).
ALWAYS_RUN: tuple[str, ...] = (
    "tests/plugins/test_plugin_loader.py",
    "tests/tools/test_registry.py",
    "tests/tools/test_toolsets.py",
    "tests/scripts/test_check_tool_discovery.py",
    "tests/scripts/test_boundary_lint.py",
)

# How tests are collected, sliced and imported. A change here can alter every
# test's result, so the suite runs whole.
FULL_SUITE_FILES: frozenset[str] = frozenset({
    "pyproject.toml",  # pytest config plus dependency resolution
    "uv.lock",  # the resolved environment every test imports from
    "scripts/run_tests.sh",  # the runner CI invokes
    "scripts/run_tests_parallel.py",  # discovery, slicing and the subprocess model
    "scripts/ci/select_tests.py",  # this selector (a bad edit under-selects)
    "scripts/ci/classify_changes.py",  # the CI lane routing this list feeds
    "hermes_agent/compat/moves.py",  # the rename table every import lookup reads
})
# Workflow edits can change the command line, and the packaging/PM tree and
# compat finder change how modules resolve. Fixtures and fakes are read by
# tests that do not import them, so the graph cannot see their dependents.
FULL_SUITE_PREFIXES: tuple[str, ...] = (
    ".github/",
    "pm/",
    "hermes_agent/compat/",
    "tests/fakes/",
    "tests/fixtures/",
    "tests/_fixtures/",
)
# Pytest configuration and conftests are discovered by walking, not importing.
FULL_SUITE_BASENAMES: frozenset[str] = frozenset({
    "conftest.py",
    "pytest.ini",
    "setup.cfg",
    "tox.ini",
})
# Files whose module-name strings are data, not imports: their import statements still count,
# their string constants do not. Each one is imported, directly or through the root conftest,
# by thousands of tests, so a single data string in it links all of them to that module and
# everything the module reaches. tests/ci/test_select_tests_tree_fork.py holds the real tree to
# a narrow selection, so a new hub like these fails main's full run instead of silently making
# every PR run the whole suite again.
DATA_STRING_FILES: frozenset[str] = frozenset({
    "hermes_logging.py",  # COMPONENT_PREFIXES: logger-name prefixes per log file
    "tests/_fixtures/pooled_state_reset.py",  # (module, attrs) tables read via sys.modules
})
# Lazy edges (an import inside a function, a module named in a string) a path from a test to a
# changed module may use. Zero would miss a test whose code calls into the change; unlimited
# selected every test (see _reachable).
LAZY_HOPS: int = 1
# Above this fraction of the suite's estimated time, a selection saves nothing.
FULL_SHARE: float = 0.4
# A selected slice aims at this fraction of a full slice's load. A full slice runs ~25 min, so
# 0.2 is ~5 min of tests per slice: a selection gets as many slices as that takes, up to the
# full count. Scaling slices by the selected share alone gave an 18% selection 2 slices (~18 min).
SLICE_TARGET_SHARE: float = 0.2


def parse_changed(raw: str | None) -> list[str] | None:
    """Paths from the ``CHANGED_FILES`` JSON list, or ``None`` when unusable."""
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(item, str) for item in value):
        return None
    return value


def _module_name(path: str) -> str | None:
    """``a/b/c.py`` -> ``a.b.c``; ``a/b/__init__.py`` -> ``a.b``."""
    if not path.endswith(".py"):
        return None
    stem = path[:-3]
    if stem == "__init__":
        return None
    stem = stem.removesuffix("/__init__")
    return stem.replace("/", ".") or None


def _package_name(path: str, module: str) -> str:
    """The package a relative import resolves against.

    A normal module's package is its own name minus the last part; an
    ``__init__`` is itself the package.
    """
    if posixpath.basename(path) == "__init__.py":
        return module
    return module.rpartition(".")[0]


def _longest_known_module(value: str, known: frozenset[str]) -> str | None:
    """The longest known module that ``value`` names or is dotted under.

    Covers ``mock.patch("plugins.social.inbox.fetch")`` and
    ``importlib.import_module("tools.x")`` without executing either.
    """
    if value in known:
        return value
    if "." not in value:
        return None
    parts = value.split(".")
    for size in range(len(parts) - 1, 0, -1):
        candidate = ".".join(parts[:size])
        if candidate in known:
            return candidate
    return None


def _is_sys_modules(node: ast.AST) -> bool:
    """``sys.modules`` as an expression."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "modules"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _non_import_strings(tree: ast.AST) -> set[int]:
    """Ids of string constants whose position proves they import nothing.

    A module name read from ``sys.modules`` (``.get``, ``.pop``, ``[...]``,
    ``in``) touches a module only if something else already imported it, and a
    logger name is just a name. Counting either as an import turned one test
    fixture that resets ~60 modules by name, and one logging table of
    component prefixes, into edges from every test to most of the tree
    (2026-12: every PR ran the full suite).
    """
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            reads_sys_modules = isinstance(func, ast.Attribute) and _is_sys_modules(func.value)
            names_a_logger = (isinstance(func, ast.Attribute) and func.attr == "getLogger") or (
                isinstance(func, ast.Name) and func.id == "getLogger"
            )
            if reads_sys_modules or names_a_logger:
                skip.update(id(arg) for arg in node.args[:1])
        elif isinstance(node, ast.Subscript) and _is_sys_modules(node.value):
            skip.add(id(node.slice))
        elif isinstance(node, ast.Compare) and any(
            _is_sys_modules(right) for right in node.comparators
        ):
            skip.add(id(node.left))
    return skip


def _is_type_checking(node: ast.If) -> bool:
    """``if TYPE_CHECKING:`` / ``if typing.TYPE_CHECKING:``, which never runs."""
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _lazy_node_ids(tree: ast.AST) -> set[int]:
    """Ids of every node that does not run when the module is imported.

    Function and lambda bodies run only when called, and ``if TYPE_CHECKING``
    never runs. Class bodies and module-level ``try``/``if`` blocks run at
    import, so they stay eager.
    """
    lazy: set[int] = set()
    stack: list[tuple[ast.AST, bool]] = [(tree, False)]
    while stack:
        node, inside = stack.pop()
        if inside:
            lazy.add(id(node))
        for child in ast.iter_child_nodes(node):
            child_lazy = inside or isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            ) or (isinstance(node, ast.If) and _is_type_checking(node) and child in node.body)
            stack.append((child, child_lazy))
    return lazy


def _collect_names(
    tree: ast.AST, package: str, known: frozenset[str], *, strings: bool = True,
) -> tuple[set[str], set[str]]:
    """Every module name a file mentions, as (eager, lazy), before rename mapping.

    Eager names are imported when the module itself is imported. Lazy names
    are imported inside a function (or only for type checkers), or named by a
    string constant (``mock.patch("a.b")``, ``import_module("a.b")``): they
    load only on the path that calls them. ``strings=False`` keeps import
    statements only, for the files in ``DATA_STRING_FILES``.
    """
    eager: set[str] = set()
    lazy: set[str] = set()
    skip = _non_import_strings(tree) if strings else set()
    lazy_ids = _lazy_node_ids(tree)
    for node in ast.walk(tree):
        names = lazy if id(node) in lazy_ids else eager
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".") if package else []
                if node.level > 1:
                    parts = parts[: max(0, len(parts) - (node.level - 1))]
                base = ".".join([*parts, base]) if base else ".".join(parts)
            if base:
                names.add(base)
            for alias in node.names:
                if alias.name == "*":
                    continue
                names.add(f"{base}.{alias.name}" if base else alias.name)
        elif (
            strings
            and isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skip
        ):
            module = _longest_known_module(node.value, known)
            if module:
                lazy.add(module)
    return eager, lazy - eager


def _resolve_module(
    name: str, known: frozenset[str], moves: Mapping[str, str],
) -> str | None:
    """Map ``name`` through the rename table and keep the longest known module."""
    mapped = current_name(name, moves)
    candidate = mapped if mapped is not None else name
    if not candidate:
        return None
    parts = candidate.split(".")
    for size in range(len(parts), 0, -1):
        prefix = ".".join(parts[:size])
        if prefix in known:
            return prefix
    return None


def _full_reason(path: str, all_files: set[str]) -> str | None:
    """Why ``path`` forces the full suite, or ``None`` when it is ordinary."""
    # A moved file is judged by its old path too: these rules are about where
    # a file lives and what reads it, and the old location may be load-bearing.
    for candidate in dict.fromkeys((path, original_path(path))):
        if candidate in FULL_SUITE_FILES:
            return f"{path} can change every test"
        if candidate.startswith(FULL_SUITE_PREFIXES):
            return f"{path} can change every test"
        if candidate.startswith("tests/") and run_tests_parallel._SKIP_PARTS & set(candidate.split("/")[:-1]):
            # tests/e2e, tests/integration and tests/docker run in their own jobs, never in the
            # unit slices this selects for, so their helpers and conftests cannot widen them.
            continue
        if posixpath.basename(candidate) in FULL_SUITE_BASENAMES:
            return f"{path} is pytest configuration or a conftest"
        if (
            candidate.startswith("tests/")
            and candidate.endswith(".py")
            and not posixpath.basename(candidate).startswith("test_")
        ):
            return f"{path} is a shared test helper"
    if path not in all_files:
        return f"{path} is not in the tree (deleted or the old side of a rename)"
    return None


def _estimate(files: list[str] | set[str], durations: Mapping[str, float]) -> float:
    """Sum the cached per-file wall time, falling back to the runner's default."""
    return sum(
        durations.get(path, run_tests_parallel._DEFAULT_FILE_DURATION) for path in files
    )


def _fail_open(
    changed: list[str], all_set: set[str], full_slices: int,
) -> Selection | None:
    """Return the fail-open answer for an empty or suite-wide diff, else ``None``."""
    if not changed:
        return Selection(
            "full",
            "no diff (push, manual run or the compare API cap)",
            [],
            full_slices,
        )

    for path in changed:
        reason = _full_reason(path, all_set)
        if reason:
            return Selection("full", reason, [], full_slices)
    return None


def _parse_graph(
    repo_root: Path,
    py_paths: list[str],
    module_paths: Mapping[str, str | None],
    known: frozenset[str],
    changed_set: set[str],
    moves: Mapping[str, str],
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, str]] | str:
    """Read and parse every Python file once, building the eager and lazy import graphs.

    A test file's own lazy names are eager: the test body is the path it
    exercises, so its in-function imports and patch targets always run.
    """
    # module -> modules it imports at import time / only when called (each file parsed once).
    dependencies: dict[str, set[str]] = {}
    lazy_dependencies: dict[str, set[str]] = {}
    texts: dict[str, str] = {}

    for path in py_paths:
        module = module_paths[path]
        if not module:
            continue
        try:
            text = (repo_root / path).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            if path in changed_set:
                return f"cannot parse {path}"
            continue
        texts[path] = text
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            if path in changed_set:
                return f"cannot parse {path}"
            dependencies[module] = set()
            continue

        package = _package_name(path, module)
        strings = path not in DATA_STRING_FILES
        eager_names, lazy_names = _collect_names(tree, package, known, strings=strings)
        if posixpath.basename(path).startswith("test_"):
            eager_names, lazy_names = eager_names | lazy_names, set()
        eager = _resolve_all(eager_names, package, known, moves)
        dependencies[module] = eager
        lazy_dependencies[module] = _resolve_all(lazy_names, package, known, moves) - eager

    return dependencies, lazy_dependencies, texts


def _resolve_all(
    names: set[str], package: str, known: frozenset[str], moves: Mapping[str, str],
) -> set[str]:
    """Resolve collected names to known modules, dropping the unknown."""
    found: set[str] = set()
    for name in names:
        resolved = _resolve_module(name, known, moves)
        if resolved is None and package:
            # A bare `import _helper` of a sibling: pytest's rootdir insertion and a script
            # run by path put the file's own directory on sys.path. Without this edge, a
            # product change reached only through such a helper would skip its tests.
            resolved = _resolve_module(f"{package}.{name}", known, moves)
        if resolved:
            found.add(resolved)
    return found


def _add_structural_edges(
    dependencies: dict[str, set[str]],
    known: frozenset[str],
    py_set: set[str],
    test_paths: list[str],
    module_paths: Mapping[str, str | None],
) -> None:
    """Add the edges package imports and pytest create without an import statement."""
    # Importing a.b.c runs a/__init__.py and a/b/__init__.py first, so the
    # module depends on each package init above it that exists.
    for module in known:
        deps = dependencies.setdefault(module, set())
        parts = module.split(".")
        for size in range(1, len(parts)):
            ancestor = ".".join(parts[:size])
            if f"{ancestor.replace('.', '/')}/__init__.py" in py_set:
                deps.add(ancestor)

    # Pytest imports every conftest.py from a test's directory up to the
    # root, whether or not the test imports it by name.
    for path in test_paths:
        module = module_paths.get(path) or _module_name(path)
        if not module:
            continue
        deps = dependencies.setdefault(module, set())
        directory = posixpath.dirname(path)
        while True:
            conftest = posixpath.join(directory, "conftest.py") if directory else "conftest.py"
            if conftest in py_set:
                conftest_module = module_paths.get(conftest) or _module_name(conftest)
                if conftest_module:
                    deps.add(conftest_module)
            if not directory:
                break
            directory = posixpath.dirname(directory)


def _seeds(
    remaining: list[str],
    module_paths: Mapping[str, str | None],
    py_by_dir: Mapping[str, set[str]],
) -> tuple[set[str], list[str]] | str:
    """Turn changed paths into seed modules, or the reason no owner exists."""
    seeds: set[str] = set()
    orphan_trees: list[str] = []
    for path in remaining:
        if path.endswith(".py"):
            module = module_paths.get(path) or _module_name(path)
            if module:
                seeds.add(module)
            continue
        # A data file has no module: its owner is every Python file in the
        # nearest directory below the repo root that holds one.
        directory = posixpath.dirname(path)
        owner: set[str] | None = None
        while directory:
            if directory in py_by_dir:
                owner = py_by_dir[directory]
                break
            directory = posixpath.dirname(directory)
        if owner is not None:
            seeds |= owner
        elif "/" in path:
            # No Python under its own tree owns it (a cron prompt, a skill). The root modules
            # are not its owner: every test imports them, so they would select the whole suite.
            # A test that reads it names it, or globs its tree: match the tree by text.
            orphan_trees.append(path.split("/", 1)[0] + "/")
        elif "" in py_by_dir:
            seeds |= py_by_dir[""]  # a root data file: the root modules may read it
        else:
            return f"no Python owner for {path}"
    return seeds, orphan_trees


def _reachable(
    seeds: set[str],
    dependencies: Mapping[str, set[str]],
    lazy_dependencies: Mapping[str, set[str]] | None = None,
) -> set[str]:
    """Every module that reaches a seed through eager edges and at most ``LAZY_HOPS`` lazy ones.

    Counted transitively, lazy edges fuse the tree: on 2026-12-21 2,666 of 4,138
    production modules sat in one import cycle (``hermes_cli.main`` imports every
    subcommand in a function, and hundreds of modules import ``main`` the same way),
    so a change anywhere in it selected every test. Eager edges are what importing a
    module really loads; a lazy edge is a call path that may or may not run.
    """
    reverse: dict[str, set[str]] = {}
    for module, deps in dependencies.items():
        for dependency in deps:
            reverse.setdefault(dependency, set()).add(module)
    lazy_reverse: dict[str, set[str]] = {}
    for module, deps in (lazy_dependencies or {}).items():
        for dependency in deps:
            lazy_reverse.setdefault(dependency, set()).add(module)

    # Selected = every test that depends on a seed; walk the reverse edges from the
    # seeds instead of each test's forward closure. ``hops`` holds the fewest lazy
    # edges any path to a module used, so a module is revisited only on a cheaper path.
    hops: dict[str, int] = dict.fromkeys(seeds, 0)
    queue = deque(seeds)
    while queue:
        module = queue.popleft()
        used = hops[module]
        for dependent in reverse.get(module, ()):
            if hops.get(dependent, LAZY_HOPS + 1) > used:
                hops[dependent] = used
                queue.append(dependent)
        if used < LAZY_HOPS:
            for dependent in lazy_reverse.get(module, ()):
                if hops.get(dependent, LAZY_HOPS + 1) > used + 1:
                    hops[dependent] = used + 1
                    queue.append(dependent)
    return set(hops)


def _mentioned(
    test_paths: list[str],
    selected: set[str],
    remaining: list[str],
    orphan_trees: list[str],
    all_files: list[str],
    texts: Mapping[str, str],
    repo_root: Path,
) -> set[str]:
    """Select tests that name a changed data path in their text, not by import."""
    # Text mentions catch data files a test reads by name rather than
    # imports: the repo-relative path, or a basename unique in the tree.
    basenames = Counter(posixpath.basename(path) for path in all_files)
    needles: list[str] = list(orphan_trees)
    for path in remaining:
        needles.append(path)
        basename = posixpath.basename(path)
        if basenames[basename] == 1:
            needles.append(basename)
    mentioned: set[str] = set()
    if needles:
        for path in test_paths:
            if path in selected:
                continue
            text = texts.get(path)
            if text is None:
                try:
                    text = (repo_root / path).read_text(
                        encoding="utf-8-sig", errors="replace"
                    )
                except OSError:
                    continue
            if any(needle in text for needle in needles):
                mentioned.add(path)
    return mentioned


def _finish(
    selected: set[str],
    test_paths: list[str],
    durations: Mapping[str, float],
    full_slices: int,
    changed: list[str],
) -> Selection:
    """Add the always-run harness and decide the final files and slice count."""
    test_set = set(test_paths)
    selected.update(path for path in ALWAYS_RUN if path in test_set)

    suite_time = _estimate(test_paths, durations)
    selected_time = _estimate(selected, durations)
    if suite_time <= 0:
        return Selection("full", "the suite has no measurable time", [], full_slices)
    if selected_time > FULL_SHARE * suite_time:
        percent = round(100 * selected_time / suite_time)
        return Selection(
            "full", f"selection is {percent}% of suite time", [], full_slices
        )

    slice_count = min(
        full_slices,
        max(1, math.ceil(full_slices * selected_time / suite_time / SLICE_TARGET_SHARE)),
    )
    files = sorted(selected)
    reason = (
        f"{len(files)} of {len(test_paths)} test files affected by "
        f"{len(changed)} changed files"
    )
    return Selection("selected", reason, files, slice_count)


def select(
    changed: list[str],
    *,
    repo_root: Path,
    py_files: list[str],
    all_files: list[str],
    test_files: list[str],
    durations: dict[str, float],
    full_slices: int,
    moves: Mapping[str, str] | None = None,
) -> Selection:
    """Decide whether this diff runs the full suite or a selected slice of it."""
    moves = MOVES if moves is None else moves

    all_set = set(all_files)
    fail_open = _fail_open(changed, all_set, full_slices)
    if fail_open is not None:
        return fail_open

    # Prose, frontend trees, nix/docker meta and catalog entry data are not
    # importable or read by the Python suite; drop them before the graph run.
    remaining = [
        path for path in changed if not (_py_irrelevant(path) or _is_catalog_data(path))
    ]

    test_paths = sorted(set(test_files))
    test_set = set(test_paths)
    py_paths = sorted(set(py_files))
    py_set = set(py_paths)
    module_paths = {path: _module_name(path) for path in py_paths}
    known = frozenset(module for module in module_paths.values() if module)

    selected: set[str] = set()

    if remaining:
        changed_set = set(remaining)
        parsed = _parse_graph(repo_root, py_paths, module_paths, known, changed_set, moves)
        if isinstance(parsed, str):
            return Selection("full", parsed, [], full_slices)
        dependencies, lazy_dependencies, texts = parsed

        _add_structural_edges(dependencies, known, py_set, test_paths, module_paths)

        py_by_dir: dict[str, set[str]] = {}
        for path, module in module_paths.items():
            if module:
                py_by_dir.setdefault(posixpath.dirname(path), set()).add(module)

        seeded = _seeds(remaining, module_paths, py_by_dir)
        if isinstance(seeded, str):
            return Selection("full", seeded, [], full_slices)
        seeds, orphan_trees = seeded

        reachable = _reachable(seeds, dependencies, lazy_dependencies)

        for path in test_paths:
            module = module_paths.get(path) or _module_name(path)
            if module and module in reachable:
                selected.add(path)
        selected.update(path for path in remaining if path in test_set)

        selected.update(
            _mentioned(
                test_paths, selected, remaining, orphan_trees, all_files, texts, repo_root
            )
        )

    return _finish(selected, test_paths, durations, full_slices, changed)


def _git_ls_files(repo_root: Path, *patterns: str) -> list[str]:
    """Tracked files (repo-relative posix), optionally filtered by a pathspec."""
    completed = subprocess.run(
        ["git", "ls-files", *patterns],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return sorted(line for line in completed.stdout.splitlines() if line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="file list for --files-from")
    parser.add_argument("--full-slices", type=int, default=8)
    args = parser.parse_args(argv)

    changed = parse_changed(os.environ.get("CHANGED_FILES"))
    py_files = _git_ls_files(_REPO_ROOT, "*.py")
    all_files = _git_ls_files(_REPO_ROOT)
    test_files = [
        Path(run_tests_parallel._format_file(path, _REPO_ROOT)).as_posix()
        for path in run_tests_parallel._discover_files(
            [_REPO_ROOT / root for root in run_tests_parallel._DEFAULT_ROOTS]
        )
    ]
    durations = run_tests_parallel._load_durations(_REPO_ROOT)

    selection = select(
        changed,
        repo_root=_REPO_ROOT,
        py_files=py_files,
        all_files=all_files,
        test_files=test_files,
        durations=durations,
        full_slices=args.full_slices,
    )

    print(
        json.dumps({
            "mode": selection.mode,
            "reason": selection.reason,
            "selected": len(selection.files),
            "slices": selection.slices,
        }),
        flush=True,
    )
    print(selection.reason, file=sys.stderr)
    for path in selection.files[:200]:
        print(path, file=sys.stderr)
    if len(selection.files) > 200:
        print(f"... and {len(selection.files) - 200} more", file=sys.stderr)

    if selection.mode == "selected":
        Path(args.out).write_text(
            "".join(f"{path}\n" for path in selection.files), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
