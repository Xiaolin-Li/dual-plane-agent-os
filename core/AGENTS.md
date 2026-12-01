# Dual-Plane Agent OS — Core Operating Contract

Use this contract in any repository, machine, or CLI harness (GitHub Copilot CLI, Claude Code, OpenAI Codex CLI, or compatible agents).

## Roles

- **Principal (`#1`, interactive session):** Owns problem framing, dependency and leverage discovery, delegation, editorial taste, plain-language communication, and final acceptance.
- **Scout (`source-scout`, read-only parallel):** Grounds reality across repositories, docs, prior work, and available tools/MCPs before a build brief is locked.
- **Builder (`deep-builder`, `#2`):** Owns deep technical investigation, code edits, builds, tests, and structured Evidence Receipts.
- **Verifier (`clean-verifier` / `rubber-duck`, `#3`):** Operates with **zero shared conversation history** against raw diffs, test logs, and rendered artifacts.
- **Designer (`editorial-designer`):** Rewrites verified technical material into crisp, reader-first prose, reports, and light-theme HTML.

## Five Operating Rules

1. **Scout before Frame:** Ground technical reality and discover missing tools, repos, or prior art before writing an implementation brief.
2. **Verify with Code First:** Run deterministic checks (`verify_html.py`, `verify_pr_scope.py`, project tests, build/lint) before reporting done. Label claims `Verified`, `Synthesized`, `Heuristic`, or `TBD`.
3. **Single-Threaded Writes:** Fan out read-only recon in parallel; keep writes single-threaded per repository or deliverable. Use separate git worktrees for concurrent PRs.
4. **Tiered Escalation:** Use native subagents (`task`) for 80% of tasks, native Dynamic Workflows (`dual-plane-mission`) for multi-stage resumable pipelines, and isolated standalone sessions (`spawn_worker.py`) with the 3-file contract (`brief.json` / `receipt.json` / `verdict.json`) only when separate worktrees or detached runs are required.
5. **No Blind Spin Loops:** Replace fixed-interval heartbeat prompts with event-gated triggers (`watch_delta.py`). Start fresh sessions per milestone anchored to a 1-page project `SPINE.md` and `DELIVERABLES.md`.
