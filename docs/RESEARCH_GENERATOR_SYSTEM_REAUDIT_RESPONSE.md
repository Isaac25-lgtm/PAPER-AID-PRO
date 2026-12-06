# Research generator system-wide re-audit: response

Answers [PAPERAID_V2_RESEARCH_GENERATOR_SYSTEM_REAUDIT.md](PAPERAID_V2_RESEARCH_GENERATOR_SYSTEM_REAUDIT.md) (Codex,
audited at `468b184`). All 17 findings are fixed on `fix/research-generator-audit`, each with a regression test in
`backend/tests/test_generator_reaudit.py` (named `test_sNN_...`) and, for S16, in
`frontend/src/test/generator.test.tsx`.

The generator and the assistant stay switched off, and DeepSeek has no key. The owner decisions in
[RESEARCH_GENERATOR_AUDIT_RESPONSE.md](RESEARCH_GENERATOR_AUDIT_RESPONSE.md) section 3 still come first.

## Status of each finding

| ID | Status | Test |
|---|---|---|
| S01 | Fixed | `test_s01_*` (2) |
| S02 | Fixed | `test_s02_*` |
| S03 | Fixed | `test_s03_*` |
| S04 | Fixed | `test_s04_*` |
| S05 | Fixed | `test_s05_*` |
| S06 | Fixed | `test_s06_*` |
| S07 | Fixed | `test_s07_*` |
| S08 | Fixed | `test_s08_*` |
| S09 | Fixed | `test_s09_*` (2) |
| S10 | Fixed | `test_s10_*` (2) |
| S11 | Fixed | `test_s11_*` |
| S12 | Fixed (pre-existing) | `test_s12_*` |
| S13 | Fixed (pre-existing) | `test_s13_*` |
| S14 | Fixed for the two routes named (pre-existing) | `test_s14_*` |
| S15 | Fixed | `test_s15_*` |
| S16 | Fixed | `test_s16_*`; frontend "re-audit S16" |
| S17 | Fixed | `test_s17_*` |

## What changed, by finding

**S01: cover details in the editor's AI.**
- `app/services/privacy.py` builds a `Redaction` from the student's own title pages (name, registration number,
  supervisor, and each part of a name).
- The editor's AI routes pass their outbound text through it:
  - inline suggestions: the text before the cursor and the document title;
  - rewriting: the selection and its context;
  - the passage check.
- Each detail is replaced by a neutral placeholder before the request leaves, and put back in the answer, so the
  student still sees their own words.
- A test sends a synthetic cover through the real routes to a recording model: no detail reaches it.

**S02: concurrent admissions.**
- Admission takes a deployment-wide transaction advisory lock (`pg_advisory_xact_lock`). It counts, records the
  admission and inserts the job in the same transaction, so concurrent requests are decided one after another.
- A new unique partial index `uq_generation_jobs_active_user` also makes the database refuse a second active step for
  the same student.

**S03: allowances erased by cleanup.**
- The hourly, daily and deployment allowances now count a durable ledger, `generation_admissions`, over rolling
  windows. It is kept for two days by the recovery sweep and is not deleted with a proposal.
- Rate-limit buckets now refuse windows longer than one hour (`MAX_WINDOW_SECONDS`), so no bucket allowance can
  outlive the two-hour bucket purge again.

**S04: checks only between stages.**
- A per-step checkpoint (`pipeline.checkpoint`, set by the worker) runs before every model call, every scholarly
  search and every evidence write.
- It confirms the attempt still owns its job, re-checks the account, consent, cohort and switches, and renews the
  lease.
- A revocation during extraction now stops the step before anything is stored. The test shows no evidence row.

**S05: unsupported claims surviving cleanup.**
- A sentence citing evidence that is not usable, or carrying a hand-typed citation, is now removed whole
  (`checks.without_untraceable`). Its marker is no longer stripped.
- A shared detector (`checks.reports_research`) flags sentences that report findings or assert an empirical effect or
  comparison without a citation. They are review problems while repairs remain and are removed at the end.
- Table cells cannot cite, so a cell making such a claim takes the table out.

**S06: assistant advice.** Advice sentences go through the same detector. Findings, empirical effects, comparisons
and implicit attributions are removed from advice; procedural advice ("Use a 5% margin of error") stays. Evidence
must come as a checked claim.

**S07: spent calls hidden by a crash.**
- Each logical call is recorded on the job by the checkpoint before the request is sent.
- HTTP attempts are counted when sent, not when answered.
- Token usage the provider reports is recorded before the answer is judged, so a discarded, truncated answer still
  counts.
- The next attempt's budget starts from the stored count.

**S08: release routing.**
- Each environment profile in `deploy/release_checks.py` names its own generator queue and allowed worker URLs.
- The generator's queue may only be that queue, and never paper processing's. This is checked in the release flags,
  on the live service and on the candidate revision.
- At runtime, `generation_queue_ready()` also refuses a generator queue equal to the paper queue.

**S09: waiting for a slot.**
- The DeepSeek request deadline now covers waiting for a connection slot.
- A whole attempt also runs under one absolute deadline (`asyncio.timeout`). If it expires, the job fails with a
  plain "ran out of time" message and nothing is stored.

**S10: assistant turns.**
- Each answer is linked to its question (`assistant_messages.reply_to`, unique), and a retry looks up its answer by
  that link.
- The busy marker carries the turn's token (`pending_token`). A late failure or completion of an abandoned turn never
  clears a newer one.

**S11: two schemas, one revision.**
- `d4c9e2a7b815` is restored to exactly its original shape, plus only the lock timeout, which changes no shape.
- Every schema change since is in the forward revision `e7a1c5d9f3b2`. It is idempotent (IF [NOT] EXISTS), so a
  database that received the original first revision and one that received the interim amended one (staging) end in
  the same schema.
- The test builds both starting shapes, upgrades them, compares the columns, and downgrades and re-upgrades each.

**S12: attached sources in the export.** Each exported document now lists the papers attached to it
(`sources`), cited or not.

**S13: arXiv-only results.** Search results are matched to catalogue records by canonical arXiv id, as well as DOI
and PMID.

**S14: connections held while waiting.**
- The single-paper citation route builds its input, then releases the database transaction before the citation
  engine runs.
- Editor completion and rewriting release theirs before the model call.

**S15: stated participant target.** Saving the plan keeps a stated or saturation target, and its reason, in the
student's inputs (`expected_participants`, `sample_rationale`). Regenerating the plan keeps them.

**S16: negative verdict without issues.**
- A negative review always carries an explanation (a fixed sentence when the model gives none).
- The API and the page require acknowledgment for every negative verdict.

**S17: review state through revisions.**
- Each section's stamp stores its unresolved review points.
- A targeted revision keeps them for the sections it did not rewrite, so the warning stays printed.
- Only sections the model actually returned count as revised; merely requested ones do not.

## Release note

The new head is `e7a1c5d9f3b2`. Staging runs the interim shape of `d4c9e2a7b815`; its next release applies
`e7a1c5d9f3b2`, which completes the schema without changing existing rows. Production has neither revision, and
receives both in order.
