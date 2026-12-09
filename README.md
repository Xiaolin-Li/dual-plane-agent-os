# Dual-Plane Agent OS · v2.5.2

A lightweight, harness-native operating system for coding and engineering agents. Its [core operating contract](core/AGENTS.md) enforces whole-system invariant checks over symptom patching, single-brain ownership without parallel tool-less reasoning clones, and an end-user rendered-state gate for human-facing artifacts. Open [START-HERE.html](START-HERE.html) in a browser for the architecture diagram and interactive operator handbook.

## Install or Update in One Prompt (For AI Agents)

When a user asks to **install or update `https://github.com/Xiaolin-Li/dual-plane-agent-os`**:

1. **Clone or fast-forward update.** `git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git`. If the checkout exists, check `git status --short` and stop on a dirty tree. Run `git pull --ff-only` from the clean checkout; stop if it fails.
2. **Install or upgrade safely.** From the updated checkout, run `python install.py --adopt-legacy` (use `python3` on POSIX if needed). This is atomic and safe: fresh installs receive `balanced`, untouched `legacy (...)` defaults upgrade to `balanced`, and any `custom` or `inherit` routing is preserved untouched. (For forced overwrite regardless of edits, use `--sync-models`; for fill-missing only, omit `--adopt-legacy`.)
3. **Verify and report.** The installer runs the unit tests automatically. Run `python core/bin/set_models.py status` for reporting only — if it reports `custom`, mention `agent-os-preset balanced` as optional.
4. **Report back:** confirm installed scope, unit test pass count and active preset. Open a **new terminal** and run `chief`, `eng`, or `agent-os-doctor`.

Both presets enable `toolSearch`, `contextManagementTools`, footer indicators (model effort, context window, permission mode and schedules), and `subagents.maxDepth: 1`. Even `--sync-models` preserves explicit harness choices. Tool search defers unused MCP tool schemas on responses-surface models (substantially lowering Turn-0 tool-definition tokens), while chat-surface models cleanly fall back without losing tools.

## Core vs Optional

**Cross-Harness Support:** Copilot CLI gets managed instructions, agents, skill, settings and session hooks.<br>
Claude Code gets agent files if `~/.claude` exists; Claude Code and Codex CLI can use the contracts and Plane-0 verifiers without Copilot settings or automatic hook registration.

| Scope | What it installs |
|---|---|
| Core | Four agents (`source-scout`, `deep-builder`, `clean-verifier`, `editorial-designer`), `human-grade-engineering`, Plane-0 verifiers and contracts, shell launchers, presets, and managed instructions. Agents and the skill go under `$COPILOT_HOME` (default `~/.copilot`); agents also go under `~/.claude` if it exists. Runtime tools live under `~/.agent-os/core/`. |
| `--with-optional` | `dual-plane-mission` (native `@github/copilot-sdk/extension` workflow), `cockpit.py`, `spawn_worker.py` and the continuation hook with its example configuration. |
| `--pack vm-ops` (Linux) | VM preflight and background runner, plus `spawn_worker.py` only. |
| `--prune-optional` | Remove the installed optional files. Pruning takes precedence; the VM background runner requires the spawner. |
| Core session hooks (`$COPILOT_HOME/hooks/agent-os.json`) | Guard A scans up to 4 MiB of journal for the last observed Main request: isolate I/O at 60%, prepare a handoff at 75%, or narrow the MCP/tool profile if tool definitions alone use at least 30% of the window. An applied trace completion or a summary-count increment confirms compaction; an attempted `preCompact` alone stays silent. The other guards ask before schedules of 15 minutes or less, flag every fourth Main edit to one file and nudge from the third verifier run. |
| `--no-hooks` / `--prune-hooks` | Skip registration (leave existing hooks alone) / remove only the unedited managed registration. PowerShell: `-NoHooks` / `-PruneHooks`. |

Use the switches with `python install.py` or `bash install.sh`. With `install.ps1`, use `-WithOptional` or `-PruneOptional`. Ordinary reinstalls fill missing model fields and preserve explicit routing (including `inherit`).

## Model Routing and Launchers

Both presets default to `long_context`. `eng` follows `deep-builder` in `settings.json`; `chief` reads top-level `effortLevel` and `contextTier`. `inherit` omits the corresponding launcher flag.

| Command / role | `balanced` (default) | `gemini-forward` |
|---|---|---|
| `chief` (`#1`) | `gemini-4-neon` xhigh | `gemini-4-neon` xhigh |
| `general-purpose`, `editorial-designer` | `gemini-4-neon` high | `gemini-4-neon` high |
| `eng` (`deep-builder`, `#2`) | `gpt-6.2-astra` xhigh | `gemini-4-neon` high |
| `task` | `gpt-6.2-astra` high | `gemini-4-neon` high |
| `source-scout` / `explore` | `gpt-6.2-sol` high / medium | `gemini-4-neon` high / medium |
| `clean-verifier`, `code-review`, `rubber-duck` | `gpt-6.2-astra` xhigh | `gpt-6.2-astra` xhigh |

`agent-os-preset list` shows the recipes; `agent-os-preset` shows active routing. Switch with `agent-os-preset balanced` or `agent-os-preset gemini-forward`. `wt-new <repo> <branch>` creates an isolated worktree. Installing the optional tools enables `cockpit`.

**5-second handoff.** At 75%, prefer native `session_artifacts` (`checkpoint.md`) then `new_context` when available for a same-environment reset. For a cross-terminal or track-change handoff, write a 1-page spine outside git repos (session `files/` or scratch): repo/worktree, expected commit SHA, verified state and next step. Give the user one short command, not the inline state:

```bash
chief -i 'Read <abs-path> and check HEAD before taking the next step.'
```

Escape an apostrophe in the path as `''` in PowerShell or `'\''` in Bash. After compaction, re-read the living spec. After `/clear`, ask the fresh session to read the handoff path.

`agent-os-doctor` checks settings, recent traces and instruction size. At a peak of 75% or higher it compares the first and peak observed Main requests, including the first tool-definition baseline and main-agent totals for tool starts and dispatch attempts. It flags tool definitions at 30% of capacity and single user-turn growth of 20 percentage points or more. Use `--days 7 --roots . --json` for a scoped report.

## Plane-0 Checks

```bash
python3 ~/.agent-os/core/verifiers/verify_html.py --require-render --strict-warnings --screenshot-dir .work/shots report.html
python3 ~/.agent-os/core/verifiers/verify_pr_scope.py --repo . --base origin/main --receipt .work/receipt.json
python3 ~/.agent-os/core/verifiers/check_artifact.py validate brief .work/brief.json
python3 ~/.agent-os/core/verifiers/watch_delta.py --cmd "git ls-remote origin main" --state ~/.agent-os/state/repo.json
```

Static HTML checks need only the Python standard library. Missing targets are hard errors; local raw `.md` links produce one warning per page. `--strict-warnings` fails on any warning.

`--render` reuses one Chromium browser across files and checks viewport paint on desktop and mobile, even without saved screenshots. `--require-render` implies `--render` and fails if rendering is unavailable. `--max-height` warns above 15000 desktop pixels by default; `0` disables the warning. With `--screenshot-dir`, viewport captures are required; a failed desktop full-page capture is a warning, not a cropped replacement.

## Run Tests

```bash
python3 -m unittest discover -s tests -v
```

[MIT license](LICENSE)
