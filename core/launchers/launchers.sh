#!/usr/bin/env bash
# core/launchers/launchers.sh — Portable 1-word bash/zsh launchers for Dual-Plane Agent OS.
# Sourced from ~/.bashrc / ~/.bash_profile / ~/.zshrc by install.sh.
# Override defaults via env vars: AGENT_OS_PRINCIPAL_MODEL, AGENT_OS_BUILDER_MODEL, AGENT_OS_CLI.

_agent_os_run_cli() {
  local cli="${AGENT_OS_CLI:-copilot}"
  if [[ -f "$cli" && -x "$cli" ]] || [[ "$cli" != *[[:space:]]* ]]; then
    "$cli" "$@"
  else
    local -a wrapper
    if [ -n "${ZSH_VERSION:-}" ]; then
      read -r -A wrapper <<< "$cli"
    else
      read -r -a wrapper <<< "$cli"
    fi
    "${wrapper[@]}" -- "$@"
  fi
}

_agent_os_python() {
  if [ -n "${AGENT_OS_PYTHON:-}" ] && [ -x "${AGENT_OS_PYTHON}" ]; then
    printf '%s' "$AGENT_OS_PYTHON"
    return 0
  fi
  local cand
  for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -B -c "import sys; assert sys.version_info >= (3, 9)" >/dev/null 2>&1; then
      printf '%s' "$cand"
      return 0
    fi
  done
  printf '%s' "python3"
}

_agent_os_launcher_file="${BASH_SOURCE[0]:-$0}"
_agent_os_model_script="$(cd "$(dirname "$_agent_os_launcher_file")" && pwd)/../bin/set_models.py"

chief() {
  local parsed m eff ctx arg
  local -a cli_args=()
  parsed="$("$(_agent_os_python)" -B "$_agent_os_model_script" chief)" || return 1
  IFS=$'\t' read -r m eff ctx <<< "${parsed%$'\r'}"
  for arg in "$@"; do
    case "$arg" in
      --model|--model=*) m=inherit ;;
      --reasoning-effort|--reasoning-effort=*) eff=inherit ;;
      --context|--context=*) ctx=inherit ;;
      --) break ;;
    esac
  done
  [ "$m" = inherit ] || cli_args+=(--model "$m")
  [ "$eff" = inherit ] || cli_args+=(--reasoning-effort "$eff")
  [ "$ctx" = inherit ] || cli_args+=(--context "$ctx")
  _agent_os_run_cli "${cli_args[@]}" --yolo "$@"
}

# Plane 2 Deep Builder (#2): follows deep-builder routing in ~/.copilot/settings.json
eng() {
  local py copilot_home settings_file parsed m eff ctx
  py="$(_agent_os_python)"
  copilot_home="${COPILOT_HOME:-$HOME/.copilot}"
  settings_file="$copilot_home/settings.json"
  m="gpt-6.2-astra"
  eff="xhigh"
  ctx="long_context"

  if [ -f "$settings_file" ] && command -v "$py" >/dev/null 2>&1; then
    parsed="$("$py" -B - "$settings_file" <<'PY' 2>/dev/null || true
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
d = json.loads(p.read_text(encoding="utf-8-sig"))
a = ((d.get("subagents") or {}).get("agents") or {}).get("deep-builder") or {}
def norm(v, fb):
    if v == "inherit": return ""
    return v.strip() if isinstance(v, str) and v.strip() else fb
print("M=" + norm(a.get("model"), "gpt-6.2-astra"))
print("E=" + norm(a.get("effortLevel"), "xhigh"))
print("C=" + norm(a.get("contextTier"), norm(d.get("contextTier"), "long_context")))
PY
)"
    if [ -n "$parsed" ]; then
      m="$(printf '%s\n' "$parsed" | sed -n 's/^M=//p')"
      eff="$(printf '%s\n' "$parsed" | sed -n 's/^E=//p')"
      ctx="$(printf '%s\n' "$parsed" | sed -n 's/^C=//p')"
    fi
  fi

  if [ -n "${AGENT_OS_BUILDER_MODEL:-}" ]; then
    m="$AGENT_OS_BUILDER_MODEL"
  fi

  local cli_args=()
  [ -n "$m" ] && cli_args+=(--model "$m")
  [ -n "$eff" ] && cli_args+=(--reasoning-effort "$eff")
  [ -n "$ctx" ] && cli_args+=(--context "$ctx")
  cli_args+=(--yolo "$@")
  AGENT_OS_ROLE=builder _agent_os_run_cli "${cli_args[@]}"
}

# Inspect or switch Dual-Plane Agent OS model presets (updates ~/.copilot/settings.json cleanly)
agent-os-preset() {
  local py script
  py="$(_agent_os_python)"
  script="$HOME/.agent-os/core/bin/set_models.py"
  if [ "$#" -eq 0 ]; then
    "$py" -B "$script" status
  elif [ "$1" = "status" ] || [ "$1" = "list" ] || [ "$1" = "apply" ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    "$py" -B "$script" "$@"
  else
    "$py" -B "$script" apply "$@"
  fi
}

agent-os-doctor() {
  "$(_agent_os_python)" -B "$HOME/.agent-os/core/bin/session_doctor.py" "$@"
}

# Unified Mission & Deliverable Cockpit (scans current directory by default)
cockpit() {
  local py out script
  out="$HOME/.agent-os/cockpit.html"
  script="$HOME/.agent-os/core/bin/cockpit.py"
  if [ ! -f "$script" ]; then
    echo "Cockpit is optional. Re-run install with --with-optional (-WithOptional on Windows) to enable it." >&2
    return 1
  fi
  py="$(_agent_os_python)"
  if [ "$#" -gt 0 ]; then
    "$py" -B "$script" --html "$out" "$@" || return $?
  else
    "$py" -B "$script" --roots "$PWD" --html "$out" || return $?
  fi
  echo "Cockpit ready: file://$out"
}

# Create an isolated git worktree under ~/wt (outside workspace root)
wt-new() {
  local repo_path="${1:-}"
  local branch="${2:-}"
  local name="${3:-}"
  local base_ref="${4:-origin/main}"
  if [ -z "$repo_path" ] || [ -z "$branch" ]; then
    echo "Usage: wt-new <repo-path> <branch> [name] [base-ref]" >&2
    return 2
  fi
  local repo_name slug target
  repo_name="$(basename "$(cd "$repo_path" && pwd)")"
  slug="${name:-$(printf '%s' "$branch" | tr -cs 'A-Za-z0-9._-' '-')}"
  mkdir -p "$HOME/wt"
  target="$HOME/wt/${repo_name}-${slug}"
  git -C "$repo_path" fetch origin --quiet
  git -C "$repo_path" worktree add -b "$branch" "$target" "$base_ref" && cd "$target" && echo "Ready in clean worktree: $target"
}
