#!/usr/bin/env bash
# install.sh — Install Dual-Plane Agent OS on Linux / Cloud VM / macOS (zero external deps).
# Usage:
#   bash install.sh
#   bash install.sh --pack vm-ops
#   bash install.sh --models ./my-models.json --pack vm-ops
#   bash install.sh --target-home /tmp/test-home --pack vm-ops
set -euo pipefail

PACK="none"
TARGET_HOME="$HOME"
MODELS_FILE=""
SYNC_MODELS=0
SKIP_SETTINGS=0
SKIP_PROFILE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --pack) PACK="$2"; shift 2 ;;
    --target-home) TARGET_HOME="$2"; shift 2 ;;
    --models) MODELS_FILE="$2"; shift 2 ;;
    --sync-models) SYNC_MODELS=1; shift ;;
    --skip-settings-merge) SKIP_SETTINGS=1; shift ;;
    --skip-profile) SKIP_PROFILE=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ "$TARGET_HOME" = "$HOME" ] && [ -n "${COPILOT_HOME:-}" ]; then
  COPILOT_HOME_DIR="$COPILOT_HOME"
else
  COPILOT_HOME_DIR="$TARGET_HOME/.copilot"
fi
CLAUDE_HOME="$TARGET_HOME/.claude"
AGENT_OS_HOME="$TARGET_HOME/.agent-os"
MODELS_JSON="${MODELS_FILE:-$SCRIPT_DIR/core/models.default.json}"

PYTHON_BIN=""
for cand in "${AGENT_OS_PYTHON:-}" python3 python; do
  [ -z "$cand" ] && continue
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import sys; assert sys.version_info >= (3, 9)" >/dev/null 2>&1; then
    PYTHON_BIN="$cand"
    break
  fi
done
if [ -z "$PYTHON_BIN" ]; then
  echo "ERROR: Python 3.9+ is required to install Dual-Plane Agent OS." >&2
  exit 1
fi

echo "Installing Dual-Plane Agent OS -> $TARGET_HOME (pack=$PACK)"

# 1. Install 4 portable agents into ~/.copilot/agents/ (and ~/.claude/agents/ if Claude exists)
mkdir -p "$COPILOT_HOME_DIR/agents"
cp "$SCRIPT_DIR"/core/agents/*.agent.md "$COPILOT_HOME_DIR/agents/"
echo "  [ok] Agents -> $COPILOT_HOME_DIR/agents"

if [ -d "$CLAUDE_HOME" ]; then
  mkdir -p "$CLAUDE_HOME/agents"
  cp "$SCRIPT_DIR"/core/agents/*.agent.md "$CLAUDE_HOME/agents/"
  echo "  [ok] Agents -> $CLAUDE_HOME/agents"
fi

# 2. Install human-grade-engineering skill
mkdir -p "$COPILOT_HOME_DIR/skills/human-grade-engineering"
cp "$SCRIPT_DIR"/core/skills/human-grade-engineering/* "$COPILOT_HOME_DIR/skills/human-grade-engineering/"
echo "  [ok] Skill  -> $COPILOT_HOME_DIR/skills/human-grade-engineering"

# 3. Install Copilot CLI Dynamic Workflow extension
mkdir -p "$COPILOT_HOME_DIR/extensions/dual-plane-mission"
cp "$SCRIPT_DIR/core/workflows/dual-plane-mission/extension.mjs" "$COPILOT_HOME_DIR/extensions/dual-plane-mission/extension.mjs"
echo "  [ok] Workflow extension -> $COPILOT_HOME_DIR/extensions/dual-plane-mission"

# 4. Install Plane-0 verifiers, contracts, hooks, launchers, presets, cockpit, and Tier-3 spawner
mkdir -p "$AGENT_OS_HOME/core/verifiers" "$AGENT_OS_HOME/core/contracts" "$AGENT_OS_HOME/core/bin" "$AGENT_OS_HOME/core/hooks" "$AGENT_OS_HOME/core/launchers"
cp "$SCRIPT_DIR"/core/verifiers/*.py "$AGENT_OS_HOME/core/verifiers/"
cp "$SCRIPT_DIR"/core/contracts/*.json "$AGENT_OS_HOME/core/contracts/"
cp "$SCRIPT_DIR"/core/bin/*.py "$AGENT_OS_HOME/core/bin/"
cp "$SCRIPT_DIR"/core/hooks/*.py "$SCRIPT_DIR"/core/hooks/*.json "$AGENT_OS_HOME/core/hooks/"
cp "$SCRIPT_DIR"/core/launchers/*.sh "$SCRIPT_DIR"/core/launchers/*.ps1 "$AGENT_OS_HOME/core/launchers/"
cp "$SCRIPT_DIR"/core/models.*.json "$AGENT_OS_HOME/core/"
cp "$SCRIPT_DIR/core/AGENTS.md" "$AGENT_OS_HOME/AGENTS.md"
cp "$SCRIPT_DIR/core/copilot-instructions-snippet.md" "$AGENT_OS_HOME/copilot-instructions-snippet.md"
cp "$SCRIPT_DIR/core/models.default.json" "$AGENT_OS_HOME/models.default.json"
chmod +x "$AGENT_OS_HOME"/core/verifiers/*.py "$AGENT_OS_HOME"/core/bin/*.py "$AGENT_OS_HOME"/core/hooks/*.py "$AGENT_OS_HOME"/core/launchers/*.sh
echo "  [ok] Runtime verifiers, presets, cockpit, hooks, launchers & spawner -> $AGENT_OS_HOME"

# 4b. Safely update marker-managed Dual-Plane block in ~/.copilot/copilot-instructions.md
"$PYTHON_BIN" -B "$AGENT_OS_HOME/core/bin/sync_instructions.py" \
  --target "$COPILOT_HOME_DIR/copilot-instructions.md" \
  --snippet "$SCRIPT_DIR/core/copilot-instructions-snippet.md"

# 5. Merge model routing into ~/.copilot/settings.json (fill missing by default; --sync-models applies preset)
if [ "$SKIP_SETTINGS" -eq 0 ]; then
  SM_ARGS=(--target-home "$TARGET_HOME" --preset-dir "$AGENT_OS_HOME/core" apply "$MODELS_JSON")
  if [ "$SYNC_MODELS" -eq 0 ]; then
    SM_ARGS+=(--fill-missing)
  fi
  "$PYTHON_BIN" -B "$AGENT_OS_HOME/core/bin/set_models.py" "${SM_ARGS[@]}"
fi

# 6. Wire 1-word shell launchers (chief, eng, agent-os-preset, cockpit, wt-new) into bash/zsh profiles
if [ "$SKIP_PROFILE" -eq 0 ]; then
  MARKER="# >>> dual-plane-agent-os launchers >>>"
  END_MARKER="# <<< dual-plane-agent-os launchers <<<"
  ZSH_RC="${ZDOTDIR:-$TARGET_HOME}/.zshrc"
  if [ "$TARGET_HOME" != "$HOME" ]; then
    ZSH_RC="$TARGET_HOME/.zshrc"
  fi

  RC_TARGETS=("$TARGET_HOME/.bashrc")
  if [ -f "$TARGET_HOME/.bash_profile" ] && ! grep -q '\.bashrc' "$TARGET_HOME/.bash_profile" 2>/dev/null; then
    RC_TARGETS+=("$TARGET_HOME/.bash_profile")
  fi
  if [ -f "$ZSH_RC" ] || command -v zsh >/dev/null 2>&1; then
    RC_TARGETS+=("$ZSH_RC")
  fi

  for rc in "${RC_TARGETS[@]}"; do
    mkdir -p "$(dirname "$rc")"
    touch "$rc"
    if ! grep -qF "# >>> dual-plane-agent-os" "$rc" 2>/dev/null; then
      {
        printf "\n%s\n" "$MARKER"
        printf '[ -f "$HOME/.agent-os/core/launchers/launchers.sh" ] && source "$HOME/.agent-os/core/launchers/launchers.sh"\n'
        printf "%s\n" "$END_MARKER"
      } >> "$rc"
      echo "  [ok] Wired launchers (chief, eng, agent-os-preset, cockpit, wt-new) -> $rc"
    else
      echo "  [ok] Launchers already wired -> $rc"
    fi
  done
fi

# 7. Optional Linux / Cloud VM Pack
if [ "$PACK" = "vm-ops" ]; then
  mkdir -p "$AGENT_OS_HOME/packs/vm-ops"
  cp "$SCRIPT_DIR"/packs/vm-ops/* "$AGENT_OS_HOME/packs/vm-ops/"
  chmod +x "$AGENT_OS_HOME"/packs/vm-ops/*.sh
  echo "  [ok] Pack vm-ops -> $AGENT_OS_HOME/packs/vm-ops"
  if [ "$TARGET_HOME" = "$HOME" ]; then
    bash "$AGENT_OS_HOME/packs/vm-ops/vm_preflight.sh" "$HOME" || true
  fi
fi

echo "Install complete! Open a new shell (or source ~/.bashrc) and type: chief, eng, agent-os-preset, or cockpit."
