# Local test runs on the Mac

Status: 2026-12-06. How to get a local result you can trust: a failure means the code is broken,
not the environment.

## The command

```bash
scripts/run_tests.sh <paths>            # or: just test <paths>
scripts/run_tests.sh --files-from list  # many files, one path per line
```

It is the same runner CI uses. On first use, or after a lock change, it builds the checkout's
test environment from `pm/lock.json`: CPython 3.14.9 (python-build-standalone) with SQLite 3.53.1,
the `all` extra (which brings `aiohttp`), and the `dev` and `test` groups. The pinned Python comes
from `~/.hermes/tools`, so the build takes about 20 s. Each test file then runs in its own process.

Do not use instead:

- **The repo `.venv`** (`.venv/bin/python -m pytest`). It is CPython 3.14.0 with SQLite 3.50.4,
  which has the WAL-reset bug, so Hermes falls back to `journal_mode=DELETE` there. CI (asserted
  in `.github/workflows/tests.yml`, "Require a WAL-capable SQLite") and production (the
  Dockerfile builds SQLite 3.53.4 and refuses a vulnerable one) both run WAL. It also lacks
  `aiohttp`, so 39 of those files (gateway, tui_gateway) fail to collect. The runner only uses
  `.venv` as the bootstrap interpreter for pm, never to run tests.
- **One pytest process over many files** (`pytest tests/cron`, `pytest $(cat list)`). CI never
  does this. Module state leaks between files and produces failures CI cannot see. Use it
  only to hunt such leaks.

Measured on 871 files (all of `tests/persistence_sqlite` plus the files touching #578's
modules), main at 9897771c16a / 8d691b57936:

| How | Result |
|---|---|
| `.venv`, one pytest process | 108 failed, 13 errors, 19 min |
| `scripts/run_tests.sh` | 15 failed, 1 error, 10 min |

Of the 108:

- 75 were leaks between files. They pass per file, even on `.venv`, e.g. `*_opens_tracked.py`.
- 23 were DELETE mode, e.g. `test_no_locked_readers_gate.py`: "waited for the writer lock".
- 6 are the macOS failures below.
- 3 were the missing `aiohttp`.
- 1 is a timing flake: `test_recovery_parity.py`, which also failed once under the runner.

The 13 errors were not itemized. Today, collecting the same list with `.venv` gives 39
`No module named 'aiohttp'` errors plus the helper file below.

## Tests that assume Linux (fixed)

CI runs unmarked tests on Linux only (`tests-os.yml` runs just `platforms(...)`-marked tests
on macOS), so these tests assumed Linux and failed here. Since the change that added this
section, each one either skips on macOS through `@pytest.mark.platforms("linux")` (the premise
is Linux-only) or stubs the macOS seam it used to trip over. None fakes `sys.platform`.

| Test | Why it failed here | Now |
|---|---|---|
| `tests/persistence_sqlite/core/test_cross_vm_fs_wal_refusal.py::TestDetectCrossVmFs::test_only_virtiofs_and_9p_mounts_are_flagged` | `_detect_cross_vm_fs` returns False off Linux (`sqlite_support.py:287`) | `platforms("linux")` |
| `tests/persistence_sqlite/core/test_guest_durability_barriers.py::test_guest_barriers_leave_synchronous_alone_when_unset` | macOS forces `synchronous=FULL` (`_enforce_macos_synchronous_full`) | `platforms("linux")` |
| `tests/hermes_cli/test_profiles_run_elsewhere.py::test_a_marker_for_a_link_is_seen_when_the_folders_time_does_not_move` | APFS directory `st_size` grows with entries; ext4's does not | `platforms("linux")` |
| `tests/hermes_cli/test_kanban_db.py::test_infrastructure_spawn_refusal_never_charges_the_card` | `_IS_LINUX` early return in `tools/process_registry.py:439` | patches `process_registry._IS_LINUX` |
| `tests/tui_gateway/test_tui_gateway_server.py` (6, "before agent ready", "slow agent build", "agent build failure") | the darwin sidecar scan starts a thread (`persistence/sqlite/_state/dbfile.py:465`) that the `_FakeThread` stub recorded | `no_sidecar_scan` fixture stubs `iter_deleted_sqlite_sidecar_holders` |
| `tests/hermes_cli/test_update_interrupted_pull.py::test_an_empty_head_answer_keeps_the_marker` | macOS git calls go through `Popen` (`update_custody.py:422`), not the patched `subprocess.run` | an executable no-op `silent-git` script instead of patching `subprocess.run` |
| `tests/hermes_cli/test_update_interrupted_pull.py::test_concurrent_launches_take_turns_and_all_rerun_from_the_restored_tree` | Apple Git's background auto-maintenance repacked the origin while the test cloned it (intermittent) | origin gets `gc.auto=0`, `maintenance.auto=false` |
| `tests/gateway/test_session_client_env.py::test_auto_started_gateway_does_not_inherit_client_behaviour_env` | macOS starts the gateway through launchd (`start_gateway_job`) before `Popen`, and the `Popen` stub caught `launchctl` | stubs `start_gateway_job` to return None |

## Known failure left: this Mac only

| Test | Why it fails here |
|---|---|
| `tests/tui_gateway/test_profiles_list_canonical_session.py::test_canonical_session_scoped_per_profile_db` | `~/.local/bin/node` links into `~/.hermes`, and the live-system guard refuses it. A property of this machine's setup, not of the test: it passes where that link is absent. |

A local failure outside this table is a real failure until shown otherwise.

`tests/gateway/fixtures/persistence_worker.py` is a helper, not a test file: passing it as a
path gives one collection error.

## SQLite journal mode

The runner gives WAL, like CI and production. Hermes still supports DELETE
(`database.journal_mode: delete`, or a vulnerable SQLite), and nothing runs the suite in that
mode today: the DELETE-only test deadlock fixed in #579 got through that way.
