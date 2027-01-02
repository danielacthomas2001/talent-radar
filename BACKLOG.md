# Talent Radar: Backlog (Epics & Stories)

Companion to `PROJECT_PLAN.md`. Each story is sized so a coding model (e.g. Sonnet) can finish it reliably in one session: it touches a few files, has clear inputs and outputs, and comes with its own tests.

---

## Current order

**This table decides what to build next.** Epic and story numbers are only names. Reordered on 2026-12-29 to bring tracking, resume drafting and review forward: there are already more good matches than applications, so finding more jobs can wait. Changed on 2027-01-01: the first part of company discovery moves up to right after S14.5, because most `apply` matches are at large startups and I want more small New York ones (2–50 people).

| Step | Stories | Points | Result | Status |
|---|---|---|---|---|
| 0. Foundation | E0, E1, E2, E3, E5, S6.1, S6.2 | 52 | Jobs are collected, scored and sent as a digest | Done |
| 1. Track | S6.3 → S9.3 | 2 | Shortlist jobs and record applications | Done |
| 2. Automate | S6.4 → S6.6 → S6.5 | 4 | Fresh jobs and a digest every morning | **Next** |
| 3. Jobs page | S14.0 | 3 | Shortlist and mark jobs applied with buttons, not commands | Done |
| 4. Draft | S8.1 → S8.2 → S8.3 → S8.4 → S8.5 → S8.8 → S14.5 | 18 | Generate and download a fact-checked resume from the jobs page | Done |
| 5. Find small startups | S16.1 → S16.2 → S16.3 → S16.7 → S16.6 | 11 | Small New York startups from the YC directory on the watchlist | **S16.7 next** |
| 6. Compare | S8.9 → S8.10 | 4 | Add a pasted job; compare tailored resumes with my chat resumes | |
| 7. Review | S9.1 → S9.2 → S9.4 → S8.11 | 9 | Compare, edit, reject and revise drafts on the jobs page; safety tests | |
| 8. Measure | S8.6 → S8.7, then E7 | 9 | How reliable the fact checks and fit scores are | |
| 9. Find more | S16.4 → S16.5 → S12.1 → S12.2 → E4 | 14 | Hot/cold polling, more companies, alert emails, Hacker News | |
| 10. Ship v1 | E10 | 5 | Stats, docs and portfolio write-up | |
| Later | E11, S12.3–S12.4, E13, S14.4, E15 | 21 | v2 and v3 | |

- Don't use tailored resumes before S8.4 and S8.5 are done. They catch invented claims. Until E9 is built, also read every draft against its sources before using it.
- Until E7, the fit cutoffs rest on 30 labeled jobs, so treat scores as a guide.
- Resumes are made only when I ask for one, from the jobs page (decided 2026-12-31). This replaced the terminal review and stories S14.1–S14.3, whose work is now in S14.5 and S9.2.
- When a story is finished, update its step's status here.

---

## How to use this backlog

**One story per session.** Start a fresh agent session for each story and paste:

```
Read AGENTS.md, PROJECT_PLAN.md (especially "Hard rules") and BACKLOG.md.
Implement story <ID> only. Do not start other stories.
Follow its scope, stay within "Out of scope", and make every acceptance criterion pass.
Do not weaken or delete existing tests. If anything in the spec is ambiguous, stop and ask.
When done: run `make lint` and `make test`, then summarize what changed, any assumptions, and how to verify it manually.
```

`AGENTS.md` holds the rules every session follows. Cursor and Claude Code load it automatically, but the prompt names it anyway so it's never missed.

**Then you:** review the changes, run the manual check, tick the acceptance criteria, and commit with the story ID (e.g. `S2.2: Greenhouse adapter`).

### Sizing (points)
| Points | Meaning |
|---|---|
| 1 | Small, one or two files, under an hour of agent work |
| 2 | A focused feature with tests |
| 3 | The largest size a model should take in one go. Anything bigger is split. |

### Owners
- **Agent**: written by the coding model.
- **Daniel**: needs you (decisions, accounts, labeling, your real experience). The agent can't do these for you.

### Definition of Done (applies to every story)
- [ ] All acceptance criteria pass
- [ ] `ruff check` and `ruff format --check` pass
- [ ] `pytest` passes, including `db` tests against the local Docker database; new logic has unit tests; **no real LLM or network calls in unit tests**
- [ ] No existing test was weakened, skipped or deleted to make new code pass
- [ ] Only approved dependencies (PROJECT_PLAN.md Hard rule 7), unless I agreed to a new one
- [ ] No secrets in code; any new setting is added to `.env.example`
- [ ] Hard rules respected (no auto-submit/send, no LinkedIn scraping, no invented facts)
- [ ] README or docs updated if a command or setup step changed

---

## Overview

| Epic | Name | Phase | Points |
|---|---|---|---|
| E0 | Foundation & tooling | v1 | 8 |
| E1 | Data model | v1 | 6 |
| E2 | Job ingestion (ATS boards) | v1 | 17 |
| E3 | LLM foundation | v1 | 8 |
| E4 | Hacker News "Who's Hiring" | v1 | 5 |
| E5 | Profile, filters & fit scoring | v1 | 9 |
| E6 | Digest, shortlisting & scheduling | v1 | 9 |
| E7 | Fit evaluation | v1 | 5 |
| E16 | Company discovery (grow the watchlist) | v1 | 15 |
| E8 | Tailored resume & fabrication verifier | v1 | 25 |
| E9 | Approval queue | v1 | 8 |
| E10 | Ship v1: stats, docs, portfolio | v1 | 5 |
| E11 | Embedding-based duplicate detection | v2 | 6 |
| E12 | Gmail (read-only) & follow-up tracking | v1→v2 | 10 |
| E13 | Outreach drafts | v2 | 5 |
| E14 | Web UI: jobs page, resume generation, stats | v1 (S14.0, S14.5), v2 | 7 |
| E15 | MCP server | v3 (optional) | 4 |

The build order is in [Current order](#current-order) at the top of this file, not the order of the epics below.

---

# Phase v1

## E0: Foundation & tooling
**Goal:** A clean, runnable project skeleton so every later story has a consistent place to put code, tests and config.

### S0.1: Repo scaffold & tooling · 2 pts · Agent
**What this is:** The empty project structure plus the tools that keep code tidy (formatter, linter, test runner).
**Scope**
- Create the folder layout from PROJECT_PLAN.md §11 (empty `__init__.py` files where needed).
- `pyproject.toml` (Python 3.12, `uv`), dev dependencies: pytest, ruff.
- `.gitignore`: `.env`, `output/`, `__pycache__`, `.venv`, the dev HTTP cache directory, and the personal-data files from Hard rule 8 (`profile/experience_bank.yaml`, `profile/base_resume.yaml`, `evals/labels.csv`).
- `.env.example`, stub `README.md`. `AGENTS.md` already exists; keep it.
- `Makefile` (or `justfile`) with `install`, `lint`, `format`, `test`.
- Register pytest markers `db` and `live`; `live` tests are skipped unless `--run-live` is passed.
**Acceptance criteria**
- [ ] `make install && make lint && make test` succeed on a fresh clone
- [ ] Includes one passing placeholder test
- [ ] Folder structure matches the plan (all Python under `src/talent_radar/`)
- [ ] `git check-ignore profile/experience_bank.yaml` confirms the real profile is ignored
**Out of scope:** Database, CLI commands, any business logic.

### S0.2: Settings & config loading · 2 pts · Agent · depends on S0.1
**What this is:** One place where the app reads its settings (API keys, database URL, notification settings) and the company watchlist.
**Scope**
- `src/talent_radar/config.py` using `pydantic-settings`, reading `.env`. (Not `config/settings.py`: Python outside the package can't be imported cleanly once installed.)
- Fields:
  - `DATABASE_URL`, `TEST_DATABASE_URL`
  - `PROJECT_ROOT` (default: the directory containing `pyproject.toml`), plus derived paths for `config/`, `profile/`, `prompts/`, `output/`, `evals/`
  - `PROFILE_PATH` (default `profile/experience_bank.yaml`)
  - `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL_DEFAULT`, and per-stage overrides `LLM_MODEL_EXTRACT`, `LLM_MODEL_ASSESS`, `LLM_MODEL_TAILOR`, `LLM_MODEL_VERIFY` (each falls back to the default); optional `LLM_VERIFY_PROVIDER` / `LLM_VERIFY_API_KEY`
  - `EMBEDDING_MODEL`, `MAX_DAILY_COST_USD`
  - `DIGEST_CHANNEL` (email|webhook|both), `DIGEST_TO`, `SMTP_*`, `WEBHOOK_URL`, `DIGEST_TOP_N`
  - Discovery knobs arrive in E16 (`HOT_MATCH_DAYS`, `HOT_PRIORITY_MIN`); leave them out of S0.2 unless already needed.
- `config/companies.yaml` loader with a Pydantic schema: `name`, `ats_type` (greenhouse|lever|ashby), `ats_slug`, `careers_url`, `notes` (optional), `priority` (optional int). This file is the **seed / pinned** watchlist; the DB is the runtime source of truth after import (see E16).
- Include 2 example companies in the YAML.
**Acceptance criteria**
- [ ] Missing required settings raise a clear error naming the missing variable
- [ ] Data paths resolve correctly when commands run from a subdirectory
- [ ] A stage model that isn't set falls back to `LLM_MODEL_DEFAULT` (tested)
- [ ] Invalid `ats_type` in YAML raises a validation error with the company name
- [ ] Tests cover valid and invalid config
**Out of scope:** Using these settings anywhere yet.

### S0.3: Database in Docker + SQLAlchemy + Alembic · 2 pts · Agent · depends on S0.2
**What this is:** A local PostgreSQL database (with the pgvector extension for embeddings later) and the plumbing to talk to it and change its structure safely over time.
**Scope**
- `docker-compose.yml` with a `pgvector/pgvector` Postgres image, a named volume, and a healthcheck.
- `db/session.py`: engine and session factory (SQLAlchemy 2.x style).
- Alembic initialized, with the first migration enabling `CREATE EXTENSION IF NOT EXISTS vector`.
- A separate test database (`TEST_DATABASE_URL`), migrated once per test session.
- A `db_session` pytest fixture that wraps each test in a transaction and rolls it back, so tests never see each other's data.
- `make db-up`, `make db-migrate`.
**Acceptance criteria**
- [ ] `make db-up && make db-migrate` works from scratch
- [ ] A test (marked `@pytest.mark.db`) connects and confirms the `vector` extension exists
- [ ] Two tests that insert the same row both pass (proves rollback isolation)
- [ ] README documents the setup steps
**Out of scope:** Application tables (E1).

### S0.4: CLI skeleton & logging · 1 pt · Agent · depends on S0.2
**What this is:** The `talent-radar` command you'll run in the terminal, with placeholder subcommands, plus consistent structured logs.
**Scope**
- `cli.py` with Typer: stub commands `ingest`, `score`, `digest`, `run`, `shortlist`, `tailor`, `review`, `mark-applied`, `label`, `eval`, `stats` (each prints "not implemented").
- Structured JSON logging setup (stdlib logging or `structlog`) with a `--verbose` flag.
- Console entry point `talent-radar` in `pyproject.toml`.
**Acceptance criteria**
- [ ] `talent-radar --help` lists all commands
- [ ] Log lines are JSON with timestamp, level, message, and a `stage` field when provided
**Out of scope:** Real command logic.

### S0.5: CI pipeline · 1 pt · Agent · depends on S0.3
**What this is:** GitHub runs lint and tests automatically on every push, which also signals quality to anyone viewing the repo.
**Scope:** GitHub Actions workflow: a `pgvector/pgvector` Postgres service container, install with uv, `ruff check`, `ruff format --check`, run migrations, `pytest -m "not live"`.
**Acceptance criteria**
- [ ] Workflow passes on main
- [ ] DB tests run in CI; live tests are skipped
**Out of scope:** Deployments.

---

## E1: Data model
**Goal:** Database tables for everything the system tracks, with safe rules for how a job moves through its statuses.

### S1.1: Companies & jobs tables · 2 pts · Agent · depends on S0.3
**What this is:** Tables to store the companies you watch and the jobs found.
**Scope**
- SQLAlchemy models + Alembic migration for `companies` and `jobs` (fields from PROJECT_PLAN.md §6, including nullable `company_id`, `company_name`, `last_seen_at`, `is_active`, `dedupe_key`, `description_hash`, `status_reason`, and company fields `pinned`, `discovered_via`, `priority`, `last_matched_at`, `last_polled_at`, `poll_tier`). **No `embedding` column yet**; it's added in S11.1.
- Unique constraint on (`source`, `source_job_id`); unique on `companies.ats_type` + `ats_slug`; index on `dedupe_key`, `status`, `first_seen_at`, `companies.poll_tier`, `companies.priority`.
- `status` and `remote_type` as `VARCHAR` + `CHECK` (see §6 conventions), with Python `StrEnum`s covering exactly the §4 statuses and the four `remote_type` values.
**Acceptance criteria**
- [ ] Migration applies and rolls back cleanly
- [ ] DB test inserts a company and a job and reads them back
- [ ] Inserting a duplicate (`source`, `source_job_id`) fails
**Out of scope:** Other tables.

### S1.2: Remaining tables · 2 pts · Agent · depends on S1.1
**What this is:** Tables for scores, drafts, applications, run history, LLM call logs and your labels.
**Scope**
- Models + migration: `assessments`, `drafts`, `applications`, `runs`, `labels`, `llm_calls`, with the fields in PROJECT_PLAN.md §6 (e.g. `drafts.overrides`, `labels.split`, `llm_calls.cached_tokens`).
- JSON columns use `JSONB`.
**Acceptance criteria**
- [ ] Migration applies and rolls back cleanly
- [ ] Foreign keys and cascade behavior documented in model docstrings
- [ ] DB test creates one row in each table
**Out of scope:** Business logic.

### S1.3: Job repository & status rules · 2 pts · Agent · depends on S1.2
**What this is:** Helper functions for saving and updating jobs, including rules that stop a job from jumping to a status that makes no sense (e.g. straight from `new` to `applied`).
**Scope**
- `db/repository.py`: `upsert_job()`, `get_jobs_by_status()`, `transition_status(job, new_status, reason=None)` that enforces allowed transitions and raises `InvalidTransition` otherwise. `reason` is stored in `status_reason`.
- Allowed transitions defined in one dict that copies the PROJECT_PLAN.md §4 table exactly (don't add or remove any).
**Acceptance criteria**
- [ ] Unit tests cover every allowed transition and several disallowed ones (e.g. `new → applied`, `closed → scored`, anything out of `duplicate` except `→ new`)
- [ ] `upsert_job` updates the existing row for the same (`source`, `source_job_id`) instead of duplicating
**Out of scope:** Fuzzy duplicate detection (E11).

---

## E2: Job ingestion (ATS boards)
**Goal:** Reliably pull real job postings from companies' public job boards into the database.

### S2.1: Source adapter interface & HTTP client · 2 pts · Agent · depends on S1.3
**What this is:** A shared template every job source follows, plus a careful HTTP client that retries, caches, and doesn't hammer anyone's servers.
**Scope**
- `sources/base.py`: `RawJob` and `JobPosting` Pydantic models; `SourceAdapter` protocol (`name`, `fetch()`, `normalize()`).
- `sources/http.py`: `httpx` client with timeout, retry with backoff on 429/5xx, a polite User-Agent, a minimum delay between requests to the same host, and an optional on-disk cache for development.
- Helpers: HTML-to-text cleaning for descriptions, location normalization (e.g. detecting "Remote", "New York").
**Acceptance criteria**
- [ ] Retry and backoff tested with a mocked transport
- [ ] HTML cleaning tested on a messy sample
**Out of scope:** Any specific source.

### S2.2: Greenhouse adapter · 2 pts · Agent · depends on S2.1
**What this is:** Reads jobs from companies that use Greenhouse (a very common applicant tracking system for startups).
**Scope**
- Implement against the public job board API (verify the endpoint and fields first; record them in a docstring).
- Save one real response as a fixture in `tests/fixtures/greenhouse/`.
- Map to `JobPosting`: title, URL, location, description, posted/updated date, salary if present.
**Acceptance criteria**
- [ ] Fixture-based test normalizes every job without errors
- [ ] A missing optional field (e.g. salary) doesn't crash
- [ ] One `@pytest.mark.live` test hits a real board (skipped by default)
**Out of scope:** Lever and Ashby.

### S2.3: Lever adapter · 2 pts · Agent · depends on S2.1
**What this is:** Same as S2.2, for companies on Lever.
**Scope / Acceptance criteria:** Same as S2.2, using Lever's public postings API and a fixture.
**Out of scope:** Other sources.

### S2.4: Ashby adapter · 2 pts · Agent · depends on S2.1
**What this is:** Same as S2.2, for companies on Ashby (popular with newer startups).
**Scope / Acceptance criteria:** Same as S2.2, using Ashby's public job board API (include compensation if available) and a fixture.
**Out of scope:** Other sources.

### S2.5: Ingest command · 3 pts · Agent · depends on S2.2–S2.4
**What this is:** The `talent-radar ingest` command that syncs the seed watchlist, polls due companies, collects jobs, removes exact duplicates and saves new ones.
**Scope**
- Import `config/companies.yaml` into `companies`: upsert by (`ats_type`, `ats_slug`), set `pinned=true`, `discovered_via=seed`, default `poll_tier=hot`, and apply optional YAML `priority`. Pinned seed rows are never deleted by import.
- Poll companies due this run (for M1: all watchlist rows; E16 adds hot/cold cadence). Higher `priority` first.
- For each due company, pick the matching adapter, fetch, normalize, and compute `dedupe_key` (normalized company + title + location) and `description_hash`. Update `last_polled_at`.
- Upsert jobs following PROJECT_PLAN.md §8 [1]–[2]: new ones get status `new`; `first_seen_at` only on first insert; `last_seen_at` on every sighting; a changed `description_hash` updates the description without changing status.
- A new job whose `dedupe_key` matches a job from a different source becomes `duplicate` with `canonical_job_id` set to the earliest one.
- One `runs` row per run with counts (fetched, new, updated, duplicate, errors) and error details per company.
- One failing company must not stop the run.
**Acceptance criteria**
- [ ] Running twice in a row creates no duplicates; the second run reports 0 new
- [ ] Seed YAML import creates/updates `companies` rows and does not wipe pinned notes/priority on re-import unless changed in YAML
- [ ] A company whose request fails is logged in `runs.errors` and the others still ingest
- [ ] A cross-source exact duplicate is marked `duplicate` and points to the earlier job (tested)
- [ ] Prints a short summary table at the end
**Out of scope:** Closed-posting detection (S2.6), discovery probes (E16), scoring, HN, emails.

### S2.6: Closed postings & new-company ingest · 2 pts · Agent · depends on S2.5
**What this is:** Notices when a posting is taken down, and defines what happens the first time a newly added company is polled — without hiding still-open roles by age.
**Scope** (PROJECT_PLAN.md §8 [1])
- After a company's fetch **succeeds**, its active jobs that weren't in the response get `is_active = false`. A failed fetch changes nothing. A job that reappears becomes active again.
- On a company's **first successful poll** (no prior `last_polled_at`), keep every fetched job that will be filtered/scored normally — including older `posted_at` values. Do **not** mark open roles `filtered_out` for age. Cost control for a large first poll is `--max-cost` / company `priority` at score time, not an ingest age cutoff.
- Record whether the poll was a first poll in the run counts (e.g. `first_poll_companies`).
**Acceptance criteria**
- [ ] Tests: a job removed from the fixture becomes inactive; a failed fetch leaves all jobs active; a reappearing job becomes active again
- [ ] Tests: a brand-new company's 30-day-old matching role is stored as `new` (not `filtered_out` / `backfill`)
**Out of scope:** Non-ATS sources (HN and email don't publish full boards); light list-then-filter probes (E16).

### S2.7: ATS detector helper · 2 pts · Agent · depends on S2.1
**What this is:** A small tool where you paste a company's careers page URL and it tells you which ATS they use and the slug to add to your watchlist.
**Scope**
- `talent-radar detect-ats <url>`: check the URL and page links for Greenhouse/Lever/Ashby patterns; if found, confirm by calling that board's API.
- Output a ready-to-paste YAML snippet.
**Acceptance criteria**
- [ ] Unit tests for URL-pattern detection using sample HTML
- [ ] Prints "unknown / unsupported ATS" cleanly when nothing matches
**Out of scope:** Workday and other ATSs.

### S2.8: Build the starting watchlist · 2 pts · Daniel · depends on S2.7
**What this is:** Building a high-signal seed list large enough that M1 is useful, before automated discovery exists.
**Scope:** Use `detect-ats` on YC companies hiring in NYC / Remote-US, known forward-deployed / AI employers, and a few NYC portfolio picks. Add them to `config/companies.yaml` with sensible `priority` (favorite targets highest). Pin happens automatically on seed import.
**Acceptance criteria**
- [ ] At least **75** companies (aim 75–100), spread across Greenhouse, Lever and Ashby
- [ ] `talent-radar ingest` pulls jobs from all of them
- [ ] Notes or priority mark the ~10 you care about most

---

## E3: LLM foundation
**Goal:** One safe, logged, swappable way to call LLMs and get structured results back.

### S3.1: LLM client with structured output · 3 pts · Agent · depends on S1.2
**What this is:** A wrapper that every AI feature uses. You give it a prompt and the shape of the answer you want (a Pydantic model), and it returns a validated result while logging cost and time.
**Scope**
- `llm/client.py`: `complete_structured(prompt, schema, *, stage, job_id=None, run_id=None) -> schema` and `complete_text(...)`.
- The model comes from the per-stage setting for `stage` (S0.2). Provider chosen from settings (support at least one provider; keep the interface ready for a second).
- Use the provider's **native structured output** (Anthropic tool use, or OpenAI JSON-schema response format) to get JSON matching the Pydantic schema. Never parse JSON out of free text.
- If validation fails, retry once with the validation error included in the prompt; if it fails again, raise `LLMOutputError`.
- `llm/cost.py`: price table in config; compute cost from token usage.
- `llm/call_log.py`: a `CallLogger` protocol passed into the client, with a DB implementation (writes one `llm_calls` row per attempt) and an in-memory one for tests. This keeps client unit tests free of the database.
**Acceptance criteria**
- [ ] Tests with a mocked provider and the in-memory logger cover: success, one bad output then success, two bad outputs then `LLMOutputError`
- [ ] Every attempt is logged with stage, model, tokens, cost and latency
- [ ] One `db` test confirms the DB logger writes an `llm_calls` row
- [ ] The API key is never logged
**Out of scope:** Specific prompts, budget limit and caching (S3.4).

### S3.2: Prompt files & versioning · 1 pt · Agent · depends on S3.1
**What this is:** Prompts live as files with version numbers, so you can tell which prompt produced which result and compare versions in evals.
**Scope**
- `llm/prompts.py`: load `prompts/<name>_v<N>.md` with YAML front matter (`name`, `version`, `description`) and `{placeholders}`.
- `load_prompt(name, version=None)` (latest by default), returns text + version.
**Acceptance criteria**
- [ ] Missing placeholder values raise a clear error
- [ ] Tests for loading the latest version vs. a specific version
**Out of scope:** Writing the real prompts.

### S3.3: Fake LLM for tests · 1 pt · Agent · depends on S3.1
**What this is:** A pretend LLM that returns pre-written answers, so tests are fast, free and predictable.
**Scope:** `tests/fakes.py`: `FakeLLMClient` keyed by stage, returning fixture JSON; a pytest fixture to swap it in.
**Acceptance criteria**
- [ ] Existing and future pipeline tests can use it with one fixture
**Out of scope:** —

### S3.4: Budget limit & prompt caching · 2 pts · Agent · depends on S3.1
**What this is:** A hard daily spending limit built into the LLM client, so no stage can overspend, plus prompt caching so the large, unchanging profile part of each prompt is cheaper.
**Scope** (PROJECT_PLAN.md §8 "Cost control")
- Before every call, sum today's `cost_usd` from the call log; if the estimated cost would pass `MAX_DAILY_COST_USD`, raise `BudgetExceeded` without calling the provider.
- A per-run override (`max_cost_usd=` argument) that later commands expose as `--max-cost`.
- `complete_structured` accepts a cacheable prefix (e.g. `system=`); for Anthropic, mark it with `cache_control`. Record cached tokens in `llm_calls.cached_tokens` and price them correctly in `cost.py`.
**Acceptance criteria**
- [ ] Tests: calls under the limit go through; the call that would pass it raises `BudgetExceeded` and the provider isn't called
- [ ] Tests: cached tokens are logged and priced at the cached rate
**Out of scope:** Batch APIs.

### S3.5: Your API keys · 1 pt · Daniel · depends on S3.1
**What this is:** Putting your LLM and embeddings API keys in `.env`, setting `MAX_DAILY_COST_USD`, and setting a spending limit on the provider's dashboard as a second safety net.
**Acceptance criteria**
- [ ] Keys in `.env` (not committed); a provider spending cap is set
- [ ] One `@pytest.mark.live` smoke test passes

---

## E4: Hacker News "Who's Hiring"
**Goal:** Pull postings from the monthly HN thread, where founders often post roles directly.

### S4.1: Fetch the latest thread · 2 pts · Agent · depends on S2.1
**What this is:** Finds the current month's "Who is hiring?" post and downloads every top-level comment (each one is a job post).
**Scope**
- Use the public HN API / Algolia search to find the latest `whoishiring` thread, then fetch its top-level comments.
- Save raw comments; save a fixture for tests.
**Acceptance criteria**
- [ ] Fixture test returns N comments with id, author, text, timestamp
- [ ] Re-running doesn't re-download comments already stored
**Out of scope:** Parsing comments.

### S4.2: Extract structured postings · 3 pts · Agent · depends on S4.1, S3.1
**What this is:** HN posts are free text ("Acme | NYC | Senior Backend | $150k…"). An LLM turns each one into structured fields, and skips comments that aren't job posts.
**Scope**
- `prompts/hn_extract_v1.md` + Pydantic schema: `is_job_posting`, company, roles (list: title, location, remote, salary), apply_url/email, description summary.
- One comment can contain several roles → one `JobPosting` per role, `source="hn"`.
- Uses the `extract` stage model (`LLM_MODEL_EXTRACT`, set to a cheap model); cost is logged by the client.
**Acceptance criteria**
- [ ] Tested with FakeLLM on 5 fixture comments (including a multi-role post and a non-posting)
- [ ] Live spot check on 10 real comments documented in the PR summary
**Out of scope:** Scoring.

---

## E5: Profile, filters & fit scoring
**Goal:** Know which jobs are worth your time, with reasons you can trust.

### S5.1: Experience bank schema & loader · 2 pts · Agent · depends on S0.2
**What this is:** The file of everything true about your background, in a strict format. It's the only source the AI can draw facts from.
**Scope**
- `src/talent_radar/profile.py`: Pydantic schema for the experience bank (see PROJECT_PLAN.md §7): person, preferences (including `title_include`, `title_exclude`, `exclude_phrases`, `max_years_required`, `min_base_salary`), experience (with facts), projects (`kind`: `class` | `personal`, with facts), education (optional facts), skills (each with an ID and optional `evidence` fact IDs).
- Validator: every fact and skill ID is unique and follows the `section.slug` pattern; parent IDs are lowercase slugs; dates look like `Oct 2025 – Present` or `Jun 2023 – Aug 2023`. Fact tiers are derived from where the fact lives; a skill's tier is the strongest evidence tier. A skill with no evidence is a `profile check` warning.
- Loads from `PROFILE_PATH`; if the real file is missing, the error says to copy the example file.
- `talent-radar profile check` prints a summary and any errors.
- `profile/experience_bank.example.yaml` (committed): fictional person, 2 experiences, a few facts, projects and skills. All tests use this file.
**Acceptance criteria**
- [ ] Duplicate IDs and malformed entries produce clear errors
- [ ] `get_fact(id)`, `get_skill(id)` and `all_facts()` helpers tested
- [ ] No test reads the real `profile/experience_bank.yaml`
**Out of scope:** Filling in real content.

### S5.2: Fill in your experience bank · 2 pts · Daniel · depends on S5.1
**What this is:** Writing down your real experience, one fact per entry. This step has the biggest effect on output quality.
**Scope:** Copy `experience_bank.example.yaml` to `experience_bank.yaml` (git-ignored). Transfer every resume bullet, then add extra true details you've left off for space (tools used, team size, what you owned versus helped with, the response-time fix, Norma, client check-ins, tutoring). Use precise verbs: say "built" when you built it and "joined" when you joined something.
**Acceptance criteria**
- [ ] `talent-radar profile check` passes
- [ ] At least 30 facts; skills listed with IDs; preferences filled in (locations, minimum salary, title keywords, exclusions)

### S5.3: Hard filters · 2 pts · Agent · depends on S5.1, S1.3
**What this is:** Cheap automatic rules that drop obvious mismatches (not an engineering role, wrong location, clearance required, far too senior) before spending money on AI.
**Scope** (PROJECT_PLAN.md §8 [3])
- `pipeline/filters.py`: rules driven by `preferences`, in this order: title (`title_include` / `title_exclude`), location/remote, `exclude_phrases`, active clearance, sponsorship-only, seniority (title words, or an explicit "N+ years" with N above `max_years_required`), salary (`salary_max` at least 20,000 and below `min_base_salary`; missing or hourly-looking pay passes).
- Rules are **conservative**: if a rule can't tell, the job passes.
- Each rule returns pass or fail with a reason; failing jobs move to `filtered_out` with the rule name and reason in `status_reason`.
- Rules are plain functions in a list, so they're easy to add to.
- After filtering, group passing jobs with the same company, normalized title and similar description: one stays `new`, the others become `duplicate` of it, so a role posted in 5 locations is scored once (PROJECT_PLAN.md §8 [2]).
- `talent-radar score --refilter` moves `filtered_out` jobs back to `new` and re-runs the filters.
**Acceptance criteria**
- [ ] Unit tests for every rule, including tricky cases:
  - title: "Senior Account Executive" fails; "Software Engineer, AI Platform" passes; "Staff Engineer" fails
  - location: "Remote (US)" and "NYC or Remote" pass; "on-site Princeton" fails for a NYC-only preference
  - years: "8+ years" fails; "3–5 years" and "5+ years preferred, or equivalent" pass to the LLM
- [ ] A role posted in 3 passing locations leaves one `new` job and two `duplicate`s pointing to it
- [ ] `talent-radar score --dry-run` shows how many jobs each rule would filter
**Out of scope:** LLM scoring.

### S5.4: Fit assessment · 3 pts · Agent · depends on S5.3, S3.1, S3.2, S3.4
**What this is:** For each job that passes the filters, the AI compares it to your experience bank and returns a score, matches, gaps, red flags and a short reason.
**Scope**
- `JobAssessment` schema (PROJECT_PLAN.md §8 [4]); `matches` reference experience-bank fact IDs.
- `prompts/assess_v1.md`: your preferences and facts with IDs come first (passed as the cacheable prefix), then the job. Tell the model to flag postings that are senior in practice despite their label.
- `pipeline/assess.py`: for active jobs in `new` status that passed filters:
  - process in **priority order**: higher `companies.priority` first, then newer `posted_at` / `first_seen_at` (PROJECT_PLAN.md §8 Cost control)
  - store the assessment with `prompt_version` and move the job to `scored`
  - when a job passes filters for a watchlist company, set `companies.last_matched_at`
  - on `LLMOutputError`, move the job to `errored` with the error in `status_reason` and continue
  - on `BudgetExceeded`, stop cleanly, leave remaining jobs in `new`, and record it in the run
- Post-check: drop any match citing a fact ID that doesn't exist, and log a warning.
- `talent-radar score [--limit N] [--max-cost USD] [--rescore] [--retry-errored]`.
**Acceptance criteria**
- [ ] FakeLLM tests cover: a normal run, an invalid fact ID, an LLM failure (job `errored`, run continues), and the budget being hit mid-run
- [ ] When the budget stops a run mid-way, higher-priority companies' jobs were scored before lower-priority ones (tested)
- [ ] Already-scored jobs are skipped unless `--rescore`; `--retry-errored` moves `errored` jobs back to `new` first
- [ ] Live spot check: score 10 real jobs and include the results table in the PR summary
**Out of scope:** Digest.

---

## E6: Digest, shortlisting & scheduling
**Goal:** A useful morning summary, plus an easy way to say "I want this one."

### S6.1: Digest builder · 2 pts · Agent · depends on S5.4
**What this is:** Builds the daily summary: top new matches with score, one-line reason and link, plus drafts waiting for you.
**Scope**
- `pipeline/digest.py`: select active jobs scored since the last digest, top `DIGEST_TOP_N` by score, exclude `skip`. For grouped jobs, list the other locations.
- Include a one-line count of jobs dropped per filter rule, and a note if the budget limit stopped scoring early.
- Render with Jinja to both HTML (email) and Markdown (webhook / terminal).
- Track the last digest time (in `runs`).
**Acceptance criteria**
- [ ] Snapshot tests (syrupy) for HTML and Markdown output
- [ ] Inactive jobs never appear
- [ ] An empty day produces a short "no new matches" digest rather than an error
**Out of scope:** Sending it.

### S6.2: Notifiers · 2 pts · Agent · depends on S6.1
**What this is:** Delivers the digest to your inbox, to Discord, or both. It only ever sends to you.
**Scope**
- `notify/email.py` (SMTP) and `notify/webhook.py` (Discord only); choose via `DIGEST_CHANNEL` (email|webhook|both). With `both`, one successful channel is enough for the jobs to count as shown.
- The recipient is a single fixed setting (`DIGEST_TO`), never taken from job data.
- `talent-radar digest [--preview]` prints instead of sending.
**Acceptance criteria**
- [ ] Mocked tests for both channels
- [ ] A test confirms the only recipient is `DIGEST_TO`
**Out of scope:** Any email to anyone other than you.

### S6.3: Shortlist command · 1 pt · Agent · depends on S1.3
**What this is:** How you tell the system "I'm interested in this job".
**Scope:** `talent-radar shortlist <job_id>... [--note "..."]` → status `shortlisted`. `talent-radar jobs list [--status ...]` shows a table.
**Acceptance criteria**
- [ ] Invalid transitions show a friendly message
- [ ] The list command supports filtering by status and minimum score
**Out of scope:** Web UI.

### S6.4: Daily run & scheduling · 2 pts · Agent · depends on S2.5, S5.4, S6.2
**What this is:** One command that runs everything in order, plus instructions for running it automatically every morning.
**Scope**
- `talent-radar run`: ingest → filters → score → digest, each stage wrapped so one failure doesn't stop the others; one `runs` summary. The digest is still sent after a failure, with a line naming the stage that failed.
- `--max-cost` passes through to the client's budget limit (S3.4) for this run. If scoring hits the limit, the digest is still built and sent.
- Ingest respects company `poll_tier` once E16 lands (`hot` every run; `cold` weekly unless `--include-cold`).
- Docs and a config file for running it every day at 8:00 with launchd on my Mac, which catches up on a run missed during sleep (and a note on why GitHub Actions needs a hosted database).
**Acceptance criteria**
- [ ] An integration test with FakeLLM and fixture sources runs end to end
- [ ] A test where the budget runs out during scoring still produces a digest that mentions it
- [ ] A test where ingest fails still scores and sends a digest that names the failure
**Out of scope:** Cloud hosting; implementing discovery itself (E16).

### S6.5: Turn it on · 1 pt · Daniel · depends on S6.4, S6.6
**Acceptance criteria**
- [ ] The scheduled job runs for 3 days in a row and the digest arrives each morning

### S6.6: Put recent jobs first in the digest · 1 pt · Agent · depends on S6.1
**What this is:** Stops old matches from crowding new ones out of the digest. Do this before S6.5.
**Scope**
- Jobs posted over 90 days ago go below all newer ones, and those over a year old go last. None are hidden (changed 2026-12-30; before, `apply` always came first).
- In each age group, `apply` comes before `maybe`. Within each, order by a mix of recency and fit score, with recency weighing more: `60 × 0.5^(days since posted / 14) + 0.4 × score`.
- Use `first_seen_at` when a job has no posting date. Keep the numbers as constants in `pipeline/digest.py`.
**Acceptance criteria**
- [ ] An `apply` up to 90 days old comes before a new `maybe`; an older one comes after it
- [ ] Within a decision, a new job beats an old one with a higher score, and a much better score beats a few days
**Out of scope:** Changing fit scores, decisions or the order of `jobs list`.

---

## E7: Fit evaluation
**Goal:** Numbers that show how well the scoring matches your own judgment. This is a key portfolio piece.

### S7.1: Labeling command · 2 pts · Agent · depends on S5.4
**What this is:** A quick terminal tool that shows you jobs one at a time so you can mark apply / maybe / skip.
**Scope**
- `talent-radar label [--n 50]`: shows title, company, location, short description (the AI score hidden by default to avoid bias); keys a/m/s, plus n for a note, q to quit and resume later.
- Sampling: about 80% from scored jobs and 20% from `filtered_out` jobs, in random order, with `sampled_from` recorded. Where a filtered job came from isn't shown while labeling.
- Each new label is assigned to `dev` (~70%) or `holdout` (~30%) once, deterministically (e.g. by hashing the job ID), and never changes.
- Stores answers in `labels` and exports to `evals/labels.csv` (git-ignored).
**Acceptance criteria**
- [ ] Resumes where you left off
- [ ] A `--show-score` flag exists but is off by default
- [ ] Tests: the sampling mix is roughly 80/20; a job's split never changes between runs
**Out of scope:** Metrics.

### S7.2: Label 60+ jobs · 1 pt · Daniel · depends on S7.1
**Acceptance criteria**
- [ ] At least 60 labels (aim for 100), at least 10 of them "apply", at least 10 sampled from `filtered_out`

### S7.3: Fit eval runner · 2 pts · Agent · depends on S7.1
**What this is:** Compares the AI's decisions with yours and reports how often they agree.
**Scope**
- `talent-radar eval fit [--prompt-version N] [--split dev|holdout]` (default `dev`): re-score labeled jobs (or use stored assessments), compute agreement, precision and recall for "apply", and a confusion matrix.
- Filter miss rate: the share of `filtered_out`-sampled jobs I labeled apply or maybe.
- Report sample sizes and 95% Wilson intervals next to every rate.
- Save results to `evals/results/fit_<date>_v<N>_<split>.json` and print a table. Only aggregate numbers go in results files, never job text or my notes.
- Compare against the previous result if one exists.
**Acceptance criteria**
- [ ] Metrics and Wilson intervals unit-tested on a small hand-calculated example
- [ ] Results file includes prompt version, model, split, sample size and cost
**Out of scope:** Automatic prompt tuning.

---

## E16: Company discovery (grow the watchlist)
**Goal:** Find more companies that use Greenhouse/Lever/Ashby and promote them onto the watchlist when they have a matching open role — without turning discovery into a separate job scraper. The first target is small New York startups (2–50 people).
**When:** S16.1–S16.3, then S16.7 and S16.6, right after S14.5. S16.4–S16.5 later, before alert-email ingest and Hacker News.
**Depends on:** S2.7 (detect-ats), S5.3 (title/location filters), S3.4 (budget), S2.5 (DB watchlist ingest).

### S16.1: Candidate schema & loaders · 2 pts · Agent · depends on S2.5, S5.1
**What this is:** A place to park company names and websites (or known ATS slugs) before they join the watchlist.
**Scope**
- Table or store for `discovery_candidates`: name, website/careers_url, suggested `ats_type`/`ats_slug` (nullable), `discovered_via`, `team_size` (nullable int), `locations` (nullable), `is_hiring` (nullable bool), raw metadata (json), status (`new` | `probed` | `promoted` | `rejected` | `unsupported_ats`), last_probed_at, notes.
- One loader, for the YC dump. It reads a **local file** only (Hard rule 2), `config/discovery_sources/yc.json`, which I download myself. The file is git-ignored because its publisher states no license. Tests use a small fictional file.
- Load every company whose `status` is `Active` (about 4,400), not just small New York ones; S16.2 does the filtering. Candidates are never polled or scored, so this adds nothing to the daily run.
- Fill `team_size`, `locations` and `is_hiring` from the dump's `team_size`, `all_locations` and `isHiring`. A team size of 0 means unknown and is stored as null.
- `talent-radar discover candidates [--source yc]` loads or refreshes candidates and prints how many were added, updated, unchanged and retired. A missing or invalid file gives a clear message and changes nothing.
- Duplicates: match on website domain (ignoring `www.` and case), or on `ats_type` + `ats_slug` when there is no website. If another source already added the company, keep one row and fill in only empty fields. A company with neither is skipped and counted.
- Refreshing updates the facts (name, team size, locations, hiring flag, raw metadata) and keeps `status`, `notes` and `last_probed_at`.
- Retiring: a candidate the newer dump lists as no longer `Active` becomes `rejected` with a note, unless it is `promoted`. One that is just missing from the dump is left alone.
**Acceptance criteria**
- [ ] Fixture loader test creates candidates with `discovered_via` set
- [ ] YC fixture test: team size, locations and hiring flag are stored; a missing or 0 team size is stored as null
- [ ] Re-import is idempotent, and a refresh keeps status, notes and last-probed date
- [ ] A closed company is retired; a promoted one is not
- [ ] `companies` and `jobs` are unchanged by the command
- [ ] README notes how to download the YC dump and where to put it
**Out of scope:** A hand-written candidate list (decided 2027-01-01: to follow a company I already know, use `detect-ats` and `companies.yaml`); the ATS directory loader (S16.5); HTTP scraping of VC portfolio HTML pages; probing boards.

### S16.2: Probe candidates · 3 pts · Agent · depends on S16.1, S2.7, S5.3
**What this is:** For each candidate, figure out the ATS and check whether any live posting matches your title+location rules — cheaply.
**Scope** (PROJECT_PLAN.md §5.1, §8 [1] light fetch)
- `talent-radar discover probe [--limit N] [--source …] [--max-team-size N] [--location TEXT] [--hiring-only] [--recheck-days N]`:
  - check at most 200 companies per run unless `--limit` says otherwise
  - by default, take candidates never checked, then those last checked more than 30 days ago (`--recheck-days`), including ones with no match or no supported board last time. Never take `promoted` or `rejected` ones. A candidate whose check failed (site or board unreachable) keeps its earlier result, records the error, and is tried again on the next probe, after the ones never checked
  - a recheck replaces the earlier result, so a company whose matching role has closed stops being listed
  - choose candidates with those filters before any network call. `--max-team-size` and `--location` skip candidates where that value is unknown, and the summary says how many were skipped for that reason
  - first target: `--source yc --max-team-size 50 --location "New York" --hiring-only` (182 companies with 2–50 people in the 2027-01-01 dump)
  - find the board in this order, stopping at the first that works (decided 2027-01-01: in a sample of 30 companies, the homepage alone found 2 boards, careers pages 2 more, and names 2 more plus 2 wrong companies and 1 unclear):
    1. the board already known for the candidate
    2. links on its website
    3. links on its careers page: up to two careers links on the company's own site, or `/careers` and `/jobs` if there are none
    4. its name as the board name (the YC `slug`, then the website's domain name) on Ashby, Greenhouse and Lever. Mark the board **guessed**, because it can belong to another company
  - if several boards are found, keep the one with the most matches
  - `detect-ats` must tell "couldn't reach the site" from "no supported board"; today both return nothing
  - light-fetch the board when the API allows titles/locations without full descriptions; otherwise fetch normally but still apply title+location **before** storing full text when practical
  - apply the same title+location hard-filter functions as S5.3 (shared code, not a copy). The other rules run after promotion, in `score`
  - record probe result on the candidate: match count, matching roles (title, location and link, up to 5), whether the board was guessed, `unsupported_ats`, errors. Needs a migration
  - save after each candidate, so Ctrl+C loses nothing already checked
- Rate-limit politely (reuse `sources/http.py`). One failing candidate must not stop the batch.
- Update a `runs` row with `kind=discover`.
**Acceptance criteria**
- [ ] Fake HTTP + fixture boards: a matching Engineer role in NYC marks the candidate as having matches; a Sales-only board records zero matches
- [ ] Filter tests: too large, wrong location, not hiring and unknown size are each left out with no request made
- [ ] Recheck tests: a candidate checked last week is skipped, one checked 31 days ago is checked again, and promoted and rejected ones never are
- [ ] README says to download a fresh YC file, reload and probe about once a month
- [ ] Board tests: found on the homepage, on a careers page, and by name (marked guessed); a name isn't tried when a link was found
- [ ] An unreachable site keeps the earlier result and is retried; a reachable one with no board becomes `unsupported_ats`
- [ ] `companies` and `jobs` are unchanged by the command, and no LLM call is made
- [ ] Live spot check on ≤10 candidates documented in the PR summary
**Out of scope:** Writing to the watchlist (S16.3); full 10k directory sweeps as default; saving sample jobs from companies I don't follow (decided 2027-01-01).

### S16.3: Promotion rules · 2 pts · Agent · depends on S16.2
**What this is:** The functions that put a candidate on the watchlist or turn it down. The buttons for them come in S16.7.
**Scope**
- `promote_candidate()`: upsert into `companies` with `pinned=false`, `discovered_via` from the candidate, `team_size` copied over, `priority` from the rule below and `poll_tier=hot`, then mark the candidate `promoted`.
  - only a `probed` candidate with a known board and at least one match can be promoted
  - a guessed board is refused unless the caller says I confirmed it (decided 2027-01-01: 65 of the first 200 boards with matches were guessed, and two pairs of companies got the same board)
  - never demote or delete `pinned` seed companies; never create a second row for the same (`ats_type`, `ats_slug`)
  - if the board is already on the watchlist, pinned or not, only fill in an empty `team_size` and mark the candidate `promoted`
- `reject_candidate()`: mark the candidate `rejected`, for good, including when the guessed board was the wrong company. Later probes and refreshes leave it rejected. Refuse a `promoted` candidate, because its jobs would still be collected.
- Priority: a company with a known size of 50 or fewer that is in New York gets **150**, ahead of ordinary seed companies (100) and behind my favorites (200). "In New York" means its own location or one of its saved matching roles is there. Any other promoted company gets 50, including large ones with New York roles.
- Add a nullable `companies.team_size` (migration). Seed companies have none unless a merge fills it in.
**Acceptance criteria**
- [ ] Promoting a matched candidate adds one company; doing it again is a no-op
- [ ] Promoting a slug that already exists as pinned leaves the pinned row and merges non-destructively (its `priority` is unchanged; an empty `team_size` is filled in)
- [ ] Priority tests: small New York company, small company elsewhere with a New York role, small company with neither, large company, unknown size
- [ ] Candidates with no match, no supported board, or already rejected are refused with a clear message
- [ ] A guessed board is refused until confirmed
- [ ] Rejecting a promoted candidate is refused with a clear message and changes nothing
**Out of scope:** The page (S16.7); a promote command or bulk promotion (decided 2027-01-01: I choose companies one at a time on the page, so no daily promote cap is needed either; `MAX_DAILY_COST_USD` still limits scoring); promoting on a schedule.

### S16.7: Companies page · 3 pts · Agent · depends on S16.3, S14.0
**What this is:** A Companies page in the local web app where I look through startups with matching roles and add or dismiss each one with a button.
**Scope**
- A **Companies** link beside the Matches, Shortlisted and Applied tabs, opened by the same `talent-radar web`.
- Lists `probed` candidates with at least one match, leaving out any whose board is already on the watchlist. Small New York companies come first, then the most matches.
- Each card shows the name, team size, locations, the company's one-line description, a link to its website, when it was last checked, and its matching roles with links to the postings.
- **Add to watchlist** calls `promote_candidate()`. The card then says its jobs will be collected on the next daily run.
- A candidate whose board was guessed says so, links to the board, and asks me to confirm it's the right company before adding it.
- **Not interested** asks first, then calls `reject_candidate()`.
- Show team size on job cards too, when known.
- When the list is empty, show the `discover` commands to run.
**Safety:** Same `Host` and `Origin` checks as S14.0. Text from the YC file and from postings is always escaped, and only `http(s)` URLs become links.
**Acceptance criteria**
- [ ] Endpoint tests for listing, adding and dismissing, including a refused change shown as a friendly message
- [ ] A company already on the watchlist isn't listed
- [ ] A guessed board is labelled and needs confirming; a linked one doesn't
- [ ] A foreign `Host` or `Origin` is rejected and nothing is saved
- [ ] Job cards show team size when known and nothing when unknown
**Out of scope:** Loading or probing from the page; editing or removing watchlist companies; bulk actions.

### S16.4: Hot/cold polling · 2 pts · Agent · depends on S16.3, S2.5, S5.4
**What this is:** Stop hammering boards that never match you; keep favorites and recent matches fresh.
**Scope**
- Rules: `pinned` or `priority >= HOT_PRIORITY_MIN` or `last_matched_at` within `HOT_MATCH_DAYS` (e.g. 30) → `poll_tier=hot`; otherwise after a quiet period → `cold`. Set `HOT_PRIORITY_MIN` above 150, or small startups promoted in S16.3 would never go cold.
- Ingest (S2.5) polls `hot` every run and `cold` only if due (weekly) or `--include-cold`.
- `talent-radar watchlist list` shows tier, priority, last_matched_at, discovered_via.
**Acceptance criteria**
- [ ] Tests: a quiet discovered company moves to cold and is skipped on a mid-week ingest; `--include-cold` fetches it
- [ ] A new match sets `last_matched_at` and returns the company to hot
**Out of scope:** Per-host adaptive rate limits beyond existing HTTP client behavior.

### S16.5: ATS directory source (optional sweep) · 2 pts · Agent · depends on S16.2
**What this is:** Load a public Greenhouse/Lever/Ashby slug directory from a local file and probe in batches — after filters work, not as the M1 path.
**Scope**
- Loader for a simplified local JSON/CSV of `{name, ats_type, ats_slug}` (document where to download a snapshot such as a LastRound-style dump; do not scrape LinkedIn or ToS-restricted pages).
- `talent-radar discover probe --source ats_directory --limit N` with strong defaults (`N` small, sleep between hosts).
- Docs: full multi-hour sweeps are manual/weekly, not part of `talent-radar run`.
**Acceptance criteria**
- [ ] Fixture of 5 slugs probes without network using recorded responses
- [ ] README warns about runtime and incompleteness of directory snapshots
**Out of scope:** Scheduling a 10k sweep inside the daily cron.

### S16.6: First discovery batch · 1 pt · Daniel · depends on S16.7
**What this is:** You download the YC dump (`https://yc-oss.github.io/api/companies/all.json`), probe small New York startups first, and promote real matches.
**Acceptance criteria**
- [ ] All YC candidates with 2–50 people in New York that are hiring have been probed, and every match added or dismissed on the Companies page. Aim for 25 added; if fewer match, note how many had no supported board and consider moving S12.1–S12.2 up
- [ ] Seed pinned list still intact; after a few days, check how many `apply` matches come from promoted companies (`stats` will show this once S10.1 is built)

---

## E8: Tailored resume & fabrication verifier
**Goal:** One-click tailored resumes where every line is provably true. This is the centerpiece of the project.

### S8.1: Resume schema & base resume · 3 pts · Agent · depends on S5.1
**What this is:** Defines what a resume looks like as data, adds the details the experience bank is missing, and builds your default resume.
**Scope**
- **Resume schemas:** `SourcedText` (`text`, `source_ids`) and `TailoredResume` (`summary: list[SourcedText]`, `experience` and `projects` as ordered lists of `{entry_id, bullets: list[SourcedText]}`, `skill_ids`). Lists, not the `dict` fields in PROJECT_PLAN.md §8 [6], because the LLM client rejects `dict` fields; update the plan to match. Unknown fields are rejected.
- **New optional bank fields for the page:** `person` email, phone and links; `location` on experience and education; `dates` on projects; `coursework` on education; `group` on skills (e.g. Backend, AI/LLM, Other).
- **New optional bank fields for limits on claims** (used from S8.3 on):
  - `note` on experience, projects and facts: what can't be claimed, and when to use the entry
  - `status` on facts and projects: `live`, `prototype` or `in_development`
  - top-level `do_not_claim`: terms, each optionally case-sensitive ("Go", "Spark")
  - top-level `never_mention`: confidential names
- A bank without the new fields still loads, and scoring prompts don't change.
- `profile/base_resume.example.yaml` (committed, fictional) and `profile/base_resume.yaml` (git-ignored, yours): summary sentences with sources, entries and bullets in order, and skill IDs. A bullet is either a fact ID (copied word for word) or your own `text` with `source_ids`.
- `build_base_resume()` produces a `TailoredResume` from the base config with no LLM.
- `assemble_resume(bank, resume)` adds the contact details, section headers, education and skill names, which come **only** from the bank. S8.2 and S8.3 both use it.
- Update both example files, and your real ones from your current resume, for you to review.
**Acceptance criteria**
- [ ] The base resume builds; every summary sentence and bullet has valid `source_ids`; every skill ID exists
- [ ] A bullet that cites a fact from another role or project is rejected; summary sentences may cite any entry
- [ ] Tests confirm headers and skill names can't be overridden by generated content
- [ ] A location, project date or skill group missing from something shown on the resume gives an error naming the entry
- [ ] A test confirms the new fields don't change the scoring prompt
**Out of scope:** Tailoring, rendering, checking the wording of base bullets (S8.4), more than one base resume (v2).

### S8.2: PDF rendering · 2 pts · Agent · depends on S8.1
**What this is:** Turns resume data into a clean one-page PDF.
**Scope**
- Jinja HTML template styled like your current resume, rendered to PDF with WeasyPrint. Rendering is a function that takes an assembled resume, so `render-base`, tailoring and the jobs page share it.
- Keep it ATS-friendly: single column, real selectable text, standard section headings, no text inside images.
- Bundle Liberation Serif (with its license) and load it in the template, so line breaks are the same on my Mac and in CI.
- A one-page check: report the page count and the space left at the bottom, and warn if the output goes over one page.
- `talent-radar render-base` writes `output/base_resume.pdf`.
- README setup note: WeasyPrint needs Pango on macOS (`brew install pango`) and the matching packages on Linux/CI.
**Acceptance criteria**
- [ ] The rendered base resume is one page and visually close to your current one
- [ ] A test asserts a PDF is produced, reports its page count, and that extracted text (via `pypdf`) contains the name and a bullet
**Out of scope:** Tailoring.

### S8.3: Tailoring stage · 3 pts · Agent · depends on S8.1, S5.4
**What this is:** For a shortlisted job, the AI picks and rewords your most relevant facts, writes a targeted summary and picks skills. Every sentence, summary included, must cite its sources.
**Scope**
- `prompts/tailor_v1.md`: job description + assessment + all facts and skills with IDs. Rules: rephrase only, keep the original meaning, never add numbers, scope, ownership, timing or frequency, cite `source_ids` for every summary sentence and bullet, and choose skills only by ID. Also:
  - **Choosing:** start from the job's 3 to 5 main requirements (already in the assessment) and pick the facts that best answer each. 4 or 5 bullets for the current role, strongest first, and fewer for older ones. Use the job's wording only where a cited fact supports it. A bullet may combine facts from the same entry.
  - **Writing:** plain, specific sentences: what was built, how, and the result. No em dashes, no "not X, it's Y", no filler such as "passionate" or "results-driven".
- The prompt includes each entry's `note` and `status`, and the shortlist note. **Rules about specific employers go in `note` in the git-ignored bank, never in the committed prompt.** `never_mention` is never sent to the LLM.
- `TailorNotes`: `angle` (why this framing fits), `stretches` (wording worth a second look) and `questions` (facts that would help if true). Requirements and gaps come from the saved assessment, not from the model again.
- Save `TailorNotes` and a copy of the shortlist note on the draft. The next status change overwrites the note in `status_reason`.
- `pipeline/tailor.py` uses the `tailor` stage model → `TailoredResume` saved as a `drafts` row (`type=resume`, status `draft`); job moves to `draft_ready` only after verification (S8.5).
- Only active, `shortlisted` jobs can be tailored.
- The work is in a function that takes a job ID and reports progress, because the jobs page calls it too (S14.5). S8.5 and S8.8 add their steps to the same function. `talent-radar tailor <job_id>` is a thin wrapper around it.
**Acceptance criteria**
- [ ] FakeLLM test: output assembles with headers and skill names from the bank, not from the LLM
- [ ] Summary sentences or bullets with missing or empty `source_ids` are rejected before saving
- [ ] Unknown skill IDs are dropped with a warning
- [ ] Tests confirm notes and status reach the prompt, and `never_mention` values don't
- [ ] `TailorNotes` is saved with the draft and is absent from the assembled resume
**Out of scope:** Verification logic.

### S8.4: Rule-based verifier · 2 pts · Agent · depends on S8.3
**What this is:** Automatic checks that catch invented numbers and names without needing AI.
**Scope**
- `pipeline/verify.py::rule_check(sentence, facts)`, run on every summary sentence and bullet:
  - every `source_id` exists
  - every number or percentage in the sentence appears in the cited facts, after normalizing: "30+" ↔ "30+", "2x" ↔ "doubled"/"twice", spelled-out numbers ↔ digits, "over 50%" ↔ "more than half"
  - capitalized product, company or tech names appear in the cited facts, or belong to a skill whose `evidence` includes a cited fact. Being elsewhere in the skills list isn't enough. The first word of a sentence and common words are ignored, so "Built…" isn't treated as a name
  - flagged risky words when the source doesn't support them ("led", "managed", "most recently", "directly with", "architected", "owned"), as warnings
  - a bullet cites only facts from its own role or project; summary sentences may cite any
  - `do_not_claim` and `never_mention` terms fail, matched as whole words, ignoring case unless the term is marked case-sensitive. Reasons never repeat a `never_mention` value, because they are sent back to the LLM in S8.5
  - "production", "shipped", "live" or "launched" fails when a cited fact, or its project, is `prototype` or `in_development`
  - warnings: "clients", "customers" or "enterprises" when the source has one client; em dashes and banned phrases
- Return a structured report per sentence: pass / fail / warn, with reasons.
**Acceptance criteria**
- [ ] Table-driven tests including:
  - "cut response time 60%" when the source says 50% → fail
  - "30+ tools" when the source says "30+" → pass; "35 tools" → fail
  - "doubled throughput" when the source says "2x" → pass
  - "Built a FastAPI service" when FastAPI is in the source → pass (no false positive on "Built")
  - "Most recently built…" for a non-latest role → warn
  - a real skill from another project ("Built the reporting API with Rust") → fail
  - a bullet citing another role's fact → fail
  - "by more than half" when the source says "over 50%" → pass
  - lowercase "vector databases" in `do_not_claim` → fail; "go" in a normal sentence when "Go" is case-sensitive → pass
  - "Shipped to production" when the source is a prototype → fail
  - "for enterprise clients" when the source has one client → warn
  - a faithful rephrase → pass
**Out of scope:** LLM checks.

### S8.5: LLM verifier & repair policy · 3 pts · Agent · depends on S8.4
**What this is:** A second AI pass that reads each sentence next to its sources and flags anything overstated. Failing sentences are retried once, then replaced with your base wording or dropped.
**Scope**
- `prompts/verify_v1.md`: for each summary sentence and bullet with its cited facts, return `supported: bool` and `issues` (added scope, ownership, seniority, timing, frequency, interaction type). It also sees the facts' `note` and `status`, and checks that joining several facts doesn't create a new claim ("X, which caused Y" when the facts only say X and Y).
- Uses the `verify` stage model (`LLM_MODEL_VERIFY`, optionally on `LLM_VERIFY_PROVIDER`). Log a warning if it's the same model as `tailor`.
- Flow: rule check → LLM check → failing sentences regenerated once (with the issues fed back) → still failing → the unused base resume sentence that shares most of its facts, if it passes both checks → otherwise dropped. A sentence with only warnings also gets one rewrite, but is kept if that doesn't help.
- A role always keeps a bullet: any unused base bullet, or else one of its facts word for word. A project left with no bullets is removed. If no summary sentence survives, the draft fails with a clear message and the job stays `shortlisted`.
- Store the full `verifier_report` on the draft; move the job to `draft_ready`.
**Acceptance criteria**
- [ ] FakeLLM tests for pass, repair-then-pass, repair-then-base-wording and repair-then-drop, including a failing summary sentence
- [ ] Every resume that reaches `draft_ready` has a summary and at least one bullet per role shown
- [ ] The report clearly lists replaced and dropped sentences and why
- [ ] A test confirms the verifier call uses the `verify` stage model, not the `tailor` one
**Out of scope:** Approval UI.

### S8.6: Fabrication eval runner · 2 pts · Agent · depends on S8.5
**What this is:** The tool that measures how good the verifier is at catching invented claims. You write the real test set in S8.7. If the same model wrote both the verifier and its test cases, the eval would mostly measure the model agreeing with itself.
**Scope**
- Case schema for `evals/fabrication_cases.yaml`: sentence, source facts, label (faithful / fabricated), error type (number, timing, ownership, scope, interaction, invented tool), `author` (daniel | agent), `reviewed` (bool).
- A seed file with **only 6 cases** (one per error type) to test the runner; mark them `author: agent, reviewed: false`.
- `talent-radar eval fabrication`: catch rate by error type and false-positive rate, run through the full verifier (rule check + LLM check). Unreviewed cases are excluded from reported numbers. Results saved like S7.3.
**Acceptance criteria**
- [ ] Runs end to end on the seed file with FakeLLM; results table printed and saved
- [ ] Unreviewed cases are counted separately and left out of the headline numbers (tested)
- [ ] README section ready to show the numbers
**Out of scope:** Writing the real case set.

### S8.7: Write fabrication cases & audit real output · 2 pts · Daniel · depends on S8.6
**What this is:** Building the test set the verifier is judged on, and checking real tailored resumes by hand.
**Scope**
- Write at least 30 cases yourself, based on your real facts. Include the real-world cases: "most recently" for a non-latest role; "work directly with stakeholders" when the source says "join client check-ins"; "led" when the source says "built". Include faithful rephrases too, so false positives are measured.
- You can ask an agent to propose extra cases, but review each one and set `reviewed: true` yourself.
- Tailor 5 real shortlisted jobs, read every sentence against its sources, and record anything the verifier missed in `evals/private/audit_<date>.md` (git-ignored).
**Acceptance criteria**
- [ ] 30+ reviewed cases, at least 4 per error type, at least 10 faithful
- [ ] `talent-radar eval fabrication` results saved; audit file written

### S8.8: Fit to one page · 2 pts · Agent · depends on S8.2, S8.5
**What this is:** Makes a tailored resume fill one page without running over, using rules rather than more AI calls.
**Scope**
- After verification, render the draft and measure the page count and the space left at the bottom.
- Over one page: remove one bullet and measure again, until it fits. The last project goes first, then the top project down to 2 bullets, then the oldest role with more than one.
- 4 or more lines free: add unused base-resume bullets for the entries shown while they fit, unless they repeat a fact already there. Added bullets go through the full verifier.
- `talent-radar tailor` saves a preview PDF in `output/drafts/`.
- The job moves to `draft_ready` after this step instead of at the end of S8.5.
- Record what was added or removed on the draft.
**Acceptance criteria**
- [ ] Tests for too long, too short and already fitting
- [ ] Every role shown keeps at least one bullet; if the page still doesn't fit, the draft reports it
- [ ] No unverified text is added
**Out of scope:** AI rewording for length, single words alone on a last line, changing fonts or margins to force a fit.

### S8.9: Add a pasted job · 2 pts · Agent · depends on S5.4, S8.3
**What this is:** Tailor a resume for a job I found anywhere, by pasting its description.
**Scope**
- `talent-radar add-job --file jd.txt --company ... --title ... [--url ... --location ... --note ...]`: saves the description with `source=manual`, scores it and marks it `shortlisted`, whatever the score. Nothing is fetched, from LinkedIn or anywhere else.
- Adding the same description again finds the existing job instead of creating another.
- Hard filters are skipped, because I chose the job myself.
- Add `evals/private/` to `.gitignore`, for S8.7 and S8.10.
**Acceptance criteria**
- [ ] FakeLLM test: a pasted job is scored, shortlisted and can be tailored
- [ ] Adding it twice leaves one job
- [ ] Status changes go through `transition_status()`; if scoring fails, the job is kept and the message says how to retry
**Out of scope:** Fetching a URL, a form on the jobs page.

### S8.10: Compare with chat resumes · 2 pts · Daniel · depends on S8.8, S8.9
**What this is:** Checks whether the resumes are *good*. S8.6 and S8.7 only measure whether they are true.
**Scope**
- Pick 5 jobs that already have a chat resume, across forward deployed, applied AI and backend. Run each through `add-job` and `tailor`.
- Compare each pair on relevance, facts chosen, wording, layout and which one I'd send. I'll recognize my own resumes, so ask someone else to judge unlabeled copies too.
- Mark any claim in a chat resume that the bank doesn't support, so it doesn't win on something untrue.
- Try Sonnet and Opus for the `tailor` stage and keep the better one for the price.
- Turn each loss into a prompt change, a missing fact or a new rule.
**Acceptance criteria**
- [ ] 5 pairs scored and saved in `evals/private/`
- [ ] Talent Radar's version is equal or better in at least 4 of 5

### S8.11: Revise a draft with feedback · 2 pts · Agent · depends on S8.8, S9.2
**What this is:** Ask for changes in plain words ("make it more backend, drop the tutoring role") instead of editing by hand.
**Scope**
- A feedback box on the job's card creates a new draft, changes only what was asked and keeps the old one.
- Changed text goes through the verifier and the one-page step.
- Feedback can change wording and selection but can't add a fact. If it contains one, the page says to add it to the bank first.
- Lasting preferences go in a git-ignored `profile/style_rules.yaml`, which the tailor prompt reads. The page offers to save them.
**Acceptance criteria**
- [ ] Bullets the feedback doesn't affect are identical, unless the one-page step removed them (reported)
- [ ] Feedback with an unsupported claim is refused with a clear message
**Out of scope:** A terminal command.

---

## E9: Approval queue
**Goal:** You review everything before it leaves the system, and nothing can be submitted automatically.

### S9.1: Draft changes view · 2 pts · Agent · depends on S14.5
**What this is:** Shows exactly how a tailored resume differs from your base resume, so reviewing a draft takes a minute rather than a full re-read.
**Scope**
- `pipeline/diff.py::diff_resume(base, tailored)`: summary sentences and bullets that were added, removed, reordered or reworded. A reworded item is matched to its base version by shared `source_ids`. Skills added and removed.
- Show it on the job's card: reworded items with old and new text, each sentence's source facts, the verifier report, `TailorNotes` and the job's unmet requirements.
**Acceptance criteria**
- [ ] Table-driven tests for added, removed, reordered and reworded items, and skill changes
- [ ] An identical draft reports "no changes"
- [ ] All draft and posting text is escaped
**Out of scope:** Editing or rejecting.

### S9.2: Edit and reject drafts · 3 pts · Agent · depends on S9.1
**What this is:** Fix a draft's wording or turn it down on the jobs page. Approving is part of S14.5. Replaces the terminal review, S14.2 and S14.3.
**Scope**
- **Reject** (with a reason): draft `rejected` with `rejection_reason`, job back to `shortlisted`.
- **Edit** summary sentences and bullets in place. Saving re-runs the rule check, plus the LLM check on changed lines, sets `human_edited`, and shows the page count and space left.
- If an edited sentence fails, offer two choices: add the fact to the experience bank and check again, or force-approve it with a reason, recorded in `drafts.overrides`.
- Editing an approved draft returns the job to `shortlisted` and then `draft_ready`, so it needs approving again.
- The `review` stub in `cli.py` is removed.
**Acceptance criteria**
- [ ] Endpoint tests for reject and edit, including an edit that fails the rule check and is overridden
- [ ] Edited drafts are re-verified before approval (rule check on everything, LLM check on changed lines); an override without a reason is refused
- [ ] Headers, dates and skill names can't be edited
- [ ] No button that submits an application
**Out of scope:** Revising with feedback (S8.11).

### S9.3: Mark applied & application record · 1 pt · Agent · depends on S6.3
**What this is:** After you submit an application yourself, you record it so follow-ups can be tracked.
**Scope:** `talent-radar mark-applied <job_id> [--channel ... --contact ... --note ... --date ...]` → `applications` row, status `applied`, `next_follow_up_at` = 5 business days later. Works from `approved` (a tailored resume) and from `shortlisted` (I used my own resume).
**Acceptance criteria**
- [ ] Follow-up date skips weekends (tested)
**Out of scope:** Reminders (E12).

### S9.4: Safety guardrail tests · 2 pts · Agent · depends on S9.2, S6.2
**What this is:** Automated tests that keep the "nothing gets sent or submitted for you" promise, even as the code grows.
**Scope**
- A test that scans the source code for forbidden patterns (form-submission libraries, POSTs to job-board domains, LinkedIn automation) and fails if found.
- A test that the notifier can only send to `DIGEST_TO`.
- A test that no real profile or labels file is tracked by git (Hard rule 8).
- A test that a resume can't be downloaded until it has passed the fact check and been approved.
- A short "Safety" section in the README describing these guardrails.
**Acceptance criteria**
- [ ] Guardrail tests run in CI
**Out of scope:** —

---

## E10: Ship v1: stats, docs, portfolio
**Goal:** Make the project understandable and impressive to someone seeing it for the first time.

### S10.1: Stats command · 2 pts · Agent · depends on S6.4
**What this is:** A quick report on how the system is doing: cost, volume and where good jobs come from.
**Scope:** `talent-radar stats [--days 30]`: LLM cost per day and per stage, jobs per source, apply-rate by source, shortlist/apply rate by `companies.discovered_via`, error rate, average score, watchlist size by `poll_tier`.
**Acceptance criteria**
- [ ] Tested on seeded data; prints readable tables
**Out of scope:** Charts.

### S10.2: README & architecture · 2 pts · Agent · depends on all v1 stories
**What this is:** The front page of the repo.
**Scope:** What it does, a Mermaid architecture diagram, safety guardrails, privacy (what's git-ignored and why), setup steps (including copying the example profile files), command reference, eval results tables with sample sizes and intervals, cost per day, and what's next.
**Acceptance criteria**
- [ ] A new reader can set it up from the README alone
**Out of scope:** —

### S10.3: Portfolio write-up · 1 pt · Daniel · depends on S10.2
**What this is:** A short case study for your portfolio site (problem → design → hardest decision → eval results → what you learned). The fabrication verifier is the headline.
**Acceptance criteria**
- [ ] Published on your site with a link to the repo, and the repo linked from your resume

---

# Phase v2

## E11: Embedding-based duplicate detection
**Goal:** Recognize the same job posted on different boards (like the Makai role that appeared on 10 sites).

### S11.1: Embeddings for jobs · 2 pts · Agent · depends on S3.1, S1.1
**What this is:** Turns each job description into a vector so similar postings can be compared.
**Scope:**
- Migration adding `jobs.embedding` as `vector(<dim>)`, with the dimension written into the migration for the chosen `EMBEDDING_MODEL` (not read from settings). Switching models later means a new migration and re-embedding.
- Embedding client (logged like LLM calls and covered by the budget limit), compute for jobs missing one, store in `jobs.embedding`, HNSW index.
**Acceptance criteria**
- [ ] Migration applies and rolls back cleanly
- [ ] Only computed once per job; cost logged
- [ ] A clear error if the model's output dimension doesn't match the column
**Out of scope:** Matching.

### S11.2: Fuzzy duplicate matching · 2 pts · Agent · depends on S11.1
**What this is:** Links near-identical postings to one main ("canonical") job, so you only see and score them once.
**Scope:** Within the same normalized company, similarity above the threshold (from config) → set `canonical_job_id`; duplicates skip scoring; record all sources a job appeared on.
**Acceptance criteria**
- [ ] Tests with fixture embeddings; the digest shows "also posted on: …"
**Out of scope:** —

### S11.3: Duplicate-detection eval · 2 pts · Agent · depends on S11.2
**Scope:** 40+ labeled pairs (duplicate / not); precision and recall across thresholds; recommended threshold saved to results.
**Acceptance criteria**
- [ ] `talent-radar eval dedupe` prints a threshold table

## E12: Gmail (read-only) & follow-up tracking
**Goal:** Catch jobs from alert emails, notice replies, and remind you when follow-ups are due.
**Sequencing:** Build **S12.1–S12.2 right after E16** (milestone M2.6), before Hacker News — alerts catch Workday and other ATSs discovery cannot. Leave **S12.3–S12.4** until after you are marking applications (post E9 / M5).

### S12.1: Gmail read-only connection · 2 pts · Agent + Daniel · depends on S0.2
**What this is:** Lets Talent Radar *read* (never send) specific emails in your inbox.
**Scope:** Google OAuth with the `gmail.readonly` scope only; token stored locally and git-ignored; `talent-radar gmail auth` and `gmail test`. Daniel creates the Google Cloud OAuth client.
**Acceptance criteria**
- [ ] A test asserts the requested scope is exactly `gmail.readonly`
**Out of scope:** Sending mail.

### S12.2: Ingest job-alert emails · 3 pts · Agent · depends on S12.1, S3.1, S5.3
**What this is:** Reads alert emails from BuiltIn, Wellfound, etc. and adds those jobs to the pipeline.
**Scope:** Gmail query by label or sender (configurable); extract job links and details (parsers where the format is stable, LLM fallback); `source="email:<sender>"`; track processed message IDs. Jobs go through the same hard filters and scoring as board jobs (`company_id` null unless the company is already on the watchlist).
**Acceptance criteria**
- [ ] Fixture tests on saved sample emails; no message processed twice
- [ ] A matching alert job can be scored without creating a `companies` row
**Out of scope:** Auto-adding alert companies to the watchlist (optional later).

### S12.3: Reply detection · 3 pts · Agent · depends on S12.1, S9.3
**What this is:** Notices when a company or recruiter replies about one of your applications.
**Scope:** Match incoming emails to `applications` by contact email or domain, company name and thread; update `last_contact_at` and status `replied`; flag uncertain matches for you to confirm.
**Acceptance criteria**
- [ ] Tests for a confident match, an uncertain match, and no match
**Out of scope:** LinkedIn messages (not accessible; you log those manually with `talent-radar contact log`).

### S12.4: Follow-up reminders · 2 pts · Agent · depends on S12.3
**What this is:** The digest lists applications that have gone quiet for 5–7 business days, with a draft nudge for you to send yourself.
**Scope:** Due-follow-up query; digest section; a short draft follow-up (verified with the same fact rules); a limit of one nudge per contact unless you override it.
**Acceptance criteria**
- [ ] Holiday-aware option (configurable dates); tests for due/not-due logic
**Out of scope:** Sending.

## E13: Outreach drafts
### S13.1: Outreach message drafts · 3 pts · Agent · depends on S8.5
**What this is:** Drafts a short, specific LinkedIn note or email to a recruiter or engineer for a shortlisted job. You send it yourself.
**Scope:** Variants: connection note (under 300 characters), follow-up DM, recruiter email. Same `source_ids` + verifier pipeline as resumes; character-limit check; stored as `drafts` (`type=outreach`); shown on the jobs page.
**Acceptance criteria**
- [ ] The connection note is always under 300 characters
- [ ] Verifier blocks unsupported claims (test cases from E8 reused)
**Out of scope:** Finding contacts automatically or sending anything.

### S13.2: Contact log · 2 pts · Agent · depends on S9.3
**Scope:** `talent-radar contact log <job_id> --name --channel --note` for LinkedIn conversations the system can't see; feeds follow-up reminders.
**Acceptance criteria**
- [ ] Logged contacts appear in follow-up calculations

## E14: Web UI

### S14.0: Jobs page · 3 pts · Agent · depends on S6.3, S9.3
**What this is:** A page on my Mac where I shortlist jobs and mark them applied with buttons, instead of copying job numbers into commands. Built early, before E8; resumes join it in S14.5 and S9.1–S9.2.
**Scope**
- `talent-radar web` starts a FastAPI app and opens it in the browser.
- Tabs for Matches, Shortlisted and Applied, with a minimum score filter. Each job shows its score, decision, reason, caveats, locations and a link to the posting.
- Shortlist button with an optional note. Mark applied button with a date (default today) and optional channel, contact and note.
- Not interested button that asks first, then moves the job to `closed` for good (added 2026-12-29).
- Matches are in the digest's order (S6.6): newer age groups first, then `apply` before `maybe`, then a mix of recency and score.
- Server-rendered Jinja templates with a little JavaScript. Buttons send JSON and call the functions in `pipeline/tracking.py`.
- New dependencies: `fastapi`, `uvicorn` (approved 2026-12-29).
**Safety**
- Listens on `127.0.0.1` only. Rejects requests with an unknown `Host`, and changes that come from another site's `Origin`.
- Text from postings is always escaped, and only `http(s)` URLs become links.
**Acceptance criteria**
- [ ] Endpoint tests for listing, shortlisting and marking applied, including a refused status change shown as a friendly message
- [ ] Tests that a foreign `Host` or `Origin` is rejected and nothing is saved
- [ ] No button that submits an application
**Out of scope:** Draft review, stats, phone access, login, hosting.

### S14.5: Generate and download a resume · 3 pts · Agent · depends on S14.0, S8.8
**What this is:** A button on a job that writes a tailored, fact-checked resume, and one that approves and downloads it. Nothing is generated unless I ask.
**Scope**
- **Generate resume** on jobs in Matches and Shortlisted. A `scored` job is shortlisted first. It calls the same function as `talent-radar tailor`.
- A form first shows the rough cost and takes an optional note on what to lead with.
- It runs in the background, and the card shows the current step: drafting, checking, fitting the page. Only one draft at a time, so a double click doesn't pay twice; other jobs wait their turn.
- When it's done, the card shows what was replaced, dropped or flagged, the page count, and a preview of the PDF with a DRAFT watermark.
- **Approve and download** marks the draft and job `approved`, saves the PDF to `output/resumes/<job ID>-<company>-<title>.pdf` and downloads it as `<my name>_Resume_<company>.pdf`. The rules and page count are checked again first. An approved resume can be downloaded again.
- **Generate again** starts a new one. The old draft, even an approved one, is kept until the new one is saved, then marked `rejected` (replaced).
- Shortlisted also shows `approved` jobs, with their state. (`draft_ready` jobs, and **Mark applied** on them, were done in S8.5.)
- Clear messages when the daily budget is used up (scoring shares it), the posting has closed, or drafting failed.
**Acceptance criteria**
- [ ] FakeLLM endpoint tests: generate, progress, approve and download, generate again
- [ ] A second request while a draft is running starts nothing
- [ ] No download before approval, and no approval before the fact check passes or while the resume is over one page
- [ ] If the server stops or drafting fails, the job keeps its status and earlier draft, and can be tried again
- [ ] Same `Host` and `Origin` checks as S14.0; no button that submits an application
**Out of scope:** Changes view (S9.1), editing and rejecting (S9.2), generating for several jobs at once.

### S14.4: Stats page · 1 pt · Agent · depends on S14.0, S10.1
**Scope:** Simple charts for cost per day, jobs per source and eval results.

---

# Phase v3 (optional)

## E15: MCP server
### S15.1: Read-only MCP tools · 2 pts · Agent · depends on E9
**What this is:** Lets you ask Claude or Cursor things like "what are today's best matches?" using Talent Radar as a tool.
**Scope:** MCP server exposing `search_jobs`, `get_job`, `get_assessment`, `get_draft`, `get_stats`.
**Acceptance criteria**
- [ ] Works from Claude Desktop or Cursor with documented config

### S15.2: Draft tools behind approval · 2 pts · Agent · depends on S15.1
**Scope:** `shortlist_job`, `request_tailored_resume`; results go into the normal approval queue; no tool can approve, apply or send.
**Acceptance criteria**
- [ ] Tests confirm no MCP tool changes a job to `approved` or `applied`
