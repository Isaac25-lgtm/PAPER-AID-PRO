# Audit brief: re-audit fixes, release to production, and the floating PaperAid AI chat

**For:** Codex (independent reviewer). Read `AGENTS.md` first.

**Mode: audit only.** Report findings. Do not change code, push, deploy, open pull requests, or send any request to
production or staging. Make no real AI calls (there is no DeepSeek key anywhere). Maintainers fix against your
report afterwards.

**Scope:** everything on `main` after `468b184`, the commit your system-wide re-audit covered
(`docs/PAPERAID_V2_RESEARCH_GENERATOR_SYSTEM_REAUDIT.md`), up to the commit that adds this brief. That is 37 files,
about 1,760 lines added and 190 removed:

```bash
git log --oneline 468b184..main
git diff 468b184 main
```

The previous brief is in git history at `e4e2580:docs/AUDIT_BRIEF.md`.

## 1. What happened since your re-audit

| Commit | What |
|---|---|
| `0fabe95` | Fixes for S01–S17, with `backend/tests/test_generator_reaudit.py` (20 tests). Response: `docs/RESEARCH_GENERATOR_SYSTEM_REAUDIT_RESPONSE.md` |
| `3b2fa3b` | PR #1 merged: the generator, the assistant, DeepSeek and both audit rounds are now on `main` |
| `71cd0ca` → `a3c8512` | PR #2: the assistant as a floating chat on every signed-in page |
| `f18491d` → `d37e9a6` | PR #3: renamed "PaperAid AI"; a labelled "Ask PaperAid AI" button; the page guide moved above it |

**It is now live.** The owner asked for it, so it was released with `deploy/release.sh` and the frontend deploy scripts.

| | API | Schema | Website |
|---|---|---|---|
| Production | `paperaid-api-00048-ret`, built from `3b2fa3b` (the backend has not changed since) | `e7a1c5d9f3b2` (it was `b3d7e1a9c4f2`, so both new revisions ran) | built from `d37e9a6` |
| Staging | `paperaid-api-staging-00035-mam`, from `3b2fa3b` | `e7a1c5d9f3b2`, upgraded from the interim shape of `d4c9e2a7b815` | built from `d37e9a6` |

Live configuration:
- `GENERATOR_ENABLED` and `ASSISTANT_ENABLED` are unset, so both features are off.
- There is no DeepSeek key, and `TASKS_GENERATION_QUEUE` is unset.
- Signed-in users now see "Proposal generator" and "PaperAid AI" in the sidebar, and the "Ask PaperAid AI" button.
  Each shows a "switched off" notice.

CI passed on every commit. Local results before the last merge: backend 483 passed (7 opt-in live tests deselected),
ruff, format and mypy clean; frontend 229 passed, tsc and build clean.

## 2. The two questions

1. **Did the S01–S17 fixes hold?** Check each one at its real entry point, not only through its test, and look for
   regressions they introduced. Section 3 lists where each fix lives and what we are least sure of.
2. **Is the live system safe as it stands, with AI off?** Question 1 of your last report still applies to the code
   once AI is switched on. With it off, does anything users rely on behave differently from before `3b2fa3b`? That
   covers search, library, uploads, documents and the editor, citations, exports, Ask my papers, Deep research,
   account export and deletion, admin maintenance, releases and the shell, now that the chat button and the
   renamed navigation are on every page.

## 3. Where each fix lives, and what to look at hardest

| ID | Fix (files) | Our doubts: please test these |
|---|---|---|
| S01 | `app/services/privacy.py`; `routes/tools.py` (`/ai/rewrite`, `/ai/complete`); `routes/documents.py` (passage check) | Only these three routes redact. Do other AI routes carry editor text: Ask my papers, Deep research, summaries, anything in `features.py`? Each part of a name of 3+ characters starting with a capital is redacted (so "Peter" everywhere). Could that wreck ordinary text, or leak through a different case, an initial or a possessive? `restore()` maps placeholders back: what if the model invents "[private detail 9]"? The passage check round-trips its result through `json.dumps(default=str)`. |
| S02 | `routes/generator.py` `_admit` (`pg_advisory_xact_lock`) and the job insert in one transaction; index `uq_generation_jobs_active_user` | Is the lock released before `enqueue_generation`, so no lock is held during dispatch? Do the recovery sweep, the requeue path or a retry ever hold two active rows for one user (unique-index violations)? Does every refusal path roll back without counting? |
| S03 | `generation_admissions` table and model; `rate_limit.py` (`MAX_WINDOW_SECONDS`); the purge in `jobs.recover_generation_jobs` | Rolling windows replace the old buckets. Did any other caller of `enforce_rate_limit` pass a window over 3600 s, which would now raise? We found none; please confirm. Is the two-day retention right for the daily caps? |
| S04/S07 | `pipeline.checkpoint`/`checkpoints` (ContextVar); `jobs.run_generation` `renew()`; call sites in `_Metered` and `gather_evidence` | The checkpoint commits on the same `AsyncSession` the pipeline uses. Is there ever a pending pipeline write when it runs, which it would then commit (or roll back on `_Superseded`)? There is one DB write per model call, so check its cost. Usage is persisted before sending: confirm no double counting across attempts (`prior_usage` + the meter). |
| S05 | `checks.py`: `FINDING`, `EMPIRICAL`, `OWN_OR_FUTURE`, `reports_research`, `uncited_claim_problems`, `without_untraceable`; `pipeline._final_checks` | These detectors are regular expressions. `FINDING` accepts "that" as its verb, so "Studies that use mixed methods..." may be flagged. Measure false positives that would strip legitimate prose (Chapter One background, Chapter Three methods) and false negatives (implicit claims). Tables with any uncited empirical cell are dropped: is that too aggressive for work plans or budgets? |
| S06 | `assistant.clean_advice` uses `reports_research` | The same detector on advice: does it strip sound procedural advice ("A larger sample reduced ...")? Do implicit claims slip through? |
| S08 | `deploy/release_checks.py` (`routing_problems`, profile `generation_queue`/`generation_targets`); `tasks.generation_queue_ready` | `TASKS_GENERATION_QUEUE`/`TARGET_URL` remain in `ALLOWED_SETTINGS`, but values are checked against the profile. Can any flag syntax (`^DELIM^`, `--update-secrets`) bypass `routing_problems`? |
| S09 | `providers.py` (`asyncio.timeout_at` now wraps the semaphore); `jobs.py` `asyncio.timeout(ATTEMPT_SECONDS + ATTEMPT_GRACE)` | The attempt timeout also covers publication: could cancellation land mid-commit and leave a half state? (The publish is one transaction; please confirm.) |
| S10 | `assistant.py` (`reply_to`, `pending_token`, `_answer_to`, `release`, the `IntegrityError` path); `routes/assistant.py` | A late answer to an abandoned turn is still stored, linked to its question. Is that right, and does the UI then show it in a sensible order? |
| S11 | `d4c9e2a7b815` restored to its original shape (plus `lock_timeout`); forward revision `20261207_e7a1c5d9f3b2_research_generator_audit.py` (idempotent DDL) | It now runs on production and staging. Check the downgrade path (`e7a1` → `d4c9`), the legacy identity placeholder for old evidence rows, and the `DO $$` constraint block. |
| S12 | `accounts.py` (`sources` per exported document) | Does the visibility filter drop attached papers the user can no longer see, and should it? |
| S13 | `routes/discovery.py` (canonical arXiv match) | Mixed stored forms (`arXiv:` prefix, version suffix) in existing catalogue rows. |
| S14 | `routes/papers.py` `cite_paper`; `/ai/complete` and `/ai/rewrite` commit before the long await | Only these routes were changed. List any other route that still awaits a model or the citation engine inside a transaction. |
| S15 | `ProposalInputs.sample_rationale`; `_synced_inputs`; `_student_figures_only` | Clearing semantics when the method changes away from a stated method and back. |
| S16 | `pipeline.NOT_APPROVED`; `publish.publish_plan`; `approve_plan`; `GeneratorProject.tsx` (`negative`) | Plans stored before this fix with `approved: false` and no issues. |
| S17 | `section_stamps` (`unresolved`); `merge`; `write_chapter` (`returned`) | Chapters stored before this fix have no `unresolved` key; check that path. |

## 4. The floating PaperAid AI chat (new since your re-audit)

**Files:**
- `frontend/src/components/AssistantWidget.tsx`: the chat itself.
- `components/AssistantReply.tsx`: reply rendering shared with the full page.
- `components/Workspace.tsx`: mounts the chat in the signed-in shell.
- `components/Guidance.tsx`: the guide's `bottom` uses `var(--assistant-dock)`.
- `pages/Assistant.tsx`: the full page, renamed.
- Tests: `test/assistantWidget.test.tsx` (7).

**Behaviour:**
- **Where it shows:** a fixed "Ask PaperAid AI" pill on every page inside `WorkspaceShell`, except `/assistant*`. The
  editor (`/documents/:id`) is outside that shell, so the chat never appears there.
- **The panel:** a non-modal `role="dialog"` with the same API, client ids and IME guard as the full page.
- **What it stores:** the open conversation id, in `localStorage` per user id.
- **What it fetches:** nothing until the panel is opened.
- **The page guide:** while the button is visible, it sets `--assistant-dock` on `<html>`, and the guide's collapsed
  pill and open panel sit above it.

**Please check:**
- **Overlap and stacking:**
  - The button and panel are `z-40`; the phone header is `z-40`; the menu drawer and modals are `z-50`.
  - Does the chat cover controls at the bottom of any page: pagination, the generator's buttons, the library's bulk
    bar, toasts?
  - Does an open guide panel plus an open chat panel become unusable on a phone?
- **Night mode and phone width:** the panel uses `bg-white`, slate and brand classes.
- **Accessibility:**
  - It is a non-modal dialog without `aria-modal`, closed by Escape through a container `onKeyDown`.
  - Check focus order and focus return.
  - Is the chat announced twice, since the page and the panel are both live logs?
  - Does the "Close" pill's label fit?
- **State:**
  - A stored conversation id pointing to another account, or to one that was deleted (a 404 resets it).
  - Signing out and in as another user on the same browser.
  - The chat and the full page open on the same conversation at once.
- **Naming:** "PaperAid AI" (the chat) now sits beside "Ask my papers", which the help text calls the "Research
  assistant" (`lib/guides.ts`). Is that confusing, and is anything in Help or the tour now wrong?
- **Inline style on `<html>`:** if the site's Content-Security-Policy (`firebase.json`) restricts styles, could
  setting `--assistant-dock` be blocked?

## 5. Known open items (judge them, and add any we missed)

- The owner decisions before AI is switched on are unchanged: the privacy-notice wording and `POLICY_VERSION`, the
  DeepSeek account terms, the generator's own Cloud Tasks queue, and spending caps (see
  `docs/RESEARCH_GENERATOR_AUDIT_RESPONSE.md` section 3). The chat button now invites every signed-in user to try a
  feature that is off.
- **Release window:** the uptime check on `/ready` would have alerted during the release. Nobody looked at the
  monitoring afterwards.
- **No browser check of the chat:** the Chrome extension was disconnected for the chat and dock changes. They were
  verified only by tests and by inspecting the live bundle and CSS.
- **No real-model run:** nothing has been run against DeepSeek, and there are no load measurements.

## 6. How to run

```bash
# backend (from backend/)
.venv/Scripts/python.exe -m pytest -q          # or .venv/bin/python on Linux/macOS; embedded Postgres
.venv/Scripts/python.exe -m pytest -q tests/test_generator_reaudit.py tests/test_generator_audit.py
.venv/Scripts/ruff check app tests alembic && .venv/Scripts/ruff format --check app tests alembic
.venv/Scripts/python.exe -m mypy

# frontend (from frontend/)
npx tsc -b --noEmit && npx vitest run && npx vite build
```

The backend suite shares one embedded PostgreSQL database. Run one pytest process at a time; two in parallel drop
each other's database.

## 7. Report

Use the format of your last two reports and save it as
`docs/PAPERAID_V2_PAPERAID_AI_RELEASE_AUDIT.md`.
- Give each finding an ID (PA01, PA02, ...), a severity, the file and line, a concrete scenario with how you
  confirmed it, and a recommended fix.
- Separate regressions introduced since `468b184` from problems that existed before.
- Give the two verdicts from section 2.

Leave the report uncommitted. The maintainers answer it in `docs/PAPERAID_AI_RELEASE_AUDIT_RESPONSE.md` on a
`fix/**` branch.
