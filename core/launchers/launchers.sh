#!/usr/bin/env bash
# core/launchers/launchers.sh — Portable 1-word bash/zsh launchers for Dual-Plane Agent OS.
# Sourced from ~/.bashrc / ~/.zshrc by install.sh.
# Override defaults via env vars: AGENT_OS_PRINCIPAL_MODEL, AGENT_OS_BUILDER_MODEL, AGENT_OS_CLI.

_agent_os_run_cli() {
  local cli="${AGENT_OS_CLI:-copilot}"
  if [[ "$cli" == *" "* ]]; then
    # shellcheck disable=SC2086
    $cli -- "$@"
  else
    "$cli" "$@"
  fi
}

# Plane 1 Principal (#1): Gemini 4 Neon · Extra High · Long Context (983K)
chief() {
  local m="${AGENT_OS_PRINCIPAL_MODEL:-gemini-4-neon}"
  _agent_os_run_cli --model "$m" --reasoning-effort xhigh --context long_context --yolo "$@"
}

# Plane 2 Deep Builder (#2): Gemini 4 Neon · High · Long Context (override via AGENT_OS_BUILDER_MODEL)
eng() {
  local m="${AGENT_OS_BUILDER_MODEL:-gemini-4-neon}"
  _agent_os_run_cli --model "$m" --reasoning-effort high --context long_context --yolo "$@"
}

# Unified Mission & Deliverable Cockpit (scans current directory by default)
cockpit() {
  local out="$HOME/.agent-os/cockpit.html"
  local script="$HOME/.agent-os/core/bin/cockpit.py"
  if [ "$#" -gt 0 ]; then
    python3 "$script" --html "$out" "$@"
  else
    python3 "$script" --roots "$PWD" --html "$out"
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
