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
SKIP_SETTINGS=0
SKIP_PROFILE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --pack) PACK="$2"; shift 2 ;;
    --target-home) TARGET_HOME="$2"; shift 2 ;;
    --models) MODELS_FILE="$2"; shift 2 ;;
    --skip-settings-merge) SKIP_SETTINGS=1; shift ;;
    --skip-profile) SKIP_PROFILE=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COPILOT_HOME="$TARGET_HOME/.copilot"
CLAUDE_HOME="$TARGET_HOME/.claude"
AGENT_OS_HOME="$TARGET_HOME/.agent-os"
MODELS_JSON="${MODELS_FILE:-$SCRIPT_DIR/core/models.default.json}"

echo "Installing Dual-Plane Agent OS -> $TARGET_HOME (pack=$PACK)"

# 1. Install 4 portable agents into ~/.copilot/agents/ (and ~/.claude/agents/ if Claude exists)
mkdir -p "$COPILOT_HOME/agents"
cp "$SCRIPT_DIR"/core/agents/*.agent.md "$COPILOT_HOME/agents/"
echo "  [ok] Agents -> $COPILOT_HOME/agents"

if [ -d "$CLAUDE_HOME" ]; then
  mkdir -p "$CLAUDE_HOME/agents"
  cp "$SCRIPT_DIR"/core/agents/*.agent.md "$CLAUDE_HOME/agents/"
  echo "  [ok] Agents -> $CLAUDE_HOME/agents"
fi

# 2. Install human-grade-engineering skill
mkdir -p "$COPILOT_HOME/skills/human-grade-engineering"
cp "$SCRIPT_DIR"/core/skills/human-grade-engineering/* "$COPILOT_HOME/skills/human-grade-engineering/"
echo "  [ok] Skill  -> $COPILOT_HOME/skills/human-grade-engineering"

# 3. Install Copilot CLI Dynamic Workflow extension
mkdir -p "$COPILOT_HOME/extensions/dual-plane-mission"
cp "$SCRIPT_DIR/core/workflows/dual-plane-mission/extension.mjs" "$COPILOT_HOME/extensions/dual-plane-mission/extension.mjs"
echo "  [ok] Workflow extension -> $COPILOT_HOME/extensions/dual-plane-mission"

# 4. Install Plane-0 verifiers, contracts, hooks, launchers, cockpit, and Tier-3 spawner
mkdir -p "$AGENT_OS_HOME/core/verifiers" "$AGENT_OS_HOME/core/contracts" "$AGENT_OS_HOME/core/bin" "$AGENT_OS_HOME/core/hooks" "$AGENT_OS_HOME/core/launchers"
cp "$SCRIPT_DIR"/core/verifiers/*.py "$AGENT_OS_HOME/core/verifiers/"
cp "$SCRIPT_DIR"/core/contracts/*.json "$AGENT_OS_HOME/core/contracts/"
cp "$SCRIPT_DIR"/core/bin/*.py "$AGENT_OS_HOME/core/bin/"
cp "$SCRIPT_DIR"/core/hooks/*.py "$SCRIPT_DIR"/core/hooks/*.json "$AGENT_OS_HOME/core/hooks/"
cp "$SCRIPT_DIR"/core/launchers/*.sh "$SCRIPT_DIR"/core/launchers/*.ps1 "$AGENT_OS_HOME/core/launchers/"
cp "$SCRIPT_DIR/core/AGENTS.md" "$AGENT_OS_HOME/AGENTS.md"
cp "$SCRIPT_DIR/core/copilot-instructions-snippet.md" "$AGENT_OS_HOME/copilot-instructions-snippet.md"
cp "$SCRIPT_DIR/core/models.default.json" "$AGENT_OS_HOME/models.default.json"
chmod +x "$AGENT_OS_HOME"/core/verifiers/*.py "$AGENT_OS_HOME"/core/bin/*.py "$AGENT_OS_HOME"/core/hooks/*.py "$AGENT_OS_HOME"/core/launchers/*.sh
echo "  [ok] Runtime verifiers, cockpit, hooks, launchers & spawner -> $AGENT_OS_HOME"

# 4b. Append Dual-Plane reflex to ~/.copilot/copilot-instructions.md if absent
CI_PATH="$COPILOT_HOME/copilot-instructions.md"
if ! grep -q "Dual-Plane Orchestration" "$CI_PATH" 2>/dev/null; then
  printf "\n" >> "$CI_PATH"
  cat "$SCRIPT_DIR/core/copilot-instructions-snippet.md" >> "$CI_PATH"
  echo "  [ok] Added Dual-Plane orchestration reflex -> $CI_PATH"
fi

# 5. Merge subagents routing into ~/.copilot/settings.json (with backup)
PYTHON_BIN=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import sys; assert sys.version_info >= (3, 9)" >/dev/null 2>&1; then
    PYTHON_BIN="$cand"
    break
  fi
done

if [ "$SKIP_SETTINGS" -eq 0 ] && [ -n "$PYTHON_BIN" ]; then
  "$PYTHON_BIN" - "$COPILOT_HOME/settings.json" "$MODELS_JSON" <<'PY'
import json, pathlib, shutil, sys
from datetime import datetime, timezone

settings_path = pathlib.Path(sys.argv[1])
models_path = pathlib.Path(sys.argv[2])
settings_path.parent.mkdir(parents=True, exist_ok=True)
data = {}
if settings_path.exists():
    raw = settings_path.read_text(encoding="utf-8").strip()
    if raw:
        data = json.loads(raw)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    shutil.copy2(settings_path, settings_path.with_suffix(f".json.bak.{stamp}"))

preset = json.loads(models_path.read_text(encoding="utf-8"))
preset_sub = preset.get("subagents", {})

data.setdefault("experimental", True)
data.setdefault("showReasoning", True)
data.setdefault("effortLevel", preset.get("effortLevel", "xhigh"))
data.setdefault("contextTier", preset.get("contextTier", "long_context"))
footer = data.setdefault("footer", {})
footer.setdefault("showModelEffort", preset.get("footer", {}).get("showModelEffort", True))

sub = data.setdefault("subagents", {})
sub.setdefault("maxConcurrency", preset_sub.get("maxConcurrency", 4))
sub.setdefault("contextManagementTools", preset_sub.get("contextManagementTools", True))
agents = sub.setdefault("agents", {})
for k, v in preset_sub.get("agents", {}).items():
    cur = agents.get(k)
    if not isinstance(cur, dict) or cur.get("model") in (None, "", "inherit"):
        agents[k] = dict(v)
    else:
        for fk, fv in v.items():
            cur.setdefault(fk, fv)

settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"  [ok] Configured default heterogeneous models -> {settings_path}")
PY
fi

# 6. Wire 1-word shell launchers (chief, eng, cockpit, wt-new) into ~/.bashrc (and ~/.zshrc if present)
if [ "$SKIP_PROFILE" -eq 0 ]; then
  MARKER="# >>> dual-plane-agent-os core launchers >>>"
  END_MARKER="# <<< dual-plane-agent-os core launchers <<<"
  for rc in "$TARGET_HOME/.bashrc" "$TARGET_HOME/.zshrc"; do
    if [ "$rc" = "$TARGET_HOME/.zshrc" ] && [ ! -f "$rc" ] && ! command -v zsh >/dev/null 2>&1; then
      continue
    fi
    touch "$rc"
    if ! grep -qF "$MARKER" "$rc" 2>/dev/null; then
      {
        printf "\n%s\n" "$MARKER"
        printf '[ -f "$HOME/.agent-os/core/launchers/launchers.sh" ] && source "$HOME/.agent-os/core/launchers/launchers.sh"\n'
        printf "%s\n" "$END_MARKER"
      } >> "$rc"
      echo "  [ok] Wired launchers (chief, eng, cockpit, wt-new) -> $rc"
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

echo "Install complete! Open a new shell (or source ~/.bashrc) and type: chief (Gemini 4 Neon #1), eng (GPT-6.2 Astra #2), or cockpit."
