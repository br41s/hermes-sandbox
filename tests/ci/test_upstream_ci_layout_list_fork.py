"""Fork: every entry of the root conftest's _UPSTREAM_CI_LAYOUT_TESTS names a test that exists.

The list deselects upstream tests that read upstream's own CI layout (ci.yaml, its docker.yml and
tests.yml), which the fork replaces with ci.yml and its own workflows (merge runbook, "Traps").
A deselection that outlives its test hides nothing but reads as coverage, and a renamed upstream
test would silently come back un-deselected: so an entry must name a real test function.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _entries() -> frozenset:
    tree = ast.parse((ROOT / "conftest.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_UPSTREAM_CI_LAYOUT_TESTS"
                                                for t in node.targets):
            return frozenset(ast.literal_eval(node.value.args[0]))
    raise AssertionError("_UPSTREAM_CI_LAYOUT_TESTS not found in the root conftest.py")


def _defined(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_every_entry_names_an_existing_test():
    stale = []
    for entry in sorted(_entries()):
        file, _, name = entry.partition("::")
        path = ROOT / file
        if not path.is_file() or name not in _defined(path):
            stale.append(entry)
    assert not stale, "stale _UPSTREAM_CI_LAYOUT_TESTS entries (drop or rename them):\n  " + "\n  ".join(stale)


def test_the_fork_still_lacks_the_layout_the_entries_read():
    # The reason every entry exists. If the fork ever runs upstream's ci.yaml again, the list goes.
    assert not (ROOT / ".github/workflows/ci.yaml").exists()
    assert (ROOT / ".github/workflows/ci.yml").is_file()
