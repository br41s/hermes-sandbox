"""Fork: the upstream-merge ty gate fails only on errors new against main AND the upstream tag."""

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "upstream_merge_ty_gate.py"
_spec = importlib.util.spec_from_file_location("upstream_merge_ty_gate", _PATH)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


def test_parses_the_lines_lint_diff_prints():
    stderr = (
        "tui_gateway/rpc_dispatch.py:46: [unresolved-reference] Name `_err` used when not defined\n"
        "::error file=x.py,line=1,title=ty::ignored annotation\n"
        "ty gate failed: 1 new blocking type error(s)\n"
    )
    assert gate.parse_blocking(stderr) == [
        ("tui_gateway/rpc_dispatch.py", 46, "unresolved-reference", "Name `_err` used when not defined"),
    ]


def test_only_errors_new_against_both_bases_count():
    upstream_code = ("tui_gateway/a.py", 10, "unresolved-reference", "upstream's own")
    fork_debt = ("cron/fork_ext/b.py", 5, "missing-attribute", "already on main")
    merge_bug = ("cron/scheduler.py", 99, "unresolved-reference", "Name `_gone` used when not defined")
    vs_main = [upstream_code, merge_bug]
    vs_upstream = [fork_debt, ("cron/scheduler.py", 120, "unresolved-reference", "Name `_gone` used when not defined")]
    assert gate.intersect(vs_main, vs_upstream) == [merge_bug]   # matched without the line number


def test_intersection_is_a_multiset():
    e = ("m.py", 1, "r", "same message")
    assert gate.intersect([e, e], [e]) == [e]
