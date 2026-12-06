# Audit brief: research proposal generator, AI assistant and DeepSeek provider (branch `feature/research-generator`)

**For:** Codex (independent reviewer). Read `AGENTS.md` first.

**Mode: audit only.** Report findings. Do not change code, push, deploy or open pull requests. Fixes are made
afterwards by the maintainers, against your report.

**Scope:** every commit on `feature/research-generator` after `006821a` (the `main` commit that recorded the
production release of `5fe7f23`, `paperaid-api-00045-lal`), up to the commit that adds this brief. About 38 files,
6,200 lines added and 13 removed. Compare with `git diff 006821a...feature/research-generator`. The previous brief
(Silver's feedback round) is in git history at `ae4aee5:docs/AUDIT_BRIEF.md`.

**Background:** the owner asked to bring the research auto-generation engine of their earlier app, PAPER-AID
(`https://github.com/Isaac25-lgtm/PAPER-AID`, `backend/app/proposals`, its `p-*` prompts and the rulebook
`ucu-2018-v2.json`), into PaperAid Pro, **research proposals only** (Bachelor's, PGD, Master's and PhD, Chapters
One to Three). Coursework and funding proposals were deliberately left out. They also asked for an AI chatbot.
Every AI feature is to use **DeepSeek**. The key is not issued yet, so all of it is built, tested and off. The design
and the PAPER-AID → Pro mapping are in `docs/RESEARCH_GENERATOR_DESIGN.md`.

**The two questions to answer:**
1. **Production grade:** is this code fit to run in production for thousands of users across every discipline,
   once a DeepSeek key is added? Consider correctness, security, privacy, cost, reliability and maintainability.
2. **No effect on existing operations:** with the branch merged and deployed, and **with AI still off**, does
   anything that works today behave differently? This covers search, library, uploads and paper processing,
   documents and the editor, citations, exports, Deep research, Ask my papers, account export and deletion,
   releases, migrations, CI and the frontend shell. And once DeepSeek is on, does it change any existing AI
   feature's behaviour beyond the provider swap?

**Report:** use the format of `docs/PAPERAID_V2_SILVER_FEEDBACK_AUDIT.md`, saved as
`docs/PAPERAID_V2_RESEARCH_GENERATOR_AUDIT.md`. Give each finding an ID (RG01, RG02, ...), a severity, the file and
line, a concrete failing scenario (inputs and state → wrong result), the evidence (a test you ran, or code you
traced), and the fix you recommend. Give a verdict on each of the two questions. Say plainly what you checked and
found sound.

## 1. Commits in scope

| Commit | What |
|---|---|
| `32e507c` | DeepSeek provider (`DeepSeekLLM`), settings, release-check allow-list; design document |
| `6d9de09` | Generator domain: rulebook copied from PAPER-AID, level rules, sample-size calculator, plan schema, decision hashes, checks, prompts |
| `a4dfd6e` | Test fix: rulebook compared with PAPER-AID's file with line endings normalised |
| `81be8a6` | Generator backend: tables and migration, job runner with leases, Cloud Tasks dispatch, pipeline, API |
| `e3a9c6f` | Assistant backend: conversations that cite only the person's own library |
| `72aab69` | Frontend (Generator, GeneratorProject and Assistant pages, routes, sidebar) and docs |
| latest | This brief |

Nothing is deployed. The branch has not been through CI yet. The schema adds revision `d4c9e2a7b815` on top of
`b3d7e1a9c4f2` (expand only).

## 2. What was added

### 2.1 DeepSeek provider (`backend/app/services/ai/providers.py`, `app/config.py`)
- `AIProvider` gains `"deepseek"`. New settings: `DEEPSEEK_API_KEY`, `AI_REASONING_MODEL`, `DEEPSEEK_THINKING`
  (default true) and `RATE_LIMIT_GENERATION_PER_HOUR` (default 20).
- `DeepSeekLLM` posts to `https://api.deepseek.com/chat/completions` over httpx (`_post_json`, which gained a
  `seconds` parameter whose default of 120 is unchanged), with a 600 s timeout.
  - Thinking mode is enabled with `reasoning_effort`.
  - JSON mode is `response_format: json_object`. DeepSeek has no strict schema, so the schema goes in the system
    prompt, the answer is validated with Pydantic, and a blank or invalid answer is retried once, then raises
    `AIOutputInvalid`.
  - Finish reasons map to errors: `length` → `AIOutputInvalid`, `content_filter` → `AIRefused`,
    `insufficient_system_resource` → `UpstreamError`.
- `get_reasoning_llm(feature)` uses `AI_REASONING_MODEL` for planning and review when it is set.
- `deploy/release_checks.py`: the new settings are allow-listed, and `DEEPSEEK_API_KEY` must come from Secret
  Manager.
- API facts were checked against api-docs.deepseek.com in December 2026 (models `deepseek-flash` and
  `deepseek-v4-pro`, the `thinking` parameter, `reasoning_content`). Please verify them independently.

### 2.2 Generator domain (`backend/app/services/generator/`)
- `rulebooks/ucu-2018-v2.json`: copied **byte for byte** from PAPER-AID (with line endings normalised, sha256
  `e7f7203b…42c1`; a test enforces this).
- `sampling.py`: PAPER-AID's calculator ported verbatim (Yamane, Cochran, Krejcie–Morgan, census, saturation,
  author-stated).
- `models.py`: `ProposalInputs`, `TitlePage`, `ProposalPlan`, `SampleSize`, `SectionPlan` and related types.
- `rulebook.py`: level rules (objective ranges; page bands at 250 words a page; chapter shares 0.35 / 0.40 / 0.25),
  `plan_problems`, `plan_advice`, `chapter_blockers`.
- `decisions.py`: hashes of plan decisions, stamped on each written section, so sections affected by a later plan
  edit are reported as "needs review".
- `checks.py`: code checks on drafted sections:
  - unknown or narrative citation tokens;
  - figures without a source, and their units;
  - future tense in a proposal;
  - absolute research-gap claims;
  - typed citations, which are stripped.
- `prompts.py`: PAPER-AID's prompts, adapted.

### 2.3 Pipeline and jobs
- `pipeline.py`, about 740 lines:
  - **`gather_evidence`:** federated search; a passage is kept only if it appears in the abstract and the work has a
    DOI, PMID or arXiv ID; `upsert_public_paper`.
  - **`make_plan`:** draft → critique → finalise, then review and repair (at most 2 rounds).
  - **`write_chapter`:** briefs → draft → review and fix (`REVIEW_REPAIRS = 2`), with a `request` mode for
    revisions.
  - **`assemble`:** evidence tokens become `DocumentCitation` rows and citation nodes; objectives and questions are
    placed word for word from the plan; `save_document` runs with a checkpoint, so a rewrite keeps the previous
    version in the document's history.
- `jobs.py`:
  - `run_generation(job_id)` → `done`, `retry` or `skipped`, with `MAX_ATTEMPTS = 3`, a 35-minute lease and a
    fencing token (`_claim`, `_still_ours`).
  - Each stage updates `stage` and renews the lease.
- `app/services/tasks.py`:
  - `enqueue_job` was refactored onto a shared `_dispatch`; its path, task name `job-{id}`, deadline 900 s and
    runner are meant to be unchanged.
  - New `enqueue_generation` dispatches to `/internal/tasks/run-generation` (`gen-{id}`, deadline 1800 s).
- `app/api/routes/admin.py`: `POST /internal/tasks/run-generation`, verified with OIDC like `run-job`. It returns
  503 for a retry.

### 2.4 Storage (`app/db/models.py`, migration `20261206_d4c9e2a7b815_research_generator.py`)
- `ResearchProject`, `GenerationJob` (unique partial index `uq_generation_jobs_active_project`: one active step per
  project), `GenerationEvidence`, `AssistantConversation` and `AssistantMessage`.
- They cascade on user deletion. Chapter documents are ordinary `Document` rows and stay when a proposal is deleted.
- `app/services/accounts.py`: the account export adds `proposals/{id}.json` and `assistant/{id}.json`.

### 2.5 API
- `/api/v1/generator`, in `routes/generator.py`:
  - `GET /status`;
  - projects: create, list, get, delete;
  - `PUT /plan` (optimistic `base_version`) and `POST /plan/approve` (refused while `plan_problems` is not empty);
  - `POST /sample-size` (no AI);
  - `POST /projects/{id}/jobs` (202) and `GET /jobs/{id}`.
  - Writing steps need the AI provider and the AI cohort: 503 `AI_NOT_CONFIGURED`, or 403
    `AI_NOT_ENABLED_FOR_ACCOUNT`.
- `/api/v1/assistant`, in `routes/assistant.py` and `services/assistant.py`:
  - status, conversation CRUD, and `POST /conversations/{id}/messages`;
  - evidence is the person's library papers ranked with `ts_rank_cd` (at most 6, abstracts only);
  - `clean_answer` keeps only markers for evidence that was given and removes typed citations;
  - the user's message is stored before the model call.
- `app/main.py` includes both routers.

### 2.6 Frontend
- `src/lib/generator.ts` (types), `pages/Generator.tsx`, `pages/GeneratorProject.tsx` (polls every 4 s while a step
  is active) and `pages/Assistant.tsx`.
- `App.tsx` (lazy routes and `FIRST_SCREEN` patterns) and `components/Workspace.tsx` (Research → Proposal
  generator; Assistant).

## 3. Please check (at the real entry points, not only through the tests)

### 3.1 Non-interference (question 2)
- **Shared code touched:**
  - `config.py`, `providers.py` (`_post_json` signature), `tasks.py` (the `_dispatch` refactor), `main.py`,
    `db/models.py`, `accounts.py` (export), `release_checks.py`;
  - `tests/conftest.py` (`TABLES`), `pyproject.toml` (mypy files and ruff per-file ignores);
  - `App.tsx`, `Workspace.tsx`.
  - Prove that existing paper jobs, existing AI features with Anthropic, OpenAI or Gemini, account export and
    deletion, and releases behave exactly as before.
- **Migration:** is `d4c9e2a7b815` safe while the previous revision (`00045-lal`) is still serving, which is the
  expand-then-deploy order? Does it run cleanly on Neon or Postgres 16, and is the downgrade correct? Check locks
  and the cost of the new indexes.
- **Shared limits:**
  - the generator shares the Cloud Tasks queue with paper processing;
  - a chapter step can run for up to 30 minutes and hold a worker;
  - the assistant uses the existing `rate_limit_ai_per_min` key `ai:{user.id}`, shared with every existing AI
    feature (Ask my papers, Deep research, writing tools).
  - Can generator load starve uploads and paper processing, or exhaust the DB pool or Cloud Run concurrency?
- **Frontend shell:** new routes and `FIRST_SCREEN` patterns; any side effect on public pages, the bundle or
  existing tests.

### 3.2 Job runner and pipeline correctness
- **Lease (35 min) versus Cloud Tasks' 1800 s deadline versus the Cloud Run request timeout.** The Cloud Run
  timeout is not yet raised; the default is shorter. What happens to a chapter cut off mid-way? Duplicated
  documents or citations, a lost fencing token, retries that bill the model again?
- **Idempotency** of `assemble` and of `GenerationEvidence` under redelivery, and two concurrent deliveries of the
  same task.
- **Revising a chapter while the student is editing it in the editor:** does `save_document` with the base version
  protect their edits, or can a revision overwrite unsaved or recent work? What does the student see?
- **The stale-queued sweep** (40 min) and the `STEP_RUNNING` conflict: can a project stay blocked for good?
- **The student's figures:** confirm the model can never introduce a population size, a sample size or a
  statistic of its own. Check the plan edit path in `edit_plan` and `_student_figures_only`.
- **Fidelity to PAPER-AID:** clone the PAPER-AID repository and compare it with `rulebook.py`, `sampling.py`,
  `checks.py` and `prompts.py`. Are the owner's rules (objective counts per level, page bands, word-for-word
  objectives, tense, citation rules) faithfully carried over? Report anything lost or changed in meaning.

### 3.3 Security and privacy
- **Ownership:** every project, job, conversation and created document is checked against its owner. Look for any
  ID that is reachable across accounts (job ID with another project's ID, document IDs in `sections`).
- **Prompt injection** through abstracts, the student's notes and topic, revision requests and chat messages.
  Could any of these make the pipeline call tools, leak another person's data, or skip the checks?
- **Title page:** confirm that student name, registration number, supervisor and institution never reach a prompt
  or log.
- **The assistant's evidence query:** library papers only, with
  `or_(Paper.owner_id.is_(None), Paper.owner_id == user.id)`. Can a private paper of someone else ever be included?
- **Shared catalog rule** (`AGENTS.md`): `upsert_public_paper` from the generator's search must store registry
  metadata only.
- **DeepSeek:** the key appears only in the `Authorization` header and never in logs or errors. Reasoning text
  (`reasoning_content`) is never stored or shown.
- **Privacy notice:** `frontend/src/pages/Static.tsx` still describes only the earlier AI disclosures. Judge what
  must change before activation; this is recorded in `docs/DEPLOYMENT.md`, "Turning on DeepSeek".
- **Account export and deletion:** complete for the new tables? Evidence rows and messages included or removed?

### 3.4 Cost and limits (with a key)
- Count the worst-case model calls and tokens for one plan, one chapter and one revision, including retries, review
  rounds and up to 3 job attempts. Count external search calls per plan.
- Is `RATE_LIMIT_GENERATION_PER_HOUR = 20` per person a sufficient bound? Is there any path that bills without a
  rate-limit check (redeliveries, attempts)?
- Assistant: history of 12 turns plus 6 abstracts of up to 1,500 characters each, `max_tokens = 4000`. Is that
  bounded?

### 3.5 DeepSeek provider
- **Timeouts:** 600 s per call. Is that right with a 1800 s task deadline and several calls per chapter?
- **Errors:** mapping of HTTP 400, 401, 402 (insufficient balance), 422, 429 and 5xx through `_post_json`. Is a
  402 shown to users sensibly, and do 429 or 5xx retry sensibly?
- **Blank content** in JSON mode, `finish_reason` handling, and validation of the `choices` structure.
- **One `httpx.AsyncClient` per call:** acceptable, or should it be pooled?

### 3.6 Frontend
- **Plan editor:** fields not shown in the form are preserved; `base_version` conflicts surface clearly.
- **`SampleSection`:** resets from the plan on `plan_version` changes (`useEffect` with `initial()`); any lost edit
  or stale state?
- **Polling:** stops when no step is active; no leak after navigating away; a finished job refreshes the chapters.
- **Assistant:**
  - a new conversation is created on first send, then navigated to;
  - a failure still shows the stored question;
  - `ReplyText` renders through React (no `dangerouslySetInnerHTML`);
  - markers without a citation are dropped.
- **Accessibility:** labels, focus, `aria-live`, and keyboard use (Enter sends, Shift+Enter adds a new line).

### 3.7 Code integrity
Run every suite and the build yourself. Then flag the following:
- duplicated logic;
- business logic in route handlers (e.g. `start_job`, `edit_plan`);
- long functions doing several jobs (`pipeline.py` especially);
- hidden coupling, such as the pipeline depending on `documents.save_document` and the citation services;
- dead code.

For each, say whether it is a real risk and what the simplest clean structure would be.

## 4. Known open items (please judge, and add any we missed)

1. **Cloud Run request timeout:** it must be at least 1800 s for generation tasks and is not yet set
   (`docs/DEPLOYMENT.md`). It is a one-time `gcloud` setting outside `release.sh`'s allow-list.
2. **Privacy notice:** not yet updated for DeepSeek and the new data flows; see 3.3.
3. **Discipline neutrality** (`AGENTS.md`, "Every discipline"; the product targets all disciplines in five
   regions):
   - the rulebook is PAPER-AID's `ucu-2018-v2`, labelled "Standard research guide";
   - placeholders in the new pages (`Generator.tsx`, `GeneratorProject.tsx`) are health-flavoured (e.g. "Malaria
     vaccine uptake"); the prompts themselves are not, but check their wording for one discipline's conventions;
   - the evidence search uses `default_providers("all")`.
   - Are these acceptable defaults for a social sciences, engineering, law or humanities student?
4. **Generator evidence** comes from registry abstracts the generator finds itself, not from the student's own
   library. This is deferred by design.
5. **Deferred by design:** institution-specific guide profiles, concept notes, and one combined export of the whole
   proposal.
6. **`pipeline.py` size:** about 740 lines, with 28 functions.
7. **Real-model behaviour has not been tested.** All tests use fake models. DeepSeek's JSON-mode reliability, and
   whether a chapter fits the time and token limits, are unproven until a key exists.

## 5. Verified so far (on the maintainer's Windows machine, 6 December 2026)

- **Backend:**
  - `pytest`: 434 passed, 7 deselected (the opt-in `live` tests);
  - new suites: `test_deepseek.py` (9), `test_generator_domain.py` (11), `test_generator_api.py` (5) and
    `test_assistant.py` (2);
  - ruff and format clean; mypy clean.
- **Frontend:** `vitest` 214 passed, 27 files, including the new `generator.test.tsx` (10); `tsc -b` and
  `vite build` clean.
- **Diff review:** every changed line in existing files is additive, apart from the `_dispatch` refactor and the
  `_post_json` timeout parameter, both meant to keep existing behaviour.
- **Not done:** CI, staging, the browser, and real DeepSeek calls.

## 6. How to run

```bash
git checkout feature/research-generator
# backend (from backend/)
.venv/bin/python -m pytest -q
.venv/bin/ruff check app tests alembic scripts && .venv/bin/ruff format --check app tests alembic scripts
.venv/bin/python -m mypy
.venv/bin/alembic upgrade head && .venv/bin/alembic downgrade -1   # against a local database only
# frontend (from frontend/)
npx tsc -b --noEmit && npx vitest run && npx vite build
```

**Rules:**
- Audit only: no code changes, commits, pushes, deployments or pull requests.
- Do not run anything against production or staging (Cloud Run, Firebase `paperaid` or `paperaid-staging`, Neon,
  Secret Manager).
- Tests use local or embedded databases only.
- Make no real calls to DeepSeek or any other AI provider.
- No secrets in the repo or in your report.

## 7. After the audit

The maintainers fix the findings on a branch `fix/research-generator-audit`, with a regression test for each one,
and answer them in `docs/RESEARCH_GENERATOR_AUDIT_RESPONSE.md`. Then comes CI, a staging release, and a browser
check. Production comes only with the owner's approval, and DeepSeek is switched on only after the privacy notice
and Cloud Run timeout items are done.
