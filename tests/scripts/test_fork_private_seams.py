"""Tests for scripts/fork_private_seams.py — fork code reaching upstream private names.

What must hold: every way of reaching a private name is seen (``from m import _x``, ``m._x``,
``pkg.m._x`` and ``agent._x``), public and dunder names are not, a new seam is refused, and a
baselined name that upstream removed is reported as gone.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fork_private_seams.py"
UPSTREAM = {"cron/jobs.py", "cron/__init__.py", "utils/url_safety.py", "utils/__init__.py"}


@pytest.fixture(scope="module")
def seams():
    spec = importlib.util.spec_from_file_location("fork_private_seams", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_reach_is_seen(seams):
    source = """
import cron.jobs
import utils.url_safety as us
from cron.jobs import _jobs_lock, load_jobs
from cron import jobs

def f(agent):
    cron.jobs._save_jobs_unlocked()
    us._getaddrinfo("x")
    jobs._hermes_now()
    agent._api_max_retries
    agent.public_thing
    jobs.__name__
"""
    assert seams.seams_in(source, UPSTREAM) == {
        "cron.jobs._jobs_lock", "cron.jobs._save_jobs_unlocked", "cron.jobs._hermes_now",
        "utils.url_safety._getaddrinfo", "agent._api_max_retries",
    }


def test_fork_modules_and_lazy_imports(seams):
    source = """
def f():
    from mine.helpers import _private
    from cron.jobs import _parse_aware
    return _private, _parse_aware
"""
    assert seams.seams_in(source, UPSTREAM) == {"cron.jobs._parse_aware"}


def test_compare_names_only_new_seams(seams):
    baseline = {"a.py": ["cron.jobs._jobs_lock"]}
    current = {"a.py": ["cron.jobs._jobs_lock", "cron.jobs._hermes_now"], "b.py": ["agent._x"]}
    assert seams.compare(current, baseline) == ["a.py: cron.jobs._hermes_now", "b.py: agent._x"]
    assert seams.compare(baseline, baseline) == []


def test_defined_names_sees_guarded_and_imported_bindings(seams):
    module = """
import threading as _threading
from os import path as _path
_jobs_lock = _threading.Lock()
def _hermes_now(): ...
class _Store: ...
try:
    from fast import _parse_aware
except ImportError:
    def _parse_aware(v): ...
if True:
    _FLAG: bool = True
"""
    names = seams.defined_names(module)
    assert {"_threading", "_path", "_jobs_lock", "_hermes_now", "_Store", "_parse_aware", "_FLAG"} <= names
    assert "_gone" not in names


def test_this_tree_matches_its_baseline(seams):
    """The checked-in baseline is current: no new seam, none gone. Needs the upstream tag."""
    tag = (seams.REPO / "UPSTREAM_VERSION").read_text(encoding="utf-8-sig").strip()
    try:
        seams.upstream_files(tag)
    except RuntimeError:
        pytest.skip(f"upstream tag {tag} not fetched")
    assert seams.main([]) == 0


def test_a_removed_upstream_name_is_reported_gone(seams):
    assert seams.gone({"x.py": ["cron.jobs._surely_not_a_real_name"]}) == [
        "x.py: cron.jobs._surely_not_a_real_name no longer exists upstream"]
    assert seams.gone({"x.py": ["agent._anything"]}) == []
