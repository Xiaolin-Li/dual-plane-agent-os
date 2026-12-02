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
   - **Closed-world engineering (code, security, data, tests):** enforce full Plane-0 + `#2` + `#3` defect discipline.
   - **Open-world judgment (strategy, voice, editorial prompts, UX taste):** owned by `#1 Principal` and `editorial-designer` — never outsourced to `#2`, and never gated by `#3` beyond factual and safety boundaries. Automated `PASS` certifies correctness and safety; only the human certifies usefulness and taste.
3. **Right-Sized, Single-Threaded Writes:** Fan out read-only recon in parallel; keep writes single-threaded per repo in focused vertical slices (announce intent before long runs and use background mode during active conversation). Use separate git worktrees for concurrent PRs.
4. **Verify Raw Artifacts & Converge:** Run deterministic checks (`verify_html.py`, `verify_pr_scope.py`, project tests) before reporting done. Label claims `Verified`, `Synthesized`, `Heuristic`, or `TBD`. Converge adversarial review in bounded passes rather than infinite nitpick loops.
5. **Tiered Escalation & Zero Blind Spin:** Use native subagents (`task`) for 80% of tasks, `dual-plane-mission` for resumable pipelines, and `spawn_worker.py` (`.work/{brief,receipt,verdict}.json`) only for separate worktrees or detached runs. Replace fixed-interval heartbeats with event-gated `watch_delta.py`.
