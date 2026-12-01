# Linux / Azure VM Pack (`vm-ops`)

Optional portable pack for Linux and Azure VM hosts (no enterprise wrappers or corporate MCPs required).

## Included

- `vm_preflight.sh`: Checks root disk usage (warns >=80%, fails >=92% to prevent full-disk outages), available memory, CLI binaries (`python3`, `git`, `copilot`, `claude`, `tmux`), and installed `~/.copilot/agents/`.
- `run_background.sh`: Zero-spin event-gated worker runner combining `vm_preflight.sh` + `watch_delta.py` + `spawn_worker.py` (with optional `--tmux` detachment).

## Example Cron / Watchdog Entry (Zero Idle Tokens)

```bash
*/15 * * * * bash "$HOME/.agent-os/packs/vm-ops/run_background.sh" \
  --probe "git -C $HOME/my-project ls-remote origin main" \
  --state "$HOME/.agent-os/state/my-project.json" \
  --brief "$HOME/my-project/.work/brief.json" \
  --tmux >> "$HOME/.agent-os/logs/watch.log" 2>&1
```
