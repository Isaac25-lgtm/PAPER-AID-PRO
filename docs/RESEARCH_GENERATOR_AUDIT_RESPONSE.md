# Research generator audit: response

Answers [PAPERAID_V2_RESEARCH_GENERATOR_AUDIT.md](PAPERAID_V2_RESEARCH_GENERATOR_AUDIT.md) (Codex, audited at
`e4e2580`). All fixes are on branch `fix/research-generator-audit`, so CI runs on push (RG23). Every finding has at
least one regression test. Most are in `backend/tests/test_generator_audit.py` (named `test_rgNN_...`), plus
`test_assistant.py`, `test_deepseek.py` and `frontend/src/test/generator.test.tsx`.

**Still off.** The generator and the assistant stay switched off (`GENERATOR_ENABLED` and `ASSISTANT_ENABLED` default
to false, RG25). DeepSeek has no key. Section 3 lists the decisions only the owner can make before either is switched
on.

## 1. Status of each finding

| ID | Severity | Status | Tests |
|---|---|---|---|
| RG01 | high | Fixed | `test_rg01_*`, `test_rg13_*` |
| RG02 | high | Fixed | `test_rg02_*` |
| RG03 | high | Fixed | `test_rg03_*`; frontend RG03 |
| RG04 | high | Fixed in code; the queue and worker are the owner's step (section 3) | `test_rg04_*` |
| RG05 | high | Fixed | `test_a_masters_proposal_*`, `test_rg16_rg19_*`; frontend RG05/RG16 |
| RG06 | high | Fixed | `test_assistant.py` (all) |
| RG07 | high | Code fixed; the notice and DeepSeek terms are the owner's step | `test_rg07_*` (2), `test_rg21_*` |
| RG08 | medium | Mitigated and documented | migration `lock_timeout`; release note |
| RG09 | high | Fixed | `test_rg09_*`, `test_a_metered_step_*` |
| RG10 | medium | Fixed | `test_deepseek.py` (RG10 tests) |
| RG11 | medium | Fixed | `test_deepseek.py` (RG11 tests) |
| RG12 | medium | Fixed | `test_rg12_rg20_*` |
| RG13 | medium | Fixed | `test_rg13_*`, `test_rg16_rg19_*` |
| RG14 | medium | Fixed | `test_ask_for_changes_*` |
| RG15 | medium | Fixed | `test_rg15_*` |
| RG16 | medium | Fixed | `test_rg16_rg19_*`, `test_without_ai_*`; frontend RG16 |
| RG17 | medium | Fixed | frontend "starting a proposal" |
| RG18 | medium | Fixed | `test_a_retried_message_*`, `test_a_conversation_answers_one_*`, `test_the_assistant_switch_*`; frontend RG18 |
| RG19 | medium | Fixed | `test_rg16_rg19_*`; frontend RG19 (2) |
| RG20 | medium | Fixed | `test_rg12_rg20_*` |
| RG21 | medium | Fixed | `test_rg21_*` |
| RG22 | medium | Fixed | `test_rg22_*` |
| RG23 | low | Fixed by using a `fix/**` branch | CI on push |
| RG24 | low | Fixed | frontend RG24 (3) |
| RG25 | medium | Fixed | `test_rg04_rg25_*`, `test_the_assistant_switch_*` |

## 2. What changed, by finding

**RG01: stale or partial publication.**
- A step now works on a `Snapshot` of its project and never writes to the live row while it runs.
- `generator/publish.py` stores the result and the job's outcome in one transaction. It first takes row locks read
  fresh from the database (`populate_existing`), and checks that the attempt still owns the job (its attempt token).
- A worker that lost its lease stores nothing. Claims are also read under a fresh lock. A crash before publication
  leaves nothing half-made.

**RG02: stranded jobs.**
- `jobs.recover_generation_jobs` runs every 15 minutes from scheduled maintenance. It picks up jobs with an expired
  lease and jobs queued for more than 40 minutes.
- It re-dispatches them under a new task name, and fails jobs that are out of attempts (2) or older than 3 hours, with
  a plain message.
- Maintenance reports the count (`generation_jobs_recovered`).

**RG03: overwriting a student's edits.**
- Each chapter records the document version PaperAid wrote (`written_version`).
- When a chapter is written again, the document is replaced only if it is still exactly that version, checked under a
  row lock. The replaced version is kept in the document's history first.
- If the student edited the chapter, the new text is saved as a separate document. The job's `result` points to it,
  and the page links to it.

**RG04: crowd-out.**
- Generator steps use their own Cloud Tasks queue (`TASKS_GENERATION_QUEUE`) and, optionally, their own worker
  service (`TASKS_GENERATION_TARGET_URL`, which is also the OIDC audience). On Cloud Tasks, a step is refused if that
  queue is not configured.
- No database connection is held during model or search calls: every call is preceded by a commit.
- DeepSeek calls share one pooled client per event loop, capped by `DEEPSEEK_MAX_CONCURRENCY`.
- Admission is one active step per student, `GENERATION_MAX_ACTIVE` steps at once for the whole deployment, and
  `GENERATION_MAX_PER_DAY` steps per day.
- The assistant has its own rate-limit bucket.

**RG05: unverified output presented as finished.**
- After the last repair, sentences that still break a code rule are removed (figures, tense, quotations, gap claims,
  untraceable citations).
- Every cited sentence then gets an independent support judgement against its sources' words; unsupported sentences
  are removed. Tables follow the same rules, or are left out.
- Figures in plan prose are checked against the evidence and the student's own figures. Allowed figures come only from
  the student's inputs, the typed plan numbers and the calculated sample, never from the plan's prose.
- Whatever the review still objects to is printed above the section and listed in the warnings.
- A plan the review did not approve, or one with assumed sampling settings, can only be approved with an explicit
  acknowledgment.

**RG06: assistant citations.**
- The model now answers in two parts. "Advice" has every sentence that reports a finding or carries a citation, an
  author-year citation or a DOI removed by code.
- "Claims" go through the platform's grounding checks (`check_claims`: exact quotes, matching figures), then
  `verify_support`.
- Claims citing evidence that was never given are removed. Removals are stated in the reply.

**RG07: privacy and egress (code part).**
- The worker re-checks, when it starts and at every stage, that the account is active, invited, verified, consented
  and in the AI cohort, and that AI and the generator are switched on (`auth.may_use_ai`).
- Search queries are minimized by code before they leave (`pipeline.public_query`). It removes e-mail addresses,
  links, identifier-shaped tokens, and words found only in the student's notes or title page.
- Generated chapters open with an "Drafted with AI" note, and assistant replies are labelled "AI-generated".
- The notice text and the DeepSeek terms are the owner's step: see section 3.

**RG08: migration and readiness.**
- The migration (never applied anywhere yet) sets `lock_timeout = 5s`. It cannot queue behind long writes; if it
  times out, nothing is applied and the release can simply be run again.
- `deploy/release.sh` now states the truth: the old revision's `/ready` reports 503 from migration until promotion,
  while `/health` stays 200.
- An automatic retry in `release.sh` was not added, because it would change the release's failure behaviour and its
  tests. If the uptime check alerts during that window, that is expected for the minutes of a release.

**RG09: cost budget.**
- Each step has a ceiling on model calls across all its attempts (plan 30, chapter 40, revision 16).
- Each attempt has an absolute deadline of 24 minutes. Provider timeouts shrink to the time left.
- Usage (calls, HTTP calls, prompt, completion and reasoning tokens) is recorded on the job at every stage.
- Section evidence is capped at 10 passages, and support checks run in batches of 30.
- Per-person hourly and daily limits sit on top of the deployment caps.

**RG10: DeepSeek errors and timeouts.**
- 400, 401, 402, 403 and 422 fail at once as `AI_UNAVAILABLE`. The cause is logged, never shown.
- 429, 5xx and transport errors are retried twice with backoff, then reported as rate-limited or upstream errors.
- Interactive calls have a 240-second deadline; background calls are bounded by the step's deadline.

**RG11: response validation.**
- Every response field is type-checked, and only `finish_reason: stop` is accepted.
- An empty text answer is refused.
- A JSON answer that is blank, invalid, missing a required field (defaults are never used to fill it) or fails strict
  validation is asked for once more, then discarded.

**RG12: evidence.**
- Evidence has an `identity` (a hash of the paper and the normalized passage) that is unique per project, so the same
  passage is stored once.
- Only evidence whose paper still exists is used.
- `coveredBy` is trusted only for known evidence ids.
- A step fails if every database search fails; partial outages are reported as notes.

**RG13: superseded plans.**
- Each job records the plan version it was asked for. Publication refuses to store a plan or chapter if the plan
  changed since.
- Plan edits and approval are refused while a step is running.

**RG14: revisions.**
- A revision merges into the stored chapter. Untouched sections keep their text, their table and their decision
  stamps, so "needs review" flags are not falsely cleared.

**RG15: guide rules.**
- `generator/statements.py` places objectives and questions from the approved plan word for word. Hypotheses are
  paired by null hypothesis, never by position, and descriptive questions get their own list.
- The writer's introduction may not list or restate them.
- A missing required table is reported.
- A chapter well under the guide's length for the level is reported, never padded.
- The guide asks for APA 6, but PaperAid formats in APA 7. This is stated wherever the guide is shown.

**RG16: sampling provenance.**
- Before any formula runs, `sampling.assess` checks the ranges, that a population figure has its source, and that a
  stated sample has its reason.
- Settings PaperAid assumed are listed for the student to confirm.
- The plan editor keeps the student's own figures in sync with the inputs, including clearing them.
- The page now has design-effect and non-response fields, which need their own source.

**RG17: discipline neutrality.**
- The start form has a field selector (the same list as search). It routes evidence searches to the right databases.
- The placeholders are no longer health-themed.
- The guide is named as Uganda Christian University's Academic Research Manual (April 2018), with the APA note.
- Objective counts read "2 to 3".

**RG18: assistant sessions.**
- Each message carries a client id, so a retried request returns the stored answer instead of asking again.
- A conversation answers one message at a time (409 while busy). A failure frees it, and the question is kept.
- Whitespace-only messages are refused.
- The conversation's `updated_at` is touched on every message.
- History is limited in SQL (12 turns to the model, the newest 200 messages shown).
- The assistant has its own rate-limit key, and the database is released before the model call.
- In the interface, a conversation created for a failed first message is kept and reused.

**RG19: forms and versions.**
- The plan editor saves against the version it was opened on, and now covers the primary question, the null and
  alternative hypotheses, and the objective-to-method alignment.
- A calculation result is cleared as soon as a figure changes.
- Forms are disabled while a step runs.
- Documents, progress and project caches are refreshed when a step ends.

**RG20: export.**
- Each proposal's export now includes its chapters (document ids, section texts, decision stamps), plan version and
  review, evidence with `paper_id`, `identity` and `chapter`, and every step with its error, usage and result.
- Assistant messages include ids, the model and the client id.
- The unused `document_id` link is gone, and the README describes the new contents.

**RG21: title page and logs.**
- Chapter One opens with a cover built locally from the title page. It is never sent to a model or a search; a test
  proves no prompt contains it.
- The database engine uses `hide_parameters=True`.

**RG22: indexes.**
- `generation_jobs.user_id` and `generation_evidence.paper_id` are indexed.
- The unused `research_projects.document_id` column is removed from the (unapplied) migration.

**RG23: CI.** Work is on `fix/research-generator-audit`, which the workflow runs on push.

**RG24: accessibility.**
- Enter never sends while an input method is composing.
- Citation links have descriptive labels, and the conversation is a polite live log.
- Step progress and outcomes are announced, and focus returns to the plan heading after editing.

**RG25: switches.** `GENERATOR_ENABLED` and `ASSISTANT_ENABLED` both default to off. Adding a provider key no longer
switches either on, and the status endpoints report the switch.

## 3. Decisions only the owner can make (before switching anything on)

1. **Privacy notice (RG07).** Approve wording for `frontend/src/pages/Static.tsx`, then bump `POLICY_VERSION` in
   `backend/app/policy.py` and `Static.tsx` together. A draft to start from:

   > **AI features (DeepSeek).** When you use an AI feature, PaperAid sends what that feature needs to DeepSeek
   > (Hangzhou DeepSeek Artificial Intelligence Co., Ltd.), which generates the answer.
   > - The proposal generator sends your study details, your plan and your change requests.
   > - The assistant sends your conversation and abstracts of relevant papers in your library.
   > - Research answers send your question and excerpts of the papers you selected.
   >
   > Your title-page details (name, registration number, supervisor) are never sent. Search terms sent to scholarly
   > databases are built from your topic and plan, with private details removed. [Where the data is processed,
   > retention and training terms: to be confirmed from DeepSeek's API terms for our account.] AI-generated text is
   > labelled; check it before you rely on it.

2. **DeepSeek account terms (RG07).** Confirm in writing what DeepSeek's API terms for our account say about
   training, retention and processing location. The public terms do not settle this. If they do not support the
   notice, do not switch AI on.
3. **Infrastructure (RG04).** Create the `paperaid-generation` Cloud Tasks queue, and optionally a separate worker
   service. Set `TASKS_GENERATION_QUEUE` (and `TASKS_GENERATION_TARGET_URL`), and the service timeout of 1800 s
   (`docs/DEPLOYMENT.md`). Both are billing actions that need the owner's approval.
4. **Caps.** Check the defaults: 6 steps per person per hour and 20 per day; 4 at once and 200 per day for the
   deployment; 6 assistant messages per minute. Set a spending cap on the DeepSeek account.
5. **Pilot.** Switch on staging first, with `AI_ACCESS=pilot` and a short pilot list.

## 4. Verification

- Backend: ruff, ruff format and mypy are clean, and the full pytest suite passes (counts are in the commit message
  of this branch).
- Frontend: tsc, 221 vitest tests and the production build pass.
- Not yet verified: CI (the branch is not pushed), staging, the real DeepSeek model (no key), and a browser walk-through.
