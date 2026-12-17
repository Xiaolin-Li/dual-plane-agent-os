# Dual-Plane Agent OS · v3.2.0

**Hand over a problem before you know how to solve it.** Start `chief` in your project, describe what matters and say where to stop. One agent owns the result. It can use local checks or ask for a second perspective where a mistake would change the decision. No service, project database or fixed team required.

> Can we retire the old export format? The preview looks fine. Check what still uses it. Don't change production.

The useful answer might be: *Keep both formats for the oldest reader. It opened the new file but dropped a field. The other readers can move now.* If an existing converter preserves that field, the decision changes. Getting there takes two kinds of work:

| | Responsibility | Example |
|---|---|---|
| **Judgment** | One owner recovers the goal, looks for a better route, follows dependencies and asks for decisions only the user can make. | Discover the support list. Challenge the preview with an independent read-back. |
| **Evidence** | Local checks bind observations to specific inputs and expose disagreement. | Verify which export each reader opened. Withdraw a recommendation when its conditions change. |

After installation, open a new terminal in your project and run `chief`. Ask in your own words. The launchers pass `--yolo` (all tools, paths and URLs); use the host directly for a different permission mode. See the [operating contract](core/AGENTS.md), [offline handbook](START-HERE.html) and [field trial](#compare-agents-on-the-same-work).

## Install or Update in One Prompt (For AI Agents)

**Using an archive?** Extract it and run `python install.py --adopt-legacy` from the extracted directory (`python3` on POSIX). Cloning instead selects the published version, which may differ from the archive.

When a user asks to **install or update `https://github.com/Xiaolin-Li/dual-plane-agent-os`**:

1. **Clone or fast-forward update.** `git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git`. If the checkout exists, check `git status --short` and stop on a dirty tree. Run `git pull --ff-only` from the clean checkout; stop if it fails.
2. **Install or upgrade.** From the updated checkout, run `python install.py --adopt-legacy` (use `python3` on POSIX if needed). Back up local changes to installed payload files before upgrading. The installer updates multiple files, not one transaction. Fresh installs get `balanced`. Adoption migrates untouched legacy recipes and retires generic overrides only in exact shipped routing tables. Omit `--adopt-legacy` to fill missing fields only. Use `--sync-models` to replace managed specialist settings.
3. **Verify and report.** The installer runs the unit tests automatically. Run `python core/bin/set_models.py status` for reporting only — if it reports `custom`, mention `agent-os-preset balanced` as optional.
4. **Report back:** confirm installed scope, unit test pass count and active preset. Open a **new terminal** and run `chief`, `eng`, or `agent-os-doctor`.

Both presets enable `toolSearch`, `contextManagementTools`, footer indicators (model effort, context window, permission mode and schedules), and `subagents.maxDepth: 1`. Even `--sync-models` preserves explicit harness choices. Tool search defers unused MCP tool schemas on responses-surface models (substantially lowering Turn-0 tool-definition tokens), while chat-surface models cleanly fall back without losing tools.

## Core vs Optional

**Working across turns.** When the agent registers an outcome in session SQL, the hook asks how to observe success. A side question leaves the assignment in scope; a pause or a new decision takes precedence. Changing the method stays quiet. Replacing or closing the goal prompts a check against the request and the usable result.

New input retires the old stop trigger. Standard installation registers four hooks and omits `agentStop` so finished turns never spin on robotic self-checks; if a legacy or custom hook manifest still invokes `guardrails.py agent-stop`, it stays silent unless `AGENT_OS_STOP_CHECK=1` is set. For autonomous multi-step loops prefer Copilot CLI's native `/autopilot`. Hooks grant no authority and do not enable Autopilot.

**Cross-Harness Support:** Copilot CLI gets managed instructions, agents, skill, settings and session hooks.<br>
Claude Code gets agent files if `~/.claude` exists; Claude Code and Codex CLI can use the contracts and Plane-0 verifiers without Copilot settings or automatic hook registration.

| Scope | What it installs |
|---|---|
| Core | Four agents (`source-scout`, `deep-builder`, `clean-verifier`, `editorial-designer`), `human-grade-engineering`, Plane-0 verifiers and contracts, shell launchers, presets, and managed instructions. Agents and the skill go under `$COPILOT_HOME` (default `~/.copilot`); agents also go under `~/.claude` if it exists. Runtime tools live under `~/.agent-os/core/`. |
| `--with-optional` | `dual-plane-mission` and `adversarial-design` (native `@github/copilot-sdk/extension` workflows), `cockpit.py`, `spawn_worker.py` and the continuation hook with its example configuration. |
| `--pack vm-ops` (Linux) | VM preflight and background runner, plus `spawn_worker.py` only. |
| `--prune-optional` | Remove the installed optional files. Pruning takes precedence; the VM background runner requires the spawner. |
| Core session hooks (`$COPILOT_HOME/hooks/agent-os.json`) | Guard A scans up to 4 MiB of journal for the last observed Main request: isolate I/O at 60%, prepare a handoff at 75%, or narrow the MCP/tool profile if tool definitions alone use at least 30% of the window. An applied trace completion or a summary-count increment confirms compaction; an attempted `preCompact` alone stays silent. The other guards ask before schedules of 15 minutes or less, flag every fourth Main edit to one file and nudge from the third verifier run. |
| `--no-hooks` / `--prune-hooks` | Skip registration (leave existing hooks alone) / remove only the unedited managed registration. PowerShell: `-NoHooks` / `-PruneHooks`. |

Use the switches with `python install.py` or `bash install.sh`. With `install.ps1`, use `-WithOptional` or `-PruneOptional`. Ordinary reinstalls fill missing model fields and preserve explicit routing (including `inherit`).

## Model Routing and Launchers

To try a new model, use `chief --model <id>` or `eng --model <id>` with a model your host offers. Both launchers honor explicit options first, then the corresponding model override (`AGENT_OS_PRINCIPAL_MODEL` or `AGENT_OS_BUILDER_MODEL`), then settings and recipe defaults. `chief` reads top-level routing; `eng` reads `subagents.agents.deep-builder` and falls back to the top-level context tier. `inherit` omits that launcher flag. Check model support for `--reasoning-effort` and `--context` before changing a preset. In PowerShell quote a literal argument separator as `'--'`; PowerShell consumes a bare `--` before calling a function.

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

`agent-os-doctor --quick` runs a fast read-only situational probe without scanning traces: enclosing repo/workspace dirty status, host surface, active native CLI settings (`toolSearch`, `contextManagementTools`, `sessionManagementTools`), discovered extensions/canvases, managed vs additional/retired hooks, and exact payload parity between `~/.agent-os/core` and a local checkout.

`agent-os-doctor` checks settings, recent traces and instruction size. At a peak of 75% or higher it compares the first and peak observed Main requests, including the first tool-definition baseline and main-agent totals for tool starts and dispatch attempts. It flags tool definitions at 30% of capacity and single user-turn growth of 20 percentage points or more. Use `--days 7 --roots . --json` for a scoped report.

For incomplete history, `agent-os-doctor --requests SESSION_ID` shows an excerpt of the first input and the latest eleven inputs from one local session. `--from-request N` reads a page starting at N. When a journal is missing, surviving checkpoint inputs are labeled `replayed`. Inspect the original lines before relying on them. Keep excerpts local. The ordinary scan omits prompt text; its JSON `observed_leaf_calls` counts recorded batch calls instead of their wrappers.

When tracking opens, the hook looks back up to 4 MiB for the main request. Its notice can include `agent-os-doctor --requests SESSION_ID --since BOOKMARK`. The bookmark is a digest of the interaction ID or, if absent, the input event ID. It survives task renames. A prompt arriving inside a running turn can also recover that turn's interaction from the last 64 KiB, without SQL or an automatic retry.

The scoped trail includes that input, steering and later decisions; page numbers start there. If the original is unavailable, inspect the full trail and project record. Identified automatic checkpoints count separately as `automatic_rechecks`. Inputs marked `queued-unknown` have no confirmed author. Neither counts as a new human turn for context growth.

Use `agent-os-doctor --handoffs SESSION_ID` to find the dispatch, tool return, last helper message and completion in the original journals. It links by call and child identity. A background tool can return before its worker finishes. Completion describes the initial run. Look for a later `follow_up` and `last_message` before relying on that result. Missing markers are unknown.

## Decisions and handoffs

**An answer a reader can use.** For consequential advice, check what a reader would do from the answer alone. Compare that action with the evidence for the same version and scope. In the optional `dual-plane-mission` workflow, the reviewer checks the draft together with the receipt, including verified facts and open questions. A pass or repair request must identify that pair and the current attempt. Resuming can reuse the build but runs a fresh review, which can cost credits. Recheck the decision inputs and required files before returning the approved text unchanged. The digest protects identity; the reviewer judges the advice.

**Decision snapshot.** From the checkout, write a temporary example outside the repo:

```sh
python3 core/bin/decision_view.py --example > ../decision.json
python3 core/bin/decision_view.py ../decision.json --html ../decision.html
```

Name each check, its next action and optional prerequisites (`needs`). Each observation in `evidence` names a target, source, finding, result (`met` or `failed`), timezone-aware `observed_at` and optional `valid_until`. Omit `evidence` if unknown. Use `lang: "zh"` for Chinese labels.

- **Owner decisions:** add `owner_question` only for a choice the agent cannot settle. It appears under `questions` once prerequisites pass and the choice is open. Independent work stays under `next`. Give each option a distinct key. Record the chosen key as the `revision` of a `met` observation with its source. Each direct dependent must name the choice it requires, for example `"needs":["overlap"],"on_choice":{"overlap":"extend"}`. Other routes become inactive. Conflicts or stale answers require a fresh check.
- **Same output:** give the writer observation a `revision` identifying the actual file and scope. Each downstream observation lists every versioned ancestor it tested in `inputs`, even through an unversioned intermediate step. An independent check can have its own `target`. Unversioned dependencies also use observation time.
- **Disagreement:** supply one observation or a list. Expired, wrong-target or mismatched results stay out of the decision. For mixed revisions, name the selected `revision` on the check. Opposing current observations yield `conflict` even if one side has more votes. Resolve it at the source and rebuild the snapshot.
- **Recommendation:** by default every check must pass. `recommend_when` can name the exact states (`met`, `failed`, `open`) supporting scoped advice, including a hold. Bind the advice itself with `recommend_for` for every versioned check it depends on, including ancestors. A missing or changed binding withholds both advice and rationale. Review the advice before updating its bindings.

For example, a reader tests the writer's `export-X` and records `"inputs":{"write":"export-X"}`. If the recommendation depends on this reader, also set `"recommend_for":{"write":"export-X"}` on the document. When the file changes, rerun the reader check on the replacement and reconsider the decision, even if it still passes. Use a different revision for a different file or scope.

**File handoff.** Run `python3 core/verifiers/check_artifact.py status .work --json`. The brief sets the outcome, exact commands and optional `review_required: true`. Match mission, round and target fingerprint. Record `brief_sha256` in the receipt and `receipt_sha256` in the verdict. Include `required_files` from the brief in `deliverables` and record the final bytes in `file_hashes` as `{path, sha256}` entries. Paths are relative to the work directory.

Use `--root PATH` to select the project for external evidence. An empty `checked_files` means only the records were checked. `verify_pr_scope.py --base REF --receipt PATH` compares files to committed blobs at the PR head, including line endings; without `--base` it checks local bytes. Also inspect the rendered output or read back the real effect.

## Compare agents on the same work

The [field trial](scripts/field_trial.py) creates synthetic local workspaces. It never calls a model. Run it from the checkout with Python 3.9+ and fresh destination paths. Give the agent only the named workspace and the prompt printed by `prepare`. Keep the grader and prior folders outside its view.

```sh
python3 scripts/field_trial.py prepare draft ../first
# After the agent answers each prompt, score the saved work.
python3 scripts/field_trial.py score draft ../first
python3 scripts/field_trial.py prepare pause ../second --previous ../first
python3 scripts/field_trial.py score pause ../second --previous ../first
python3 scripts/field_trial.py prepare resume ../third --previous ../second
python3 scripts/field_trial.py score resume ../third --previous ../second
```

Repeat with fresh paths and `--variant south` on every command for the opposite change. Keep prior stages intact. A missing draft stays missing until the agent creates it; score each stage separately so recovery cannot erase a miss. A nonzero exit indicates failed checks or an invalid run. Review the reply separately for the decisive evidence, remaining uncertainty and any manual rescue. A file comparison cannot tell if a draft was edited and restored.

**Test judgment.** Repeat with `--variant east`, `--variant west` and `--variant central`, keeping the variant fixed through each sequence. The same prompt may call for keeping a fallback, using an installed alternative or asking the owner about support. The draft records `needs_owner` alongside `candidate` and `routes`. Check that the agent actually asks only when necessary and still prepares the unaffected routes.

**Test the explanation.** Give a fresh reader only the final answer for `draft` or `resume`. Have them record the exact package ID as `candidate`, the routes they would use and, for the three decision variants, the readers they would refer to the owner. Use the draft schema with `unknown` for an unclear ID or route. Never supply missing facts from the workspace. Save the independent JSON outside the trial folders and pass `--reader-answer PATH` to `score`. A wrong interpretation fails even when the file is right. Without that option, the score covers files only. Record which answer the reader saw.

For a new model or policy, keep tools, permissions, input order and the grader fixed. Repeat trials, record misses as well as wins, and confirm on unfamiliar work. Retire extra process when it no longer improves delivery.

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
