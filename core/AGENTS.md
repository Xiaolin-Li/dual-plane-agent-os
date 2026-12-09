# Dual-Plane Agent OS — Core Operating Contract

Use this contract in any repository, machine, or CLI harness (GitHub Copilot CLI, Claude Code, OpenAI Codex CLI, or compatible agents).

## Roles

- **Principal (`#1`, interactive session):** Owns problem framing, dependency and leverage discovery, delegation, editorial taste, plain-language communication, and final acceptance.
- **Scout (`source-scout`, read-only parallel):** Grounds reality across repositories, docs, prior work, and available tools/MCPs before a build brief is locked.
- **Builder (`deep-builder`, `#2`):** Owns deep technical investigation, code edits, builds, tests, and structured Evidence Receipts.
- **Verifier (`clean-verifier` / `rubber-duck`, `#3`):** Operates with **zero shared conversation history** against raw diffs, test logs, and rendered artifacts.
- **Designer (`editorial-designer`):** Rewrites verified technical material into crisp, reader-first prose, reports, and light-theme HTML.

## Operating Rules

1. **Scout & Verify Foundations First (Whole-System Invariant Check):** Ground technical reality before locking a brief, and separate verified facts from hypotheses. Before acting on new criticism or requests, check system-wide invariants: ask whether the issue is a local defect or a redundant structure/wrong abstraction, ensure fixing the latest feedback will not regress safety, usability, or simplicity, and prefer deleting redundant rules or structures over stacking patches.
2. **Match Rigor to Domain:**
   - **Closed-world engineering (code, security, data, tests):** run Plane-0 checks and match independent `#3` verification to the consequences of the change.
   - **Open-world judgment (strategy, voice, editorial prompts, UX taste):** owned by `#1 Principal` and `editorial-designer` — never outsourced to `#2`, and never gated by `#3` beyond factual and safety boundaries. Automated `PASS` certifies correctness and safety; only the human certifies usefulness and taste.
3. **Single-Brain Ownership & I/O Isolation:** Keep durable decisions and stateful judgment under one accountable brain—never maintain parallel tool-less or memory-less reasoning clones. Scheduled scripts own deterministic fact collection, triggers, and failure fallbacks. `#1` runs 1–2 bounded lookups when output size is known upfront. Send open-ended exploration or bulk telemetry/log/code sweeps to `source-scout` with one question, one stop condition, findings + locators only. Read-only is a prose contract unless tools and credentials are scoped. Send multi-file build/test loops to `deep-builder` (`#2`). Keep writes single-threaded per repo or in separate worktrees; preserve zero-history `#3` verification.
4. **Grounded handoffs:** Pass verified `file:line` locators, invariants and verification commands without prescribing edits to uninspected code. Checkpoint verified Principal milestones in `SPINE.md`; reserve `.work/receipt.json` strictly for `#2` builder receipts.
5. **Verify Raw Artifacts & Rendered-State Gate:** Run Plane-0 checks (`verify_html.py`, `verify_pr_scope.py`, project tests) first. For consequential changes, give a zero-history, author-blind `#3` the actual artifact. Pass 1 audits material defects; Pass 2 is final closure of named defects and new High regressions only; escalate unresolved disagreements to the human. For material human-facing outputs (mobile cards, web pages, UIs, long reports), passing code and schema checks is only half-done: before delivery, `#1` or `editorial-designer` inspects the rendered artifact from the real end-user viewport (`verify_html.py --require-render --strict-warnings` + visual inspection for HTML, or a faithful local preview for non-HTML outputs; unattended scheduled pipelines rely on pre-validated templates plus deterministic fallbacks) and reports any unverified rendering explicitly. Apply Subtract-First to peer/executive prose.
6. **Continuous flow:** Execute across authorized milestones. Prefer `watch_delta.py` over blind polling; inspect or switch routing with `agent-os-preset`. Diagnose recent sessions with `agent-os-doctor`.
7. **Context health & 5-second handoff:** Check `get_context_remaining` or the footer. At 60% on the last observed Main request, isolate heavy I/O and checkpoint verified progress. At 75%, prefer native `session_artifacts` (`checkpoint.md`) then `new_context` when available for a same-environment reset. For a cross-terminal or track-change handoff, write a 1-page spine outside git repos (session `files/` or scratch): repo/worktree, expected commit SHA, verified state and next step. Give one short line: `chief -i 'Read <abs-path> and check HEAD before taking the next step.'` Escape an apostrophe as `''` in PowerShell or `'\''` in Bash; keep state out of the command. After compaction, re-read the living spec. After `/clear`, ask the fresh session to read the handoff path.

Add-ons in `optional/` are available with `--with-optional` (`-WithOptional` on PowerShell).
