"""Would approval install this skill draft, and does it say something new?

The operations run on an in-memory view of the skills with ``skill_manager_tool``'s own
validators and the patch tool's own matcher, so the answer is the one approval would give.
The security scan is the exception: it needs the files on disk and still runs on approval.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any, Iterable, Optional

from tools import skill_manager_tool as smt
from tools.skill_manager_batch import _op_shape_error

SKILL_MD = "SKILL.md"
# Added text at least this alike, in the same skill, is the same lesson said twice.
SAME_TEXT = 0.85
# Shorter additions (a pointer line, a renamed flag) are only compared word for word.
MIN_WORDS = 12


# (draft id, its operations), oldest first.
Waiting = list[tuple[str, list[dict[str, Any]]]]


class Refused(Exception):
    """An operation approval would reject; the message is the tool's own."""


def bare_name(name: str) -> str:
    """``category/skill`` and ``skill`` are the same skill."""
    return Path(name).name


def operations_of(payload: Any) -> list[dict[str, Any]]:
    """The operations of a ``skill_manage`` call or of a waiting draft, each with its skill's name.
    Empty for a malformed one, which the tool itself refuses before saving it."""
    if not isinstance(payload, dict):
        return []
    batch = payload.get("operations")
    raw = batch if batch is not None else [payload]
    if not isinstance(raw, list):
        return []
    default = payload.get("name")
    operations = [{**op, "name": op.get("name") or default} for op in raw if isinstance(op, dict)]
    if len(operations) != len(raw) or not all(
            isinstance(op["name"], str) and op["name"] and op.get("action") in smt._ACTION_HANDLERS
            for op in operations):
        return []
    return operations


def new_text(op: dict[str, Any]) -> str:
    """The text an operation brings, whichever slot holds it."""
    return next((str(op[key]) for key in ("content", "file_content", "new_string") if op.get(key)), "")


def _label(op: dict[str, Any]) -> str:
    if op["action"] in ("create", "edit") or op.get("content") or not op.get("file_path"):
        return SKILL_MD
    return Path(op["file_path"]).as_posix()


class Installed:
    """The skills on disk. Finding one walks every skill, so one check asks for each only once."""

    def __init__(self) -> None:
        self._dirs: dict[str, Optional[Path]] = {}

    def dir(self, name: str) -> Optional[Path]:
        if name not in self._dirs:
            found = smt._find_skill(name)
            self._dirs[name] = found["path"] if found else None
        return self._dirs[name]


class Library:
    """The installed skills plus the operations applied so far, all in memory."""

    def __init__(self, installed: Installed) -> None:
        self._installed = installed
        self.created: set[str] = set()
        self._deleted: set[str] = set()
        self._files: dict[tuple[str, str], Optional[str]] = {}

    def _dir(self, name: str) -> Optional[Path]:
        return None if bare_name(name) in self._deleted else self._installed.dir(name)

    def copy(self) -> Library:
        twin = Library(self._installed)
        twin.created, twin._deleted, twin._files = set(self.created), set(self._deleted), dict(self._files)
        return twin

    def exists(self, name: str) -> bool:
        return bare_name(name) in self.created or self._dir(name) is not None

    def read(self, name: str, label: str) -> Optional[str]:
        """A file's text, or None when there is none."""
        key = (bare_name(name), label)
        if key in self._files:
            return self._files[key]
        directory = self._dir(name)
        path = directory / label if directory else None
        return path.read_text(encoding="utf-8-sig") if path and path.is_file() else None

    def apply(self, op: dict[str, Any]) -> str:
        """Apply one operation and return the lines it adds; Refused when approval would refuse it."""
        action, name, label = op["action"], op["name"], _label(op)
        _refuse_if(_op_shape_error(action, op))
        _refuse_if(smt._validate_name(name if action == "create" else bare_name(name)))
        if action == "create":
            _refuse_if(smt._validate_category(op.get("category")))
            if self.exists(name):
                raise Refused(f"A skill named '{name}' already exists. Patch it instead.")
        elif not self.exists(name):
            raise Refused(smt._skill_not_found_error(name))
        if action == "delete":
            self._delete(name)
            return ""
        if op.get("file_path") and not op.get("content"):
            _refuse_if(smt._validate_file_path(op["file_path"]))
        before = self.read(name, label)
        if action == "remove_file":
            if before is None:
                raise Refused(f"File '{label}' not found in skill '{name}'.")
            self._files[bare_name(name), label] = None
            return ""
        after = _patched(name, label, before, op) if action == "patch" and not op.get("content") else new_text(op)
        _refuse_if(_text_error(op, label, before, after))
        self._files[bare_name(name), label] = after
        if action == "create":
            self.created.add(name)
        return _added(before or "", after)

    def _delete(self, name: str) -> None:
        name = bare_name(name)
        self.created.discard(name)
        self._deleted.add(name)
        self._files = {key: text for key, text in self._files.items() if key[0] != name}


def _refuse_if(error: Optional[str]) -> None:
    if error:
        raise Refused(error)


def _patched(name: str, label: str, before: Optional[str], op: dict[str, Any]) -> str:
    from tools.builtin.files.fuzzy import fuzzy_find_and_replace

    if before is None:
        raise Refused(f"File not found: {label}")
    after, count, _strategy, error = fuzzy_find_and_replace(
        before, op["old_string"], op["new_string"], bool(op.get("replace_all")))
    if error or not count:
        raise Refused(f"{error or 'old_string not found'} ({label} of '{name}'). "
                      f"Read it with skill_view and copy the exact text.")
    return after


def _text_error(op: dict[str, Any], label: str, before: Optional[str], after: str) -> Optional[str]:
    """The checks each action runs on the text it is about to write, in the tool's order."""
    writes_file = op["action"] == "write_file"
    if writes_file and len(after.encode("utf-8")) > smt.MAX_SKILL_FILE_BYTES:
        return f"{label} is larger than {smt.MAX_SKILL_FILE_BYTES:,} bytes."
    # write_file is judged without the old size, and does not check a SKILL.md header.
    error = smt._validate_content_size(after, label=label, previous=None if writes_file else before)
    if error or label != SKILL_MD:
        return error
    if not writes_file and (error := smt._validate_frontmatter(after)):
        return error
    return smt._description_budget_error(after, before=before)


def _added(before: str, after: str) -> str:
    """The lines of ``after`` that are not in ``before``."""
    left = Counter(line.strip() for line in before.splitlines())
    added = []
    for line in after.splitlines():
        if left[line.strip()] > 0:
            left[line.strip()] -= 1
        else:
            added.append(line)
    return "\n".join(added).strip()


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def same_text(one: str, other: str) -> bool:
    """Whether two additions say the same, give or take a few words."""
    a, b = _words(one), _words(other)
    if min(len(a), len(b)) < MIN_WORDS:
        return bool(a) and a == b
    pairs_a, pairs_b = Counter(pairwise(a)), Counter(pairwise(b))
    return 2 * sum((pairs_a & pairs_b).values()) / (pairs_a.total() + pairs_b.total()) >= SAME_TEXT


def _identical(one: dict[str, Any], other: dict[str, Any]) -> bool:
    keys = ("action", "content", "file_content", "old_string", "new_string", "replace_all")
    return (bare_name(one["name"]) == bare_name(other["name"]) and _label(one) == _label(other)
            and all((one.get(key) or "") == (other.get(key) or "") for key in keys))


def _apply_all(library: Library, operations: Iterable[dict[str, Any]]) -> list[str]:
    return [library.apply(op) for op in operations]


def _with_waiting(installed: Installed, waiting: Waiting) -> tuple[Library, dict[str, str]]:
    """The library once every installable waiting draft is approved, oldest first, and which draft
    creates each new skill. A draft that no longer installs is skipped: it blocks nothing."""
    library, creators = Library(installed), {}
    for draft_id, operations in waiting:
        trial = library.copy()
        try:
            _apply_all(trial, operations)
        except Refused:
            continue
        creators.update({op["name"]: draft_id for op in operations if op["action"] == "create"})
        library = trial
    return library, creators


def _repeat_of(installed: Installed, op: dict[str, Any], added: str, waiting: Waiting) -> Optional[str]:
    """The waiting draft that already carries this operation, or its text for the same skill."""
    for draft_id, operations in waiting:
        for other in operations:
            if _identical(op, other):
                return draft_id
            if bare_name(op["name"]) != bare_name(other["name"]) or not added:
                continue
            try:
                other_added = Library(installed).apply(other)
            except Refused:  # it builds on another draft: compare all the text it brings
                other_added = new_text(other)
            if same_text(added, other_added):
                return draft_id
    return None


def check(args: dict[str, Any], pending: list[dict[str, Any]]) -> Optional[str]:
    """Why this draft must not be saved, or None. ``pending`` holds the waiting records, oldest first."""
    operations = operations_of(args)
    if not operations:
        return None
    names = {bare_name(op["name"]) for op in operations}
    waiting: Waiting = [
        (str(record["id"]), ops) for record in pending
        if (ops := operations_of(record.get("payload"))) and names & {bare_name(op["name"]) for op in ops}]
    installed = Installed()
    after_waiting, creators = _with_waiting(installed, waiting)
    for index, op in enumerate(operations):
        if op["action"] == "create" and (draft_id := creators.get(op["name"])):
            return (f"{_where(operations, index)}Draft {draft_id} already creates the skill '{op['name']}' and waits "
                    f"for approval. To add to it, patch it or write a file in it.")
    problem = _problem(installed, Library(installed), operations, waiting)
    if problem and problem.fixed_by_waiting and _problem(installed, after_waiting, operations, waiting, True) is None:
        # It builds on a waiting draft (a new skill's next file, a correction of its text).
        # Drafts are approved oldest first, so it will install.
        return None
    return problem.message if problem else None


def _where(operations: list[dict[str, Any]], index: int) -> str:
    return f"operations[{index}]: " if len(operations) > 1 else ""


@dataclass(slots=True, kw_only=True)
class Problem:
    message: str
    fixed_by_waiting: bool


def _problem(installed: Installed, library: Library, operations: list[dict[str, Any]], waiting: Waiting,
             builds_on_waiting: bool = False) -> Optional[Problem]:
    for index, op in enumerate(operations):
        try:
            added = library.apply(op)
        except Refused as error:
            return Problem(message=f"{_where(operations, index)}{error}", fixed_by_waiting=True)
        # A patch of a waiting draft's own text is how that draft gets corrected, so it may
        # look like it; the same operation twice may not.
        correction = builds_on_waiting and op["action"] == "patch"
        if draft_id := _repeat_of(installed, op, "" if correction else added, waiting):
            return Problem(fixed_by_waiting=False, message=(
                f"{_where(operations, index)}Draft {draft_id} already says this about '{op['name']}' and waits for "
                f"approval. Leave it out. To correct that draft, patch the exact text it adds."))
    return None
