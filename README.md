# Dual-Plane Agent OS · v3 preview

One agent owns the outcome. The **judgment plane** decides what to investigate, what can run independently and what the reader needs to decide. The **evidence plane** checks whether the declared conditions hold for this target. Start with `chief` in the working directory. A direct question needs no project files, specialist queue or external service. See the [operating contract](core/AGENTS.md) and [operator handbook](START-HERE.html).

**Working across turns.** State the result and boundaries in your own words: "Can we retire the old export format? Check what still uses it. Don't change production." The agent should discover the supported readers, test the riskiest one and explain what would change its advice. You need not assign roles.

On Copilot CLI the agent can track the result and current step in session SQL. Core hooks prompt it to reconcile a replacement or closure with the request. A new message retires the old trigger; if activity is still recorded the agent gets a reminder to distinguish steering from a change of scope. A newly active or changed step left open at normal exit can request one additional model turn. That may cost credits. Unrecorded work, mistaken completion and a closed terminal can still require intervention. Hooks do not grant authority or enable Autopilot.

For a branching decision, explain the recommendation and its turning point first. Project the existing record into a temporary decision map, without creating another tracker. For example, to plan a format migration:

```sh
python3 core/bin/decision_view.py --example > decision.json
python3 core/bin/decision_view.py decision.json --html decision.html
```

Keep your snapshot outside the checkout. Use `lang: "zh"` for Chinese labels. Each check has an ID, label, next action and optional `needs` IDs (all required). An independent check can specify its own `target`. Omit unknown evidence. Observations name the target, source, finding, result (`met` or `failed`), timezone-aware `observed_at` and optional `valid_until`.

For reusable results give a prerequisite's evidence a `revision` identifying its exact inputs and scope. The dependent observation records what it tested in `inputs`, e.g. `{"write":"candidate-7:build-4"}`. Reobserving the same revision preserves dependents; a missing or differing revision requires rechecking. Unversioned evidence uses observation order. Rebuild when inputs change. `recommend_when` maps check IDs to expected `met`, `failed` or `open` states. A hold can depend on a failure. Without this map all checks must be met. The view withholds advice and rationale if the stated conditions no longer hold. The author owns their meaning.

**Executable handoffs.** Run `python3 core/verifiers/check_artifact.py status .work --json`. The brief sets the outcome, required commands and, when needed, `review_required: true`. Match mission, round and target fingerprint. Link the exact brief bytes via `brief_sha256` on the receipt and the receipt via `receipt_sha256` on the verdict. Commands must match exactly and record successful exits.

For file delivery add `required_files` to the brief, e.g. `["report.html"]`. Include those exact work-directory-relative paths in `deliverables` and record `file_hashes` as a list of `{"path":"report.html","sha256":"<64 hex digits>"}` from the tested outputs. The verifier reopens them on each check. Use `--root PATH` to select the project for external evidence. `checked_files` lists the files matched. Empty means records only, including older handoffs. Inspect the rendered result or read back any external effect separately.

`verify_pr_scope.py --base REF --receipt PATH` compares declared files with the exact committed blobs at the reported PR head, including line endings. Without `--base` it checks local bytes. File checks require the files to be present in the selected target.

## Install or Update in One Prompt (For AI Agents)

**Using an archive?** Extract it and run `python install.py --adopt-legacy` from the extracted directory (`python3` on POSIX). Cloning instead selects the published version, which may differ from the archive.

When a user asks to **install or update `https://github.com/Xiaolin-Li/dual-plane-agent-os`**:

1. **Clone or fast-forward update.** `git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git`. If the checkout exists, check `git status --short` and stop on a dirty tree. Run `git pull --ff-only` from the clean checkout; stop if it fails.
2. **Install or upgrade.** From the updated checkout, run `python install.py --adopt-legacy` (use `python3` on POSIX if needed). Back up local changes to installed payload files before upgrading. The installer updates multiple files, not one transaction. Fresh installs get `balanced`. Adoption migrates untouched legacy recipes and retires generic overrides only in exact shipped routing tables. Omit `--adopt-legacy` to fill missing fields only. Use `--sync-models` to replace managed specialist settings.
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

Both presets default to `long_context`. `eng` follows `deep-builder`. `chief` resolves explicit flags first, then `AGENT_OS_PRINCIPAL_MODEL` for the model, top-level `model`/`effortLevel`/`contextTier` in `settings.json`, then `core/models.default.json`. Specialist presets do not change the primary model. `inherit` omits the corresponding launcher flag. `chief --reasoning-effort max` changes just this launch. The wrappers pass `--yolo` (all tools, paths and URLs); use the host directly to choose another permission mode.

| Command / role | `balanced` (default) | `gemini-forward` |
|---|---|---|
| `chief` (fallback) | `gpt-6.3-astra` xhigh | `gpt-6.3-astra` xhigh |
| `editorial-designer` | `gemini-4-neon` high | `gemini-4-neon` high |
| `eng` (`deep-builder`, `#2`) | `gpt-6.2-astra` xhigh | `gemini-4-neon` high |
| `explore`, `task`, `general-purpose` | host choice | host choice |
| `source-scout` | `gpt-6.2-sol` high | `gemini-4-neon` high |
| `clean-verifier`, `code-review`, `rubber-duck` | `gpt-6.2-astra` xhigh | `gpt-6.2-astra` xhigh |

`agent-os-preset list` shows the recipes; `agent-os-preset` shows settings for new launches, not a running session. Switch specialists with `agent-os-preset balanced` or `agent-os-preset gemini-forward`. `wt-new <repo> <branch>` creates an isolated worktree. Installing the optional tools enables `cockpit`.

**5-second handoff.** At 75%, prefer native `session_artifacts` (`checkpoint.md`) then `new_context` when available for a same-environment reset. For a cross-terminal or track-change handoff, write a 1-page spine outside git repos (session `files/` or scratch): repo/worktree, expected commit SHA, verified state and next step. Give the user one short command, not the inline state:

```bash
chief -i 'Read <abs-path> and check HEAD before taking the next step.'
```

Escape an apostrophe in the path as `''` in PowerShell or `'\''` in Bash. After compaction, re-read the living spec. After `/clear`, ask the fresh session to read the handoff path.

`agent-os-doctor` checks settings, recent traces and instruction size. At a peak of 75% or higher it compares the first and peak observed Main requests, including the first tool-definition baseline and main-agent totals for tool starts and dispatch attempts. It flags tool definitions at 30% of capacity and single user-turn growth of 20 percentage points or more. Use `--days 7 --roots . --json` for a scoped report.

For incomplete history, `agent-os-doctor --requests SESSION_ID` shows an excerpt of the first input and the latest eleven inputs from one local session. `--from-request N` reads a page starting at N. When a journal is missing, surviving checkpoint inputs are labeled `replayed`. Inspect the original lines before relying on them. Keep excerpts local. The ordinary scan omits prompt text; its JSON `observed_leaf_calls` counts recorded batch calls instead of their wrappers.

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
