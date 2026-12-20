#!/usr/bin/env bash
# Claude Code PreToolUse hook (Bash): run `./dev.sh check` and `./dev.sh test`
# before Claude runs `git commit`. Exit 2 blocks the commit and shows Claude why.
#
# Fails open (allows the commit) in Claude Code cloud sessions and on machines
# where dependencies aren't installed, so it never wedges an unprovisioned run.
# Portable to macOS (bash 3.2, BSD grep) and Linux; no jq needed.

input="$(cat)"

# Only act on commands that run `git commit` (also `git -C <dir> commit`).
printf '%s' "$input" | grep -Eq 'git (-C [^ ]+ )?commit' || exit 0

# Skip in Claude Code on the web / cloud sessions.
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] && exit 0

root="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
cd "$root" || exit 0

if [ ! -d .venv ] || [ ! -d frontend/node_modules ]; then
  echo "pre-commit-check: dependencies not installed (run ./dev.sh install); skipping check/test." >&2
  exit 0
fi

if ! ./dev.sh check >&2; then
  echo "pre-commit-check: ./dev.sh check failed; fix the errors before committing." >&2
  exit 2
fi

if ! ./dev.sh test >&2; then
  echo "pre-commit-check: ./dev.sh test failed; fix the failing tests before committing." >&2
  exit 2
fi

exit 0
