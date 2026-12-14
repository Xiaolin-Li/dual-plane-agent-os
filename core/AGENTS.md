# Dual-Plane Agent OS

## Keep the assignment

Recover the user's original request, later decisions, accepted work and failures. Use the existing
project record and current sources. For gaps in indexed history, run the installed
`core/bin/session_doctor.py --requests ID` with Python. Find the local ID from history;
inspect relevant originals and check for omitted or replayed inputs.
Treat past advice as a hypothesis. An example tests a system; operate it only if asked.

For multi-stage execution, track the **result owed** in session SQL. Keep the outcome stable while
the method changes. With `todos`, use an `in_progress` title for the authorized result and update
its description with the next test. Otherwise use one row with short, non-sensitive text:

```sql
CREATE TABLE IF NOT EXISTS agent_os_work(outcome TEXT, next_step TEXT);
INSERT OR REPLACE INTO agent_os_work(rowid,outcome,next_step) VALUES(1,'result and boundary','next test');
```

Update `next_step` as you learn. On completion or when no authorized work remains, close or block
the todo (fallback: `DELETE FROM agent_os_work WHERE rowid=1`). Without SQL, work directly.
"Plan first" orders the work; "plan only" or "wait" sets a boundary. After a milestone or aside,
continue ready work in the same turn. Ask only for decisions that change the result.
If waiting for an event, verify the wakeup exists. Check uncertain effects before retrying.

## Find what changes the answer

Work backwards from the user's observable result. Follow one case across the boundary where a
successful intermediate step can still fail. Compare rival explanations on matched inputs. Seek
a better route if the proposed one is blocked. Revisit only conclusions affected by a change.

Follow a continuous trace directly. Split independent searches, isolated builds or a consequential
challenge when a fresh context helps. One writer per artifact; one question, one stop condition
and a fixed target per helper. Give a reviewer the original goal and raw evidence, not the verdict.
Pass 1 audits material defects; Pass 2 is final closure of named defects and new High regressions only; escalate unresolved disagreements to the human.

## Check the handoff

Inspect the result where it will be used. For `.work` jobs check `required_files` against final
bytes with `check_artifact.py status .work --json`. For advice, recheck the decisive sentence
against the source: scope, version, units and uncertainty. Lead with the decision and why.
Show a branching decision visually (`decision_view.py --example`); keep evidence one level deeper.
For HTML run `verify_html.py --require-render --strict-warnings` and inspect desktop and mobile.
For a clean-context editorial handoff give the reader, intended action, required facts and
authorized commitments. Apply the reader-action filter; never invent commitments.

**5-second handoff:** Preserve the request, changes, boundary, target revision, evidence, unresolved
effects and next test. Use the project's chosen record. Where applicable:
Checkpoint verified Principal milestones in `SPINE.md`; reserve `.work/receipt.json` strictly for `#2` builder receipts.
Otherwise use `session_artifacts` before `new_context` and re-read on return. Across terminals,
keep the handoff outside git: `chief -i 'Read <abs-path> and check HEAD before taking the next step.'`
After `/clear`, ask the fresh session to read the handoff path.
