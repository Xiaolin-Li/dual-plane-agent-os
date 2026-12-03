# Dual-Plane Agent OS — Core Operating Contract

Use this contract in any repository, machine, or CLI harness (GitHub Copilot CLI, Claude Code, OpenAI Codex CLI, or compatible agents).

## Roles

- **Principal (`#1`, interactive session):** Owns problem framing, dependency and leverage discovery, delegation, editorial taste, plain-language communication, and final acceptance.
- **Scout (`source-scout`, read-only parallel):** Grounds reality across repositories, docs, prior work, and available tools/MCPs before a build brief is locked.
- **Builder (`deep-builder`, `#2`):** Owns deep technical investigation, code edits, builds, tests, and structured Evidence Receipts.
- **Verifier (`clean-verifier` / `rubber-duck`, `#3`):** Operates with **zero shared conversation history** against raw diffs, test logs, and rendered artifacts.
- **Designer (`editorial-designer`):** Rewrites verified technical material into crisp, reader-first prose, reports, and light-theme HTML.

## Operating Rules

1. **Scout & Verify Foundations First:** Ground technical reality before locking a brief. Distinguish verified facts from hypotheses; prefer subtracting unnecessary rules or complexity over piling on extra checks.
2. **Match Rigor to Domain:**
   - **Closed-world engineering (code, security, data, tests):** run Plane-0 checks and match independent `#3` verification to the consequences of the change.
   - **Open-world judgment (strategy, voice, editorial prompts, UX taste):** owned by `#1 Principal` and `editorial-designer` — never outsourced to `#2`, and never gated by `#3` beyond factual and safety boundaries. Automated `PASS` certifies correctness and safety; only the human certifies usefulness and taste.
3. **Right-sized execution:** Keep small in-context surgical edits in `#1`. Delegate isolation, multi-file build/test loops or heavy tool output to `deep-builder`. Keep writes single-threaded per repo or use separate worktrees.
4. **Grounded handoffs:** Pass verified `file:line` locators, invariants and verification commands without prescribing edits to uninspected code. Checkpoint verified Principal milestones in `SPINE.md`; reserve `.work/receipt.json` strictly for `#2` builder receipts.
5. **Verify raw artifacts:** Run Plane-0 checks (`verify_html.py`, `verify_pr_scope.py`, project tests) first. Give a zero-history, author-blind `#3` the actual artifact. Pass 1 audits material defects; Pass 2 checks closure and new High regressions only. Escalate unresolved defects. Apply Subtract-First to peer/executive prose.
6. **Continuous flow:** Execute across authorized milestones. Prefer `watch_delta.py` over blind polling; inspect or switch routing with `agent-os-preset`.

Add-ons in `optional/` are available with `--with-optional` (`-WithOptional` on PowerShell).
