---
name: reflection-loop
description: Use when a deliverable must be produced and then improved rather than merely finished — drafting a document, plan, spec, report, patch, or design; when the user asks for a second pass, a critical review, "reflect then refine", or says the last attempt was not good enough; or when the agent has just produced a first draft and is about to declare it done. Carries the execute → reflect → refine procedure, the iteration cap, and the two stopping conditions.
---

# The reflection loop

One-shot execution ends when the artifact exists. This loop ends when the artifact survives a critique. The difference is that the review is a real step with its own output, not a feeling that the work looks fine.

The loop is **execute → reflect → refine**, repeated at most **three times by default**. A request that states its own round count overrides that default; nothing else does.

## Before the loop: is it owed?

For a small, verifiable task — run the test, read the file, fix the typo — say the loop is being skipped and why, then just do the work. A critique round over a trivial change is noise that costs the user tokens and time, and treating it as mandatory is how this procedure turns into ceremony.

Run the loop when: the artifact has no single correct answer (documents, plans, designs, reports); the user asked for a review or a second pass; or the deliverable will be consumed by someone who cannot easily check it.

## Phase 1 — execute

Produce a **complete** first draft. Completeness matters more than polish, because the review can only judge what exists.

- Ground it in the real material first: read the actual files and requirements, restate the acceptance criteria, then write. A draft built on guesses spends the whole first review round discovering facts.
- Cover the whole requested scope. Never leave a deliberate hole so a later round has something to fill; the loop is not a ritual.
- Record the criteria you will be judged against before you draft, not after. Without them, "improve it" has no definition and the review degenerates into taste.

## Phase 2 — reflect

The draft is now a suspect. Critically analyze it against the criteria from phase 1, and produce findings the way the `independent-review` skill describes.

Prefer delegation to a fresh `subagent`: the reviewer's job is to not share your assumptions, and the cheapest way to guarantee that is a child that never saw your reasoning. Give it the original request, the acceptance criteria, and the draft — never your justifications.

If the review stays in this session, state the finding before defending the draft, rank findings before fixing any, and label the review as self-assessment.

## Phase 3 — refine

Produce the **next version**, addressing every actionable finding. This is a revision, not a rewrite: keep what the review did not challenge, and change only what it justified. A revision that quietly redoes everything throws away work that already passed judgment and usually reintroduces defects the review had not reached yet.

Then loop back to phase 2 **on the new version**. The next review judges the new draft, not the old one.

## Stopping

Stop on exactly two conditions:

1. **The review finds no further improvement worth making.** "Nothing found" must mean nothing — not "nothing I feel like fixing". A reviewer that returns `VERDICT: NO_FURTHER_IMPROVEMENT` ends the loop.
2. **The iteration cap is reached** — the round count the request stated, or 3 when it stated none. Report where the work stands and what is still known to be weak. Never present a capped run as converged.

Also stop when the remaining findings are disputed beyond resolution, or a round produces no change at all. In both cases say so instead of looping.

## Rules

- **Every round must produce a review and a new version.** A round that produces neither is a stall: stop and report it.
- **The reviewer is not the author and not the author's echo.** Reviewing your own draft in the same context is self-assessment, and it is allowed only as a fallback — label it as such.
- **The review is independent of the author, not of the criteria.** An "independent" critique that ignores the task's stated acceptance criteria and applies the reviewer's taste instead is worse than no review: it produces confident, actionable, wrong requirements.
- **Fix the highest-cost finding first**, not the easiest. Re-rank after each revision; fixing one defect often changes what matters most among the rest.
- **No fresh defects.** A revision that introduces a new problem has not improved the artifact, whatever the review said about the old one.
- **Grounding beats fluency.** A finding of "this reads well" is not a finding. Neither is "consider adding examples" with no statement of what is missing today.
- **Do not perform the loop for the user's benefit.** Announcing "now I will reflect" and then changing nothing is worse than skipping the loop, because it spends time and claims diligence.

## Artifact of the loop

The user gets the refined artifact, not the process. Report, in one or two lines: how many rounds ran, what the review actually changed, and what the last review still flags. A loop whose findings cannot be named did not happen.
