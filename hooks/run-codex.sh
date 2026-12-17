#!/bin/sh
set -eu

case "$1:${MNEME_CAPTURE:-}" in
    session-start:off|user-prompt-submit:off) exit 0 ;;
esac

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
export UV_PROJECT_ENVIRONMENT="${PLUGIN_DATA:-${CODEX_HOME:-$HOME/.codex}/plugins/data/mneme}/venv"
export PYTHONPATH="$root"

run_mneme() {
    uv run --frozen --offline --no-sync --project "$root" python -P -m mneme.cli "$@"
}

case "$1" in
    session-start)
        (
            run_mneme import --all --incremental || :
            run_mneme ingest --once || :
            run_mneme compact --auto
        ) </dev/null >/dev/null 2>&1 &
        run_mneme hook codex session-start --source cli
        ;;
    user-prompt-submit) run_mneme hook codex user-prompt-submit --source cli ;;
    mcp) run_mneme mcp ;;
    *) exit 2 ;;
esac
