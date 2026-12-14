#!/usr/bin/env bash
# Fork: how many upstream files the fork patches, against an upstream ref (default: UPSTREAM_VERSION).
# ops/upstream-decoupling.md "Upstream merges" records it before and after every upstream merge:
#   scripts/ci/count_upstream_patches.sh v1.0.3            # this checkout vs the tag it merged
#   scripts/ci/count_upstream_patches.sh v0.23.6 origin/main  # before the merge
# "runtime" leaves out tests, CI, docs and generated files; "ci" is .github/. Add --list to print them.
set -euo pipefail
ref="${1:-$(tr -d '[:space:]' < UPSTREAM_VERSION)}"
head="${2:-HEAD}"
list="${3:-}"
changed="$(git diff --name-only --diff-filter=M "$ref" "$head")"
runtime="$(printf '%s\n' "$changed" | grep -vE '^(tests/|tests-js/|\.github/|docs/|website/|apps/docs/)|\.md$|^(uv\.lock|UPSTREAM_VERSION)$|model-catalog\.json$' || true)"
ci="$(printf '%s\n' "$changed" | grep -E '^\.github/' || true)"
count() { [ -n "$1" ] && printf '%s\n' "$1" | wc -l | tr -d ' ' || echo 0; }
echo "runtime=$(count "$runtime") ci=$(count "$ci") (upstream $ref vs $head)"
if [ "$list" = "--list" ]; then printf '%s\n' "$runtime"; fi
