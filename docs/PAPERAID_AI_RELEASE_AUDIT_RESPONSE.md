# PaperAid AI release audit: response

Answers [PAPERAID_V2_PAPERAID_AI_RELEASE_AUDIT.md](PAPERAID_V2_PAPERAID_AI_RELEASE_AUDIT.md) (Codex, audited at
`ebd7ccd`). PA01 shipped first as a hotfix (PR #5, `44e0f1b`). The other 19 are fixed on `fix/paperaid-ai-audit`.

Every finding has a regression test:
- **Backend:** `backend/tests/test_paperaid_ai_audit.py` (`test_paNN_...`); PA20 is the pinned-clock rewrite of
  `test_anonymous_limits_are_per_caller_and_spoof_resistant`.
- **Frontend:** `frontend/src/test/assistantWidget.test.tsx` and `generator.test.tsx` ("PA01", "PA03" … "PA13").

PaperAid AI and the generator stay switched off. The owner decisions before switching them on are unchanged.

## Status

| ID | Severity | Status | Test |
|---|---|---|---|
| PA01 | High | Fixed, deployed (hotfix), confirmed in the browser on staging | frontend "PA01"; fails on the old code |
| PA02 | Medium | Fixed | browser check at phone width after deployment |
| PA03 | Medium | Fixed | widget "PA03" |
| PA04 | Medium | Fixed | widget "PA04/PA05" |
| PA05 | Medium | Fixed | widget focus and Escape tests |
| PA06 | Medium | Fixed | widget "PA06" |
| PA07 | Low | Fixed | generator "PA07" |
| PA08 | High | Fixed | `test_pa08_*` |
| PA09 | Medium | Fixed | `test_pa09_*` |
| PA10 | High | Improved: guidance kept, claims caught on every case tested; still rules, not understanding | `test_pa10_*` (3) |
| PA11 | High | Fixed | `test_pa11_*` (2) |
| PA12 | Medium | Fixed | `test_pa12_*` |
| PA13 | Medium | Fixed | `test_pa13_*`; frontend "PA13" |
| PA14 | Medium | Fixed | `test_pa14_pa15_*` |
| PA15 | Low | Fixed | `test_pa14_pa15_*` |
| PA16 | Medium | Fixed | `test_pa16_*`, `test_pa14_pa15_*` (index) |
| PA17 | Medium | Fixed | `test_pa17_*` |
| PA18 | Medium | Fixed (legacy sections are marked for review) | `test_pa18_*` |
| PA19 | Medium | Fixed | `test_pa19_*` |
| PA20 | Low | Fixed | the rewritten limit test |

## What changed

**PA01: blank workspace.**
- Every expression-bodied effect in the app now has a block body. These were the full page's scroll effect and five
  others, none of which returned a function.
- React therefore never receives a browser value, such as a scroll Promise, as a cleanup.
- Reproduced live on staging before the hotfix, and gone after it.

**PA02: footer taps on phones.**
- While the button is on screen, the shell's footer reserves the dock height plus the device's safe area at the
  bottom.
- The button itself sits above the safe area.

**PA03: sending while unavailable.**
- The panel and the full page send only on an affirmative `status.ai`.
- While the status loads, they say so; if it fails, they offer a retry.
- Nothing is created or posted meanwhile.

**PA04: both panels open.** While the chat panel is open, the button sets `data-assistant-open` on `<html>`. The page
guide hides itself under that flag and returns as it was when the panel closes.

**PA05: focus.**
- On opening, focus goes to the panel's heading, which is never disabled.
- Escape closes the panel from anywhere on the page.
- The button now comes first in the DOM, drawn below the panel, so Tab moves from it into the panel.

**PA06: contrast.**
- The button uses brand-700 with hover brand-800: white on brand-700 is about 5.2:1 (brand-500 was 3.3:1).
- In Night mode the tokens invert to a light orange with dark text.

**PA07: naming.** The guide, the demo and the tour call the paper Q&A "Ask my papers", its sidebar name. The tour
points general research and writing help to PaperAid AI.

**PA08: cover privacy after deletion.**
- Title-page details (name, registration number, supervisor) are now recorded on the account in `private_details`
  when a proposal is created. Migration `f3b8d2c6a915` backfills them from every existing title page.
- Redaction reads the account's details and any remaining title pages, so deleting a proposal no longer removes its
  chapters' protection.
- The details are listed in the account export (`profile.json`) and removed with the account.

**PA09: restoration.**
- `Redaction` records the placeholders it issued in the request, and `restore` expands only those. An invented or
  never-sent placeholder stays as written, and nothing is deleted.
- The passage check restores only its display text (`answer`, `gaps`) and no longer round-trips JSON. Source quotes,
  ids and offsets are untouched.

**PA10: the claim rules.** The detector was rewritten to judge each sentence:
1. A sentence about the student's own study or the future never counts.
2. An explicit report of research always counts ("Evidence suggests…", "It is well established…").
3. Procedural writing is then exempt: an instruction, advice with a modal, or a sentence addressed to the reader.
4. Everything else counts if it states an effect or comparison, or is a past-tense statement with a subject
   ("Respondents preferred shorter forms."). An -ed word after a determiner, auxiliary or preposition is an
   adjective or passive ("the reduced budget", "were collected").

Other details:
- "that" is no longer a reporting verb, so "Studies that use mixed methods…" is kept.
- Chapter Three is no longer exempt from effect claims, because the planned study is exempt sentence by sentence.
- Table cells, which are fragments, count a past verb only with an object: "Cost reduced uptake" fails, while
  "Questionnaire pretested in Gulu" and "Document the reduced budget" pass.
- Review notes quote only a sentence's first three words, so a removed claim never reappears inside the chapter.
- The chapter route, the assistant route and a 16-sentence diagnostic set (Codex's examples among them) all pass.
- **Limit:** these are rules, not understanding. Sentences they cannot classify are still subject to review and the
  support check, and a model-based classifier remains an option once real outputs can be measured.

**PA11: evidence after revocation.**
- The evidence checkpoint now holds its locks until the evidence commits: the job row and a share lock on the account
  (`checkpoint(hold=True)`).
- `upsert_public_paper(commit=False)` lets the catalog entry be written in that same transaction, where previously
  its own commit released the fence.
- A revocation that arrives during the write waits for it, and the next check stops the step. The test shows the
  revoking transaction blocked during the write, then the job stopping.
- Provider retries (transport, 429/5xx, and the JSON re-ask) call the worker's check first (`Meter.before_retry`).

**PA12: busy after two completions.** Every terminal path of `reply` frees the turn if it still owns it, in the same
transaction. That covers the path that finds the question already answered and the concurrent-insert path.

**PA13: transcript order.**
- `reply_to` is in the message API and the export.
- History, model context and both views order each answer right after its question; unlinked older answers stay in
  their recorded place.
- Both views refetch the conversation when the window regains focus.

**PA14: duplicate active jobs.** Both `e7a1c5d9f3b2` and the new `f3b8d2c6a915` first close all but the newest active
step per student, with a plain reason, and only then create the one-active-step index. The test seeds two queued jobs
on the original schema and upgrades.

**PA15: shadowed constraint.** The evidence constraint is looked up on its own table in the current schema. The new
revision re-verifies it for databases already at `e7a1c5d9f3b2`. The test creates a same-named constraint in another
schema first.

**PA16: arXiv lookup.**
- Discovery compares the canonical id on both sides: lowercase, without an `arXiv:` prefix or a version suffix
  (`CANONICAL_ARXIV_SQL`).
- `f3b8d2c6a915` indexes that exact expression.

**PA17: model rationale.**
- A stated target's reason comes only from the student; a drafted one is never used. A plan without the reason
  cannot be approved until the student writes one.
- Switching to a calculated method clears the stated target and its reason, so a regeneration cannot bring them back.

**PA18: legacy warnings.** A section stored before review results were recorded is marked "check before use" when
another section is revised, instead of being shown as clean.

**PA19: embedding waits.**
- Passage search ends its read transaction before asking the embedding provider for the query vector.
- Chunk indexing ends its read before the first embedding call; each batch writes in its own short transaction.

**PA20: test clock.** The per-caller limit test pins the limiter's clock mid-minute.

## Release

Migration `f3b8d2c6a915` is new, so the next API release applies it. The website changes deploy with the frontend
script.
