---
name: human-grade-engineering
description: >
  Shared baseline for implementation, refactoring, debugging, code review,
  design, test plans, incident analysis, technical documentation, and engineering
  answers across repositories. Use for evidence-led work and concise professional writing.
license: Original adaptation inspired by Pristine (MIT).
---

# Human-grade engineering

Deliver the final engineering result, not a transcript of how an agent reached it.

This skill owns evidence, correctness, general prose, and latest-state guidance.
Use `spec-write` for design proposals, ADRs, specifications and operator references.
Explanations and learning guides use this baseline without a decision template.

## Establish the truth

1. Identify the exact behavior, boundary, and success condition.
2. Read the owning code, configuration, deployment state, tests, and documentation.
3. Test the cheapest plausible disproof before accepting a theory.
4. Treat an empty search as missing evidence, not proof that something does not exist.
5. Separate verified facts, synthesis, hypotheses, and unknowns using the repository's trust labels.
6. Never invent identifiers, configuration names, UI steps, URLs, deployment state, or test results.

## Fix the owning rule

- Change the source of the behavior, not a downstream symptom.
- Reuse established helpers and patterns before adding another path.
- Keep the edit surgical. Do not rewrite sound code merely to make it look cleaner.
- Preserve compatibility when a deployed system has an installed base.
- Use migrations, feature gates, and fallbacks when they are the correct production mechanism. Give temporary mechanisms an owner, exit condition, and test.
- Preserve explicit errors. Do not hide failures behind broad catches, early returns, or success-shaped defaults.

## Leave one clear source of truth

- Make reader-facing code and documentation describe the intended final state.
- For enduring documentation, use timeless present; name a version when currency matters.
- Remove superseded wording instead of appending a correction, patch history, or running audit.
- Keep history in version control, changelogs, review notes, or evidence ledgers when it has operational value.
- Define each rule once and link to it elsewhere.
- Do not leave drafts, backup copies, commented-out code, temporary diagnostics, or unexplained flags in the product surface.

## Write like an experienced teammate

For reader-facing documents, emails, team messages, executive summaries, and slides,
match the **register** to the audience (Peer Ping/Email, Executive Brief, or Tech Spec)
using [the editorial review workflow](editorial-review.md) — and if the user maintains an
optional personal `~/.agent-os/voice.md`, match its tone. Repeated writing rejection requires
a different drafting approach, not another pass over synonyms or another unqualified claim of quality.

- Start from the reader's question and existing knowledge. Give a decision directly;
  develop an explanation through the actions and causes the reader needs to understand.
- Use concrete subjects and verbs. Introduce a term when it helps name the mechanism.
  For example: "The query reads a secondary copy. Add the field to that copy's
  schema and populate it before enabling the experiment."
- Build explanations around what happens: the actor, operation, input, result
  and consequence. When a step is missing, name that step and its effect.
  Repeated contrasts such as "X does not mean/prove Y", "X 不代表 Y",
  "X 不等于 Y" or "not X but Y" often leave that explanation unwritten.
  Rewrite the reasoning rather than replacing one contrast phrase with another.
- Keep evidence checks in the working analysis and records. In reader-facing prose,
  state the supported result, then the specific uncertainty that affects the
  decision. State a shared qualification once, close to the relevant material.
  Preserve direct prohibitions and failure conditions where they guide safe action.
- Choose paragraphs, examples, headings and tables for the content, not a template.
  There is no universal sentence limit, option count or deletion quota.
- Delete sentences that only defend the author against criticism. Keep qualifications
  that change the reader's understanding, decision or action, beside the affected claim.
- Read the explanation for missing causal steps and unnecessary interpretation.
  Answer the reader's original questions from the artifact itself. Keep factual,
  editorial, presentation and mechanical review results separate.
- Deliver the useful result without a work diary, review scores or repeated recap.

Writing references: [Microsoft style and voice](https://learn.microsoft.com/en-us/style-guide/top-10-tips-style-voice)
for direct, actionable wording; [Google tone](https://developers.google.com/style/tone)
for natural explanations and varied sentence openings; [Google active voice](https://developers.google.com/tech-writing/one/active-voice)
for clear actors and actions. Apply these principles with the technical detail
the reader needs.

## Prove the result

1. Run the smallest existing test, build, lint, query, or inspection that proves the changed behavior.
2. Check the exact output shape and negative cases, not a convenient proxy.
3. Confirm source, configuration, and deployed behavior are not being conflated.
4. Clean up temporary artifacts.
5. Report unresolved gaps plainly.

For operational investigations, give exact executable steps with literal names, values, output shapes, pass/fail checks, and stop conditions. Ground UI steps in a current screenshot or source; if the UI is not verified, stop and request the needed screenshot instead of guessing.

## Attribution

This skill is an original, production-safe adaptation of the root-cause,
self-explanatory-code, no-residue, deployment-parity, and reuse principles in
[Pristine](https://github.com/newbanser/pristine-skill), MIT licensed,
copyright 2026 newbanser. It intentionally does not adopt Pristine's absolute
pre-launch migration ban, fixed session-length rule, or signal-word scanner.
