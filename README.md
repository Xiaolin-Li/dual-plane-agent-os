# Dual-Plane Agent OS · v4.1.0

**Hand over a hard problem. Leave. Return to what changed, what is actually established, and what genuinely needs you.**

Two planes — built around [The Bitter Lesson](http://incompleteideas.net/IncIdeas/BitterLesson.html):

| Plane | Responsibility | Core Mechanism |
|---|---|---|
| **Judgment** | Frontier models choose the method, search freely, decompose work dynamically, and surface owner decisions. | Lean operating contract (`core/AGENTS.md`) + native host capabilities first (`chief`, `eng`, subagents, `/autopilot`, native workflows). |
| **Evidence** | Deterministic checks establish whether the intended outcome actually happened, whether evidence is still current, and whether optional scaffolds still earn their cost. | `agent-os witness`, `agent-os probe` / `ablate`, `agent-os dream`, `agent-os recall` / `promote`, plus Plane-0 verifiers (`verify_html`, `verify_pr_scope`, `check_artifact`, `watch_delta`). |

No vector database, background daemon, web dashboard, or fixed multi-agent choreography required. Pure Python 3.9+ stdlib.

## Install or Update

```bash
git clone https://github.com/Xiaolin-Li/dual-plane-agent-os.git
cd dual-plane-agent-os
python3 install.py --adopt-legacy
```

On Windows PowerShell use `python install.py --adopt-legacy` (or `pwsh -File .\install.ps1 -AdoptLegacy`). Fresh installs get `balanced`; upgrading from v3 automatically retires obsolete optional files (`cockpit.py`, `continuation_gate.py`, `dual-plane-mission`).

## Unified v4 Core CLI (`agent-os`)

| Command | What it does |
|---|---|
| `agent-os witness --case case.json --obs probe.json` | Computes outcome completion deterministically (`verified`, `open`, `failed`, `stale`, `unknown`, `conflict`, `needs_owner`, `paused`, `superseded`). Blocks self-declared completion and flags silent objective drift. |
| `agent-os probe run --manifest probes.json` | Executes repository-owned boundary probes with negative controls and capture-time timestamps. Never executes commands harvested from untrusted memory or model text. |
| `agent-os ablate --baseline a.json --candidate b.json` | Compares an optional prompt, hook, or role against the native host on matched unseen cases (`keep` / `prune`). |
| `agent-os dream packet\|validate\|inbox` | Portable, tool-free sandboxed consolidation of selected notes, git deltas, and witnesses into candidate-only cards (`What changed · Verified · Needs`). Silent when healthy and clean; surfaces coverage gaps explicitly. |
| `agent-os recall "query" --root ./docs` | Zero-vector-DB plain-text BM25 lexical recall across Markdown notes, `SPINE.md`, playbooks, and validated Dream runs. |
| `agent-os promote --target LEARNINGS.md ...` | Preview-first, pre-image-checked atomic knowledge write-back (`Claim · Evidence · Consequence · Refute if`) with optional validator rollback and exact recall round-trip proof. |
| `agent-os doctor --quick` | Fast situational reality check (git dirty state, host surface, active hooks, extension manifest schema, and byte-level core parity). |
| `agent-os preset status` / `agent-os preset apply balanced --fill-missing` | Inspect routing or fill missing specialist fields without overwriting explicit overrides (omit `--fill-missing` to sync all managed roles). |

## Core vs Optional & Cross-Harness Support

- **Core:** Lean v4 contract (`core/AGENTS.md` + resident snippet), unified `agent-os` CLI (`witness` with provenance/`admissible_modes`/`claim_scope`, `probe`, `dream`, `knowledge`, `decision_view`, `session_doctor`, `set_models`), Plane-0 verifiers, four optional specialist agent profiles (`source-scout`, `deep-builder`, `clean-verifier`, `editorial-designer`), `human-grade-engineering` skill, shell launchers (`chief`, `eng`, `agent-os`, `agent-os-preset`, `agent-os-doctor`; set `AGENT_OS_NO_YOLO=1` to opt out of full permissions), and quiet fail-open hooks (no default `agentStop`; `<30ms` read-only Return check on `.dualplane/outcome.json` when present, `0ms` idle otherwise).
- **Optional (`--pack vm-ops` on Linux / `--with-optional`):** `spawn_worker.py` + Linux VM background scripts only. Obsolete v3 `cockpit`, `continuation_gate`, and `dual-plane-mission` are retired.
- **Cross-Harness:** Copilot CLI receives instructions, agents, skill, settings, and hooks; Claude Code receives agent profiles when `~/.claude` exists; Claude Code and Codex CLI can invoke the contract and Python CLI directly.

## 5-Second Handoff & Context Lifecycle

At 75% context usage, prefer native `session_artifacts` (`checkpoint.md`) + `new_context` for a same-environment reset. Across terminals or after `/clear`, write a 1-page spine outside git repos and ask the fresh session to read the handoff path:

```bash
chief -i 'Read <abs-path> and check HEAD before taking the next step.'
```

## Decisions, Field Trials & Plane-0 Checks

```bash
python3 core/bin/decision_view.py --example > ../decision.json
python3 core/bin/decision_view.py ../decision.json --html ../decision.html
python3 scripts/field_trial.py prepare draft ../first
python3 core/verifiers/verify_html.py --require-render --strict-warnings START-HERE.html
python3 core/verifiers/check_artifact.py status .work --json
```

## Run Tests

```bash
python3 -m unittest discover -s tests -v
```

See the [offline operator handbook](START-HERE.html) and [operating contract](core/AGENTS.md). [MIT license](LICENSE)
