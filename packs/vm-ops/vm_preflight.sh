#!/usr/bin/env bash
# packs/vm-ops/vm_preflight.sh — Health and disk-space preflight for Linux / Azure VM hosts.
# Prevents silent agent/service failures caused by full root disks or missing CLI binaries.
set -euo pipefail

WARN_PCT="${VM_DISK_WARN_PCT:-80}"
FAIL_PCT="${VM_DISK_FAIL_PCT:-92}"
TARGET_PATH="${1:-$HOME}"

echo "=== Dual-Plane Agent OS · VM Preflight ($(hostname) · $(date -u +%Y-%m-%dT%H:%M:%SZ)) ==="

# 1. Disk usage gate
USAGE_PCT="$(df -P "$TARGET_PATH" | awk 'NR==2 {gsub("%","",$5); print $5}')"
AVAIL_HUMAN="$(df -h "$TARGET_PATH" | awk 'NR==2 {print $4}')"
echo "Disk ($TARGET_PATH): ${USAGE_PCT}% used (${AVAIL_HUMAN} free)"

EXIT_CODE=0
if [ "$USAGE_PCT" -ge "$FAIL_PCT" ]; then
  echo "FAIL: Disk usage ${USAGE_PCT}% >= ${FAIL_PCT}% ceiling. Clear caches/logs before running background agents."
  EXIT_CODE=1
elif [ "$USAGE_PCT" -ge "$WARN_PCT" ]; then
  echo "WARN: Disk usage ${USAGE_PCT}% >= ${WARN_PCT}% threshold. Schedule cleanup soon."
fi

# 2. Memory check
if command -v free >/dev/null 2>&1; then
  free -h | awk 'NR==1 || NR==2 {print "Mem: " $0}'
fi

# 3. Required tools & installed agents
for bin in python3 git copilot claude tmux; do
  if command -v "$bin" >/dev/null 2>&1; then
    printf "  [ok]      %-10s -> %s\n" "$bin" "$(command -v "$bin")"
  else
    printf "  [missing] %-10s\n" "$bin"
  fi
done

# 4. Core agent install check
AGENT_DIR="${COPILOT_HOME:-$HOME/.copilot}/agents"
if [ -d "$AGENT_DIR" ]; then
  COUNT="$(find "$AGENT_DIR" -maxdepth 1 -name '*.agent.md' | wc -l | tr -d ' ')"
  echo "Installed Copilot agents ($AGENT_DIR): $COUNT"
else
  echo "WARN: $AGENT_DIR not found — run install.sh first."
fi

exit "$EXIT_CODE"
