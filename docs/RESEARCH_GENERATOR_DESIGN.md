# Research proposal generator and AI assistant: design

**Status:** infrastructure, December 2026. AI runs on **DeepSeek** for every feature (owner decision). Keys come
later; until then every AI step reports `AI_NOT_CONFIGURED`, never a stand-in result.

**Scope (owner):** research only (Bachelor's, Postgraduate Diploma, Master's and PhD proposals: Chapters One to
Three), plus an AI assistant (chatbot). **Out of scope:** coursework and funding proposals (PAPER-AID's `works`
engine). Concept notes and institution-guide profiles are deferred.

## 1. What PAPER-AID's generator is (read from github.com/Isaac25-lgtm/PAPER-AID)

`backend/app/proposals/` (about 8,000 lines) and its `p-*` prompts. Its stages run in order:

| Stage | What happens | Kept rules |
|---|---|---|
| Research | Topics ("needs") per chapter → scholarly index (OpenAlex) and web → **evidence items**: a statement, the source's own words and registered source details, each with id `E1a2b3c` | A source is evidence only if it was read; a gap is never "no study exists" |
| Plan | Lead drafts → writer critiques → lead finalises (`negotiate`); then review → targeted repair, at most 2 rounds | The plan is the single research logic: title, problem, general and specific objectives, primary question, questions or null/alternative hypotheses, design, area, population, sampling, sample size, variables, objective-to-method alignment, theory, scope, timeline, research gap |
| Student approval | The student edits and approves the plan; nothing is drafted from an unapproved plan | Decisions have ids and hashes (`O2` = 2nd objective); a changed decision marks the sections written from it |
| Briefs | Per section: points to make and evidence to use | Only evidence ids that exist |
| Draft | The writer writes each section to its word target | Cites only by token `⟦E…⟧` / `⟦E…|n⟧`; never types a citation; future tense for the planned study |
| Audit | Review → repair rounds; code checks win over model judgement | Untraceable citations and figures removed; objectives and questions placed word for word by code |
| Export | Word document with title page, chapters, references | APA 6/7 rendered by code from registered details |
| Revise | "Ask for changes": the student's own words → targeted section revision; supervisor comments mapped to sections | Only the targeted sections change; the rest is kept |

**Rulebook** (`rulebooks/ucu-2018-v2.json`, data, versioned, never edited once released):
- page bands per level: Bachelor's 10–20, PGD 15–30, Master's 15–30, PhD 25–45, at 250 words a page;
- chapters and sections with word shares (Chapter One 35%, Two 40%, Three 25%); the empirical review gets one
  sub-section per specific objective; some Chapter Three sections are skipped for qualitative or non-empirical
  studies;
- objectives 2–5 (handbook), with the owner's rule: Bachelor's, PGD and Master's get three, four only on request;
- a primary research question, and null/alternative hypothesis pairs;
- rules: future tense, three chapters, a reference list, a work plan, ethics approval, and a doctoral
  original-contribution statement.

**Sample size** (`sampling.py`): Yamane, Cochran (with finite-population correction), Krejcie & Morgan, census,
saturation and a stated number. All of it is code, from the student's own figures only; a model never supplies
a population size.

## 2. How it maps onto PaperAid Pro

| PAPER-AID | PaperAid Pro (reused or new) |
|---|---|
| Firestore projects, Cloud Storage artifacts | **New** Postgres tables `research_projects`, `generation_jobs`, `generation_evidence` (Alembic migration) |
| Cloud Tasks stage-per-task with leases | **Reused** `services/tasks.py` dispatch; a generation job has its own lease and fencing token, like `processing_jobs` |
| OpenAlex + Gemini web research | **Reused** federated scholarly search (`services/scholarly`) and the person's **library papers and passages**; web search stays off |
| Evidence token `⟦E…⟧` → APA by code | **Kept** as the writer's contract. On assembly each token becomes a **real citation** in a Pro document (`Citation` → `Paper`), so the existing 18-style citeproc engine, reference list, editor and Word/PDF export all apply |
| Word export from the pipeline | **Reused**: the generated proposal *is* a Pro document, editable in the editor and exported as before |
| Gemini/Claude/GPT roles | **DeepSeek** through `services/ai/providers.py`: `deepseek-flash` for drafting, `deepseek-v4-pro` (optional `AI_REASONING_MODEL`) for planning and review |
| Credits and pricing | **Not ported** (Pro has no billing); the AI cohort gate (`AIUser`) and rate limits apply |
| Grounding | PAPER-AID's token, figure and tense checks join Pro's grounding rules (`AGENTS.md`: never fabricate) |

## 3. DeepSeek (checked against api-docs.deepseek.com, December 2026)

- `POST https://api.deepseek.com/chat/completions`, `Authorization: Bearer <DEEPSEEK_API_KEY>`, OpenAI format.
- Models: `deepseek-flash` (V4.1 Flash) and `deepseek-v4-pro`. Context 1M tokens; output up to 384K.
- Thinking is **on by default**: `thinking: {"type": "enabled"|"disabled"}`, with `reasoning_effort`
  low/high/max. The reasoning arrives in `reasoning_content` and is never shown or stored.
- JSON: `response_format: {"type": "json_object"}`, with no strict schema. The prompt must say "json" and give
  the shape, and content can come back blank. So Pro sends the JSON schema in the system prompt, validates every
  answer with Pydantic, and retries once on a blank or invalid answer; otherwise it raises `AIOutputInvalid`.
- Embeddings: DeepSeek has none. Passage search stays keyword-based (and SF01's cohort rule stands).

## 4. AI assistant (chatbot)

A conversation panel available across the workspace, behind the same AI gate.
- It answers questions about research and writing, and about the person's own project, library and documents.
- Its factual claims about the literature are grounded: it cites only papers in the person's library or
  results it searched, through Pro's grounding checks. When it has no evidence it says so, and it invents no
  references.
- Conversations are saved per user and removed with the account. They are not sent anywhere but DeepSeek.

## 5. Build order

1. DeepSeek provider and settings. Release checks accept the new secret.
2. Generator domain: rulebook data, level rules, sample-size calculator, plan schema, decision hashes. Pure code,
   fully tested.
3. Persistence and jobs: tables, migration, a job runner with leases, Cloud Tasks dispatch.
4. Pipeline: research → plan → briefs → draft → review/repair → assemble into a Pro document. Prompts are ported
   and adapted; every stage is tested with a fake model.
5. API and frontend: start a proposal, review/edit/approve the plan, generate chapters, open them in the editor,
   ask for changes.
6. AI assistant: API and panel.

Each step keeps the existing suites green, adds its own tests, and changes nothing outside its area.

## 6. Status (6 December 2026, branch `feature/research-generator`)

**Audit (Codex, 6 December 2026).** 25 findings, all answered on `fix/research-generator-audit`: see
[RESEARCH_GENERATOR_AUDIT_RESPONSE.md](RESEARCH_GENERATOR_AUDIT_RESPONSE.md). Both features are now off by default
(`GENERATOR_ENABLED`, `ASSISTANT_ENABLED`), separately from the provider key.

All six steps are built and tested; nothing is deployed. Without a DeepSeek key, every writing step and the
assistant answer 503 `AI_NOT_CONFIGURED` and the pages say "AI is not connected yet". Proposals, editing and
approving a plan, and the sample-size calculator work without AI.

- Pages: Research → **Proposal generator** (`/generator`, `/generator/:id`) and **Assistant** (`/assistant`), a
  full page rather than a side panel, with conversations listed beside the chat. The assistant cites only papers
  in the person's library; each marker links to the paper.
- Switching on: `docs/DEPLOYMENT.md`, "Turning on DeepSeek" (privacy notice first, Cloud Run timeout ≥ 1800 s,
  spending cap, pilot cohort).
- Deferred: institution-specific guide profiles, concept notes, one combined export of the whole proposal, and the
  person's own library papers as generator evidence (today the generator reads registry abstracts it finds itself).
