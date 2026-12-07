"""HX901: a raw ``sqlite3.connect`` kept beyond its function can hang interpreter exit; it blocks,
and a waiver (the caller always closes it) silences it."""

from __future__ import annotations

import ast

import pytest

from scripts.code_health.config import RULES_BY_ID, rule_applies
from scripts.code_health.py_rules import CHECKERS, Ctx, canonical_tree
from tests.scripts.test_code_health import _commit, _repo, _verdict


def _hits(src: str) -> list[int]:
    return sorted(set(CHECKERS["HX901"](canonical_tree(ast.parse(src)), Ctx())))


@pytest.mark.parametrize("src, flagged", [
    # red: an attribute/subscript slot outlives the call
    ("import sqlite3\nclass C:\n    def f(self):\n        self._conn = sqlite3.connect('x.db')\n", True),
    ("import sqlite3\nclass C:\n    def f(self):\n        self._local.conn = sqlite3.connect('x.db')\n", True),
    ("import sqlite3\nclass C:\n    def f(self):\n        conn = self._local.conn = sqlite3.connect('x.db')\n", True),
    ("import sqlite3\nclass C:\n    def f(self):\n        self._conn: object = sqlite3.connect('x.db')\n", True),
    ("import sqlite3\nclass C:\n    def f(self):\n        self._slots['db'] = sqlite3.connect('x.db')\n", True),
    # red: handed back to the caller
    ("import sqlite3\ndef f():\n    return sqlite3.connect('x.db')\n", True),
    ("import sqlite3\ndef f():\n    conn = sqlite3.connect('x.db')\n    return conn\n", True),
    ("import sqlite3\ndef f():\n    conn: object = sqlite3.connect('x.db')\n    return conn\n", True),
    # red: the aliased spellings resolve to the same API
    ("import sqlite3 as s\nclass C:\n    def f(self):\n        self._conn = s.connect('x.db')\n", True),
    ("from sqlite3 import connect\ndef f():\n    return connect('x.db')\n", True),
    # green: a factory that stays silent at exit, or a handle the scope closes
    ("import sqlite3\nclass C:\n    def f(self):\n"
     "        self._conn = sqlite3.connect('x.db', factory=ExitSafeConnection)\n", False),
    ("import sqlite3\ndef f():\n    return sqlite3.connect('x.db', factory=ExitSafeConnection)\n", False),
    ("import sqlite3, contextlib\nwith contextlib.closing(sqlite3.connect('x.db')) as c:\n    pass\n", False),
    ("import sqlite3\ndef f():\n    yield sqlite3.connect('x.db')\n", False),
    ("import sqlite3\ndef f():\n    conn = sqlite3.connect('x.db')\n    conn.close()\n", False),
    ("import sqlite3\ndef f():\n    with sqlite3.connect('x.db') as conn:\n        return conn.total_changes\n", False),
    # a return in a sibling scope does not make this local long-lived
    ("import sqlite3\ndef f():\n    conn = sqlite3.connect('x.db')\ndef g(conn):\n    return conn\n", False),
    # a local helper named connect is not the API
    ("def connect(x):\n    return x\ndef f():\n    return connect('x.db')\n", False),
])
def test_exit_unsafe_connect_shapes(src, flagged):
    assert bool(_hits(src)) is flagged, src


@pytest.mark.parametrize("path, applies", [
    ("hermes_cli/backup.py", True), ("gateway/x.py", True),
    ("tests/test_x.py", False), ("scripts/ci/x.py", False), ("optional-skills/x/y.py", False),
])
def test_scope_skips_single_profile_paths(path, applies):
    assert rule_applies(RULES_BY_ID["HX901"], path) is applies


def test_rule_blocks():
    assert RULES_BY_ID["HX901"].blocking is True


_OLD = "import sqlite3\n\n\ndef old(home):\n    return sqlite3.connect(str(home / 'kanban.db'))\n"
_NEW = "import sqlite3\n\n\ndef new(home):\n    return sqlite3.connect(str(home / 'kanban.db'))\n"


def _judge(tmp_path, capsys, head):
    repo, _ = _repo(tmp_path)
    base = _commit(repo, {"pkg/s.py": _OLD})
    return _verdict(repo, base, head, capsys)


def test_new_hit_blocks(tmp_path, capsys):
    code, out = _judge(tmp_path, capsys, {"pkg/t.py": _NEW})
    assert code == 1, out
    assert "HX901" in out and "ExitSafeConnection" in out, out


def test_waiver_silences(tmp_path, capsys):
    waived = _NEW.replace("'kanban.db'))", "'kanban.db'))  # health: allow HX901 -- closed in finally")
    code, out = _judge(tmp_path, capsys, {"pkg/t.py": waived})
    assert code == 0 and "0 blocking" in out and "closed in finally" in out, out
