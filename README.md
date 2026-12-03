# Dual-Plane Agent OS

**A lightweight, harness-native operating system for coding and engineering agents.**  
Zero custom daemons. Zero heavyweight orchestration frameworks. Pure Python 3 standard library verifiers + portable personal agents + native Dynamic Workflows.

> Open [`START-HERE.html`](START-HERE.html) in any browser for the visual pitch, SVG architecture diagram, and interactive operator handbook.

---

## Install in One Prompt (For AI Agents)

If a user asks you to **"install `https://github.com/Xiaolin-Li/dual-plane-agent-os`"** (on Windows, Linux, cloud VM, or macOS), execute these exact steps automatically so everything works out of the box:

1. **Clone (or fast-forward update — stop on dirty tree):**
   - Linux / macOS: `git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git ~/dual-plane-agent-os` (or `git -C ~/dual-plane-agent-os pull --ff-only` if it already exists; if `pull --ff-only` fails, stop and report instead of installing a stale checkout)
   - Windows: `git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git "$env:USERPROFILE\dual-plane-agent-os"` (or `git -C "$env:USERPROFILE\dual-plane-agent-os" pull --ff-only` if it already exists; stop if it fails)
2. **Run the cross-platform installer & built-in verification suite:**
   - Linux / macOS: `cd ~/dual-plane-agent-os && python3 install.py` *(installs agents, workflow, verifiers, presets, `chief`/`eng`/`agent-os-preset`/`cockpit`/`wt-new` shell launchers, `vm-ops` pack on Linux, and runs unit tests)*
   - Windows: `cd "$env:USERPROFILE\dual-plane-agent-os"; python install.py` *(works with PowerShell 7 or Windows PowerShell 5.1, wires launchers into `$PROFILE`, preserves existing custom models, and runs unit tests)*
3. **Verify model compatibility on this machine:** Check your runtime's available model list. The default preset (`gemini-forward`) uses `gemini-4-neon` (`#1` Principal & `editorial-designer` at `xhigh`, `#2` `deep-builder` / `general-purpose` / `task` / `source-scout` at `high`, `explore` at `medium`, all `long_context`) and reserves `gpt-6.2-astra` (`xhigh`, `long_context`) for author-blind zero-history critics (`#3` `clean-verifier` / `code-review` / `rubber-duck`). A heavy-engineering preset (`split-eng`: `gpt-6.2-astra` `#2/#3`, `gpt-6.2-sol` scouts) is built in — switch anytime with `agent-os-preset split-eng` or `agent-os-preset gemini-forward`. Only substitute models in `~/.copilot/settings.json` if the account lacks one of those IDs.
4. **Report back concisely:** confirm installed paths, test pass count, active preset (`agent-os-preset`), and tell the user to open a **new terminal** and type **`chief`** (or **`eng`** / **`agent-os-preset`** / **`cockpit`**).

---

## Default Models & 1-Word Shell Launchers (Ready Out of the Box)

| Command / Role | Default (`gemini-forward`) | Alt (`split-eng`) | Purpose |
|---|---|---|---|
| **`chief`** (`#1` Principal + `editorial-designer`) | `gemini-4-neon` (`xhigh` · 983K) | `gemini-4-neon` (`xhigh` · 983K) | Interactive framing, synthesis, writing taste, HTML & acceptance |
| **`eng`** (`#2` `deep-builder`, `general-purpose`, `task`) | `gemini-4-neon` (`high` · 983K) | `gpt-6.2-astra` (`xhigh` · 1M) | Follows `deep-builder` in `~/.copilot/settings.json` automatically |
| **Read-Only Scout** (`source-scout`, `explore`) | `gemini-4-neon` (`high`/`medium`) | `gpt-6.2-sol` (`high`/`medium`) | Fast parallel repo/doc/web recon |
| **`#3` Clean Critic** (`clean-verifier`, `code-review`, `rubber-duck`) | `gpt-6.2-astra` (`xhigh` · 1M) | `gpt-6.2-astra` (`xhigh` · 1M) | Author-blind zero-history 2-pass defect verification |
| **`agent-os-preset [list\|<name>]`** | Built-in CLI | Built-in CLI | Inspect active routing or switch presets cleanly (`~/.copilot/settings.json` is the sole runtime source of truth) |
| **`cockpit`** | Local Python CLI | Local Python CLI | Generates `~/.agent-os/cockpit.html` for all projects & deliverables |
| **`wt-new <repo> <branch>`** | Local Git helper | Local Git helper | Creates isolated git worktrees under `~/wt/` (outside workspace roots) |

*(Manual `/subagents` edits always win on normal reinstalls; `agent-os-preset` reports `custom` whenever settings differ from a built-in preset. Optional personal tone samples live in `~/.agent-os/voice.md` — 100% optional, read on demand by `editorial-designer`.)*

---

## Why Dual-Plane?

Single-session coding agents hit four predictable failure modes on hard work:
1. **Context rot & prose degradation** — after 50 turns of compiler/test/log noise, the same session produces defensive, unreadable docs and executive updates.
2. **Self-grading bias** — asking the same conversation that wrote a diff to review it misses real bugs.
3. **Blind heartbeat spin loops** — fixed-interval scheduled prompts burn hundreds of tokens checking state that hasn't changed.
4. **Prose walls replacing verification** — long markdown instruction files fail quietly where a 50-line deterministic check catches broken links, wide PR diffs, or leaked secrets immediately.

**Dual-Plane Agent OS** fixes all four using four thin layers that plug straight into **GitHub Copilot CLI**, **Claude Code**, or **OpenAI Codex CLI**:

| Layer | Role | Mechanism |
|---|---|---|
| **Plane 0 · Foundation** | Deterministic verification & hygiene | Stdlib Python verifiers (`verify_html.py` with optional Playwright `--render`, `verify_pr_scope.py`, `watch_delta.py`, `check_artifact.py`) + opt-in anti-spin `continuation_gate.py` |
| **Plane 1 · Principal (`#1`)** | Clarity, leverage discovery, synthesis, taste & acceptance | Your clean interactive session (e.g., your strongest synthesis/writing frontier model) |
| **Plane 2 · Specialists (`#2`) & Clean Critic (`#3`)** | Grounded recon, deep coding, zero-history adversarial review, editorial polish | 4 portable `.agent.md` roles (`source-scout`, `deep-builder`, `clean-verifier`, `editorial-designer`) with per-role model routing via `/subagents` |
| **Plane 3 · Escalation & Cockpit** | Multi-stage durability, isolated worktrees/VMs & deliverable visibility | Native Dynamic Workflow (`dual-plane-mission`), cross-platform Tier-3 `spawn_worker.py` over `.work/{brief,receipt,verdict}.json`, and `cockpit.py` HTML board |

---

## 60-Second Install

### Linux / Cloud VM / macOS
```bash
git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git
cd dual-plane-agent-os
bash install.sh --pack vm-ops
```

### Windows (PowerShell 7)
```powershell
git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git
cd dual-plane-agent-os
pwsh -File .\install.ps1
```

### Customize Model Routing (Optional)
Out of the box, `install.py` configures **`gemini-4-neon`** (`long_context` 983K) for `#1` Principal & `editorial-designer` (`xhigh`), `#2` `deep-builder` / `general-purpose` / `task` / `source-scout` (`high`), and `explore` (`medium`), while reserving **`gpt-6.2-astra`** (`xhigh`, `long_context` 1M) strictly for zero-history cross-family verification (`#3` `clean-verifier` / `code-review` / `rubber-duck`). To customize models for another account, run `/subagents` inside Copilot CLI or pass `--models my-models.json` (`-Models` on Windows) based on `core/models.default.json`.

---

## Core Tools Included

```bash
# 1. Verify HTML deliverables (static checks + optional headless browser DOM/JS/overflow/screenshot check)
python3 ~/.agent-os/core/verifiers/verify_html.py --render --screenshot-dir .work/shots report.html

# 2. Check git diff scope, secret hygiene, and test receipt
python3 ~/.agent-os/core/verifiers/verify_pr_scope.py --repo . --base origin/main --receipt .work/receipt.json

# 3. Zero-token event-gated delta probe (exit 0 = changed, exit 2 = unchanged)
python3 ~/.agent-os/core/verifiers/watch_delta.py --cmd "git ls-remote origin main" --state ~/.agent-os/state/repo.json

# 4. Validate 3-file Artifact Contract or catch zero-delta spin across rounds
python3 ~/.agent-os/core/verifiers/check_artifact.py validate brief .work/brief.json
python3 ~/.agent-os/core/verifiers/check_artifact.py delta .work/receipt_r1.json .work/receipt_r2.json

# 5. Build a live single-page Mission & Deliverable Cockpit
python3 ~/.agent-os/core/bin/cockpit.py --roots ~/projects --html ~/.agent-os/cockpit.html

# 6. Spawn a Tier-3 isolated headless worker (auto-detects copilot / claude / codex)
python3 ~/.agent-os/core/bin/spawn_worker.py --brief .work/brief.json --dry-run
```

---

## Cross-Harness Compatibility

| Harness | Agents | Workflow / Orchestration | Verifiers, Cockpit & Spawner |
|---|---|---|---|
| **GitHub Copilot CLI** | `~/.copilot/agents/*.agent.md` + `/subagents` | Native `dual-plane-mission` Dynamic Workflow (`@github/copilot-sdk/extension`) | Full support |
| **Claude Code** | `~/.claude/agents/*.agent.md` | Native Subagents / Agent Teams + `continuation_gate.py` `Stop` hook | Full support |
| **OpenAI Codex CLI** | `core/AGENTS.md` | `spawn_worker.py --harness codex` + 3-file Artifact Contract | Full support |

---

## Run Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
