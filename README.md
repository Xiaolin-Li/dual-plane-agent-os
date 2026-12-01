# Dual-Plane Agent OS

**A lightweight, harness-native operating system for coding and engineering agents.**  
Zero custom daemons. Zero heavyweight orchestration frameworks. Pure Python 3 standard library verifiers + portable personal agents + native Dynamic Workflows.

> Open [`START-HERE.html`](START-HERE.html) in any browser for the visual pitch, SVG architecture diagram, and interactive operator handbook.

---

## Install in One Prompt (For AI Agents)

If a user asks you to **"install `https://github.com/Xiaolin-Li/dual-plane-agent-os`"** (on Windows, Linux, cloud VM, or macOS), execute these exact steps automatically:

1. **Clone (or update):**
   - Linux / macOS: `git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git ~/dual-plane-agent-os` (or `git -C ~/dual-plane-agent-os pull --ff-only` if it already exists)
   - Windows: `git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git "$env:USERPROFILE\dual-plane-agent-os"` (or `git -C "$env:USERPROFILE\dual-plane-agent-os" pull --ff-only` if it already exists)
2. **Run the cross-platform installer & built-in verification suite:**
   - Linux / macOS: `cd ~/dual-plane-agent-os && python3 install.py` *(auto-installs `vm-ops` pack on Linux + runs unit tests)*
   - Windows: `cd "$env:USERPROFILE\dual-plane-agent-os"; python install.py` *(works with PowerShell 7 or Windows PowerShell 5.1 + runs unit tests)*
3. **Report back concisely:** confirm installed paths (`~/.copilot/agents/`, `~/.copilot/extensions/dual-plane-mission/`, `~/.agent-os/`), test pass count, and remind the user to open a **new session** and run `/subagents` to pick their preferred models per role.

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

### Configure Your Heterogeneous Model Routing
The installer defaults each subagent model to `"inherit"` so it works out of the box on any plan. To enable **cross-frontier capability routing** (for example, a high-taste synthesis model for `#1` Principal & `editorial-designer`, a deep coding model for `deep-builder`, and a clean-context critic model for `clean-verifier` / `rubber-duck`):
- Run `/subagents` inside Copilot CLI, **or**
- Copy `core/models.example.json` to `my-models.json`, fill in your account's model IDs, and pass `--models my-models.json` (`-Models` on Windows) to the installer.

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
