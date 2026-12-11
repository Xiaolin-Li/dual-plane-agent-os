# Editorial review for engineering documents and slides

Use this workflow for reports, summaries, explanations and presentation decks.
It supplements evidence checking; it does not replace it.

## Start with the reader's answer

Before drafting, establish:

- Who is reading, what they already know, and what they need to understand or decide.
- The main answer and the few supporting points that make it convincing.
- Which accepted material must stay unchanged.
- What belongs in the main story and what belongs in reference material.

Use the user's actual questions and previous corrections as evidence. A section
called "Executive summary" is useful only if it gives the reader the answer.
Do not let a database schema or a renderer's available fields determine the prose.

**Reader-action filter:** Include a path, config key, ID or check name only if it changes what the reader understands or does next. Leave verification, parity notes and debug traces in the PR description or logs.

**State each point once:** Put the takeaway in the opening, new causal detail in the body, and only the next action in the close—never repeat the same story across all three. Move secondary number breakdowns into a compact table or behind a link instead of stuffing parentheticals into prose.

## Match register to the medium

Pick one register before drafting; do not write a colleague message like a legal spec:

| Register | Audience &amp; Medium | Shape &amp; Depth |
|---|---|---|
| **Peer Ping / Email** | Colleague or partner team (chat, short email) | Start with who you are / context in 1 line, state the issue and concrete ask in 1 short paragraph per point, move logs/code details to links. |
| **Executive Brief / Newsletter** | Leaders or broad stakeholders | Lead with the user/business outcome in 2–3 lines; put numbers in cards or a small table; keep methodology in a collapsible section or appendix. |
| **Tech Spec / Cockpit** | Engineers implementing or auditing | Open with a 2-sentence plain-language summary, then supply exact schemas, thresholds, file paths, and verification commands below. |

**Peer Ping exemplar (avoid jargon walls):**
- *Avoid:* `Canary: /Health skips FormatA/FormatB and per-box traffic is low, so execute a synthetic .fmtA/.fmtB probe on the first patched host post-recycle.`
- *Prefer:* `Our health endpoint does not test FormatA/FormatB files, so after the first box restarts, run one quick test file of each type to confirm the fix.`

**No invented commitments:** Never volunteer the sender for unagreed work, ownership transfers or ETAs. Route ownership questions to the owner.

Read `~/.agent-os/voice.md` on demand if present; never require or auto-create it. Suggested local-only format: ~60–75 lines, with 3–5 `AI draft -> human sent + why` pairs per surface.
**Match taste, never mimic templates:** Adapt structure to the story rather than forcing identical section headers or bullet labels from an example.

## Draft from the facts, not from weak sentences

When a passage is repeatedly rejected, set it aside. Reconstruct the explanation
from the relevant facts: actor, action or failure, effect on the project, and the
change that would help next time. Editing synonyms in the rejected passage often
preserves its weak reasoning.

Keep established service, schema, property and experiment names. Explain their
role when needed. Replacing a precise name with "the path" or "readiness" usually
removes information rather than making it simpler.

For a lesson, connect an actual case to a useful action. For example:

> The query shard omitted the OCR field, so queries could not read text already
> present on the original item. Check the property through schema, population
> and query before opening the experiment.

This teaches more than:

> Ensure end-to-end readiness and preserve the intended consumer contract.

These are illustrative examples, not claims about a particular project.

## Place detail deliberately

The main body explains what happened, why it mattered and what follows.
The appendix supports lookup and fact checking.

Keep uncertainty beside the decision it changes. Put repeated provenance,
verification-state and measurement-method notes in one appropriate reference
location. Do not remove a limitation that changes the conclusion. Remove
sentences whose only purpose is to defend the author from possible criticism.

Use a table when the reader needs to compare or look something up. Use connected
paragraphs when the reader needs to follow a cause, sequence or argument.
A complete export of fields is reference material, not a finished narrative.

## Compose slides for presentation

A slide needs a visible point, supporting material and a clear reading order.
The key message must not survive only as a small footer beneath a diagram.

Reuse the same conclusions and evidence as the document, but choose the detail
for the medium. A summary slide, an accepted workmap and a lesson slide can have
different layouts. Preserve accepted diagrams rather than reworking them to
compensate for weak prose.

Prefer one example or a short case-to-action explanation to a list of abstract
principles. Move detailed assumptions and planning worksheets to reference
material when they distract from the main lesson.

## Review in separate passes

1. **Fact pass:** check support, scope, dates, causality and consequential unknowns.
   Verify official product/architecture names (never invent informal nicknames) and cross-check every prose number against its table.
2. **Editorial pass:** read the main prose consecutively, without the data tables
   or source links doing the explaining. Identify the point of each paragraph.
   Check for missing steps, repetition, abstract nouns and unnecessary caveats.
3. **Presentation pass:** inspect the actual page and slide. Check hierarchy,
   paragraph flow, text size, density and whether the main point is visible.
4. **Mechanical pass:** check references, data bindings, rendering and output
   preservation. These checks do not certify writing quality.

Inspect a complete representative page and the whole storyboard before bulk
publication. After rewriting, answer the reader's original questions using only
the artifact. If that still requires the chat history or an oral explanation,
the artifact needs more work.

## Learn from rejection without creating a rule pile

Record the failed passage, the misunderstanding it caused, and the successful
change in the owning project's review notes. Preserve useful accepted examples.
Update the shared method only when the lesson generalizes; keep private project
facts out of shared guidance.

After repeated rejection, change the approach or seek a focused calibration.
More tool calls, another model's agreement, a lint pass and a self-assigned score
are not substitutes for the user's judgment. Describe what was checked; do not
claim human acceptance.

## References

- [Google technical writing: audience](https://developers.google.com/tech-writing/one/audience):
  account for both the reader's role and proximity to the subject.
- [Google SRE example postmortem](https://sre.google/sre-book/example-postmortem/):
  study its direct links between summary, cause, impact and action. Borrow that
  clarity, not the incident template or its fictional details.
