# Hermes Sandbox — Claude Code Instructions

A fork of [NousResearch/hermes-agent](https://github.com/nousresearch/hermes-agent).

**This repo is public. Our prompts, guides and runbooks are not in it.** They live in the private
repo `br41s/hermes-privado`, at the paths they had here (`gap-hunter/*.prompt`, `ops/*.md`,
`AGENT_RENTAL_SETUP.md`, `docker/profiles/*/SOUL.md`, `voz/agents/`, …). Before any work here:

1. Have `hermes-privado` beside this repo: `../hermes-privado`. If it is missing, attach or clone it.
2. Read `../hermes-privado/CLAUDE.md`. It holds the project's rules and overrides nothing below.

A path this repo's code or comments name and you cannot find is there.

- **Nothing internal is written here:** no prompt, runbook, customer name, server address or
  unfixed hole, in files, commits or pull requests.
- **A prompt change is a PR in `hermes-privado`**, where the tests about prompts live too. The
  server downloads its `main` at every boot (`hermes_cli/fork_ext/private_files.py`).
- **Our capability never patches an upstream file.** Use the plugin API.
- **Tests:** `scripts/run_tests.sh <paths>`, never bare `pytest`. Lint:
  `scripts/run-in-hermes-env python scripts/check`.
