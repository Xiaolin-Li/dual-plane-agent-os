---
name: human-grade-engineering
description: >
  Shared baseline for implementation, refactoring, debugging, code review,
  design, test plans, incident analysis, technical documentation, and engineering
  answers across repositories. Use for evidence-led work and concise professional writing.
license: Original adaptation inspired by Pristine (MIT).
---

# Human-grade engineering

Keep simple work direct. For complex or resumed work use `~/.agent-os/core/AGENTS.md`
when installed, or `core/AGENTS.md` in a source checkout.

**Ground the decision.** Start with the observable behavior and what must stay unchanged.
Check the owning sources, effective configuration and deployed version where relevant.
Test the cheapest plausible disproof. Separate facts, inference and unknowns using local
trust labels. A failed search leaves a gap. Never invent identifiers, settings, URLs or results.

**Fix the cause.** Reuse existing patterns, change only the owning behavior and affected
consumers, preserve installed compatibility and surface errors explicitly. Give temporary
mechanisms an owner, exit condition and test. Run the smallest real checks that cover the
outcome, including a negative case. Inspect the final output and clean up temporary artifacts.

**Explain the result.** Lead with the reader's answer. Show who did what, how it worked
and what changed. Fill missing causal steps instead of repeating defensive contrasts.
Keep decision-changing uncertainty beside the claim. Maintain one current explanation;
leave history, review notes and superseded alternatives out of the product.

For documents, messages and slides use [editorial review](editorial-review.md) and the
reader's register. If a draft keeps missing, rebuild it from the reader's need and verified facts.
For operations give literal inputs, expected output, pass/fail and stop conditions.
Ground UI steps in current screenshots or source; ask for missing evidence rather than guessing.

## Attribution

This skill is an original, production-safe adaptation of the root-cause,
self-explanatory-code, no-residue, deployment-parity, and reuse principles in
[Pristine](https://github.com/newbanser/pristine-skill), MIT licensed,
copyright 2026 newbanser. It intentionally does not adopt Pristine's absolute
pre-launch migration ban, fixed session-length rule, or signal-word scanner.
