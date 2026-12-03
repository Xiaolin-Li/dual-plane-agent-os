#!/usr/bin/env bash
# packs/vm-ops/run_background.sh — Event-gated zero-spin background worker runner for Linux / Cloud VMs.
# Usage:
#   run_background.sh --probe "<cmd>" --state /tmp/watch.json --brief /path/.work/brief.json [--model <id>] [--tmux]
set -euo pipefail

AGENT_OS_HOME="${AGENT_OS_HOME:-$HOME/.agent-os}"
PROBE_CMD=""
STATE_FILE=""
BRIEF_FILE=""
MODEL="${WORKER_MODEL:-}"
USE_TMUX=0

while [ $# -gt 0 ]; do
  case "$1" in
    --probe) PROBE_CMD="$2"; shift 2 ;;
    --state) STATE_FILE="$2"; shift 2 ;;
    --brief) BRIEF_FILE="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --tmux)  USE_TMUX=1; shift ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [ ! -f "$AGENT_OS_HOME/core/bin/spawn_worker.py" ]; then
  echo "Missing spawn_worker.py. Re-run install.sh --with-optional --pack vm-ops" >&2
  exit 1
fi

# 1. Disk/health preflight (fail closed before spawning on a full VM disk)
bash "$AGENT_OS_HOME/packs/vm-ops/vm_preflight.sh" "$HOME"

# 2. Optional zero-token delta gate
if [ -n "$PROBE_CMD" ]; then
  if [ -z "$STATE_FILE" ]; then
    echo "ERROR: --state is required with --probe" >&2
    exit 2
  fi
  set +e
  python3 "$AGENT_OS_HOME/core/verifiers/watch_delta.py" --cmd "$PROBE_CMD" --state "$STATE_FILE"
  DELTA_RC=$?
  set -e
  if [ "$DELTA_RC" -eq 2 ]; then
    echo "No state delta detected; skipping worker launch (0 tokens spent)."
    exit 0
  elif [ "$DELTA_RC" -ne 0 ]; then
    echo "Delta probe failed (exit $DELTA_RC); aborting launch." >&2
    exit "$DELTA_RC"
  fi
fi

if [ -z "$BRIEF_FILE" ]; then
  echo "ERROR: --brief is required" >&2
  exit 2
fi

CMD=(python3 "$AGENT_OS_HOME/core/bin/spawn_worker.py" --brief "$BRIEF_FILE")
if [ -n "$MODEL" ]; then
  CMD+=(--model "$MODEL")
fi

if [ "$USE_TMUX" -eq 1 ] && command -v tmux >/dev/null 2>&1; then
  SESSION="agent-os-$(date +%H%M%S)"
  tmux new-session -d -s "$SESSION" -- "${CMD[@]}"
  echo "Started detached tmux session: $SESSION"
else
  "${CMD[@]}"
fi
