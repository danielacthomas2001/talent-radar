# Architecture

How Talent Radar works **as built**, covering epics E1–E5, S6.1–S6.4, S6.6, S8.1–S8.5, S8.8, S9.3, S14.0, S14.5, S16.1 and S16.2. Read this before exploring the code.

- `PROJECT_PLAN.md`: what we're building and why, including the hard rules
- `BACKLOG.md`: the stories
- `README.md`: setup and commands
- This file: what exists today, where it lives, and what will surprise you

Last checked against the code on 2027-01-01 (after S16.2). If a story changes something described here, update this file in the same commit. If this file and the code disagree, the code is right.

## Status

| Epic | State | Where |
|---|---|---|
| E1 Data model | Built | `db/` |
| E2 Job ingestion | Built | `sources/`, `pipeline/ingest.py`, `pipeline/dedupe.py` |
| E3 LLM foundation | Built. Used by `score` | `llm/`, `tests/fakes.py` |
| E4 Hacker News | **Not started**; see [E4](#e4-hacker-news-not-built) for the plan and open questions | – |
| E5 Profile, filters & scoring | Built | `profile.py`, `pipeline/filters.py`, `pipeline/assess.py`, `pipeline/fit.py` |
| E6 Digest, shortlisting & scheduling | Built. S6.5 (turning on the schedule) is Daniel's | `pipeline/digest.py`, `render/templates/`, `notify/`, `pipeline/tracking.py`, `pipeline/daily.py`, `scripts/daily_run.sh` |
| E8 Tailored resume | Schemas, base resume, PDF, tailoring, fact check and one-page fit built (S8.1–S8.5, S8.8) | `resume.py`, `pipeline/tailor.py`, `pipeline/verify.py`, `pipeline/factcheck.py`, `pipeline/onepage.py`, `pipeline/drafts.py`, `render/pdf.py`, `render/templates/resume.html.j2` |
| E14 Web UI | Jobs page built (S14.0), with generating, approving and downloading resumes (S14.5). Editing them is S9.2 | `web/` |
| E16 Company discovery | Loading candidates (S16.1), checking their boards (S16.2) and the functions that promote or reject them (S16.3) built. The Companies page that calls those (S16.7) is not | `discover/` |

Paths are relative to `src/talent_radar/` unless they start with a top-level folder such as `config/` or `tests/`.

The working commands are `ingest`, `detect-ats`, `profile check`, `score`, `digest`, `run`, `shortlist`, `jobs list`, `tailor`, `mark-applied`, `render-base`, `web`, `discover candidates` and `discover probe`. Every other command in `cli.py` prints "not implemented". `prompts/` holds `assess_v1.md`, `tailor_v1.md`, `verify_v1.md` and `rewrite_v1.md`. `render/templates/` holds the digest and resume templates. The real `profile/experience_bank.yaml` and `profile/base_resume.yaml` are git-ignored; only the fictional examples are committed.

## Overview

```mermaid
flowchart TD
    yaml["config/companies.yaml<br/>seed list"] -->|import_seed_companies| companies[(companies)]
    companies -->|highest priority first| ingest["pipeline/ingest.py<br/>run_ingest"]
    boards["Greenhouse / Lever / Ashby<br/>public APIs"] --> http["sources/http.py<br/>HttpClient"]
    http --> adapters["sources/*.py<br/>fetch + normalize"]
    adapters -->|JobPosting| ingest
    ingest -->|"dedupe key, upsert"| jobs[(jobs)]
    ingest --> runs[(runs)]

    jobs -.-> future["filter, score, tailor<br/>E5 onwards"]
    hn["Hacker News thread<br/>E4"] -.-> jobs
    future -.-> llm["llm/client.py<br/>LLMClient"]
    hn -.-> llm
    llm --> calls[(llm_calls)]
    llm --> anthropic["Anthropic API"]
```

Solid lines are built. Dotted lines are planned.

### Where to look

| To change… | Go to |
|---|---|
| Settings, data file paths, seed list validation | `config.py` |
| Commands | `cli.py` |
| Tables and enums | `db/models.py`, plus a migration in `db/migrations/versions/` |
| Allowed status changes, job upsert | `db/repository.py` |
| Retries, request pacing, HTTP cache | `sources/http.py` |
| How one ATS maps to our fields | `sources/greenhouse.py`, `lever.py`, `ashby.py` (API details are in each docstring) |
| HTML and location cleaning | `sources/text.py` |
| What an ingest run does | `pipeline/ingest.py` |
| Duplicate keys | `pipeline/dedupe.py` |
| LLM retries, budget, logging | `llm/client.py` |
| Anthropic-specific code | `llm/providers.py` |
| Model prices | `config/llm_prices.yaml`, `llm/cost.py` |
| Experience bank schema and loading | `profile.py`, `profile/experience_bank.example.yaml` |
| What a resume holds, and what must come from the bank | `resume.py`, `profile/base_resume.example.yaml` |
| Hard filters and location grouping | `pipeline/filters.py` |
| What the model is asked about a job | `prompts/assess_v<N>.md` |
| How resumes are written | `prompts/tailor_v<N>.md`, `pipeline/tailor.py` |
| Score weights, cutoffs and apply / maybe / skip rules | `pipeline/fit.py` |
| What a scoring run does | `pipeline/assess.py` |
| Which jobs the digest shows | `pipeline/digest.py` |
| Shortlisting, closing, applications and `jobs list` | `pipeline/tracking.py` |
| Which jobs each tab of the jobs page shows | `web/listing.py` |
| The jobs page's endpoints and safety checks | `web/app.py`, `web/server.py` |
| How the jobs page looks and behaves | `web/templates/jobs.html.j2`, `web/static/` |
| How the digest is sent | `notify/email.py`, `notify/webhook.py`, `notify/deliver.py` |
| The daily run and what counts as a failed stage | `pipeline/daily.py` |
| The 8:00 schedule | `scripts/daily_run.sh`, `config/launchd/`, `Makefile` |
| How the resume PDF looks | `render/templates/resume.html.j2`, `render/fonts/` |
| How company lists are read and merged | `discover/candidates.py` |
| How a candidate's board is found and checked | `discover/probe.py` |
| Which candidates can join the watchlist, and their priority | `discover/promote.py` |
| How the digest looks | `render/templates/digest.html.j2`, `digest.md.j2` |

### Shared foundations (E0)

- **Settings:** `get_settings()` is cached for the process. Only `DATABASE_URL` is required. Data files are always located through paths on `Settings`.
- **Sessions:** `session_scope()` commits on success and rolls back on any exception. Library code only calls `flush()`; the caller decides when to commit.
- **Logs:** JSON lines on stderr. Fields passed with `extra=` appear in the output.

## E1: Data model

```mermaid
erDiagram
    companies |o--o{ jobs : "company_id (set null)"
    jobs |o--o{ jobs : "canonical_job_id (set null)"
    jobs ||--o{ assessments : cascade
    jobs ||--o{ drafts : cascade
    jobs ||--o{ applications : cascade
    jobs ||--o| labels : cascade
    jobs |o--o{ llm_calls : "job_id (set null)"
    runs |o--o{ llm_calls : "run_id (set null)"
```

The labels show what happens when the parent row is deleted. `llm_calls` rows survive so that cost history does too.

| Table | Holds | Written today? |
|---|---|---|
| `companies` | The watchlist. Unique on (`ats_type`, `ats_slug`) | Yes, by ingest. `promote_candidate()` adds rows once S16.7 calls it |
| `jobs` | One posting from one source. Unique on (`source`, `source_job_id`) | Yes, by ingest |
| `runs` | One row per pipeline run, with counts and errors | Yes, by ingest, `score`, `digest`, `run` and `discover probe` |
| `llm_calls` | One row per LLM attempt | Yes, by `score` and `tailor` |
| `assessments` | Evidence, score and decision per scoring. Several rows per job after `--rescore` | Yes, by `score` |
| `applications` | Applications I made myself | Yes, by `mark-applied` |
| `drafts` | Tailored resumes with their fact-check report | Yes, by `tailor` and the jobs page |
| `labels` | Eval labels | No (E7) |
| `discovery_candidates` | Companies that could join the watchlist. Unique on `website_domain` | Yes, by `discover candidates` and `discover probe` |

**Conventions**
- Enum-like columns are `VARCHAR` with a `CHECK` constraint, and mostly `StrEnum`s in Python. Adding a value means changing the enum *and* writing a migration.
- Timestamps are timezone-aware. Costs are `NUMERIC(12, 6)`.
- Migrations: `0001` pgvector extension, `0002` companies and jobs, `0003` everything else, `0004` evidence and decision reasons on `assessments`, `0005` discovery candidates, `0006` their probe results, `0007` `companies.team_size`.

### Job status

`transition_status()` in `db/repository.py` is the only way to change an existing job's status. It checks `ALLOWED_TRANSITIONS`, which copies the table in `PROJECT_PLAN.md` §4, and raises `InvalidTransition` otherwise. `closed` is terminal, and `duplicate` can only go back to `new`.

Two separate ideas are easy to confuse:
- **`jobs.is_active`**: is the posting still on the company's board? Ingest maintains this.
- **`status = closed`**: *I'm* done with this job. Ingest never sets this, even though its summary has a count named `closed` (jobs that went inactive).

`upsert_job()` refreshes posting fields and `last_seen_at`. It never touches `status`, `status_reason`, `first_seen_at` or `canonical_job_id`.

## E2: Job ingestion

### What `talent-radar ingest` does

1. Creates a `runs` row.
2. Upserts `config/companies.yaml` into `companies`, as pinned rows.
3. Loads **every** company, highest `priority` first. `poll_tier` is stored but ignored until S16.4.
4. For each company:
   1. Picks the adapter for its `ats_type` and calls `fetch()`.
   2. Normalizes and stores each job (see below).
   3. Marks its active jobs that are missing from the response `is_active = false`.
   4. Sets `last_polled_at`.
5. Reopens live duplicates whose original has closed (see below).
6. Saves counts and errors on the `runs` row and prints a summary.

**Storing a job:**

| Situation | Result |
|---|---|
| New, and no usable match from another source | Inserted as `new` |
| New, and its `dedupe_key` matches a usable job from a *different* source | Inserted, then moved to `duplicate`, with `canonical_job_id` set to the earliest one |
| Seen before | Fields refreshed, status unchanged. Counted as `updated` only if the description changed |
| Seen before but inactive | Active again, counted as `reactivated` |

A match is *usable* if it is still active or I've acted on it (`ACTED_ON_STATUSES`: `shortlisted` or later, including `closed`). After all companies are polled, `_reopen_orphaned_duplicates()` applies the same rule to existing duplicates. A live duplicate whose original is no longer usable is pointed at another usable match, or goes back to `new` if there is none (counted as `reopened`).

`dedupe_key` is company, title and location, lowercased with punctuation removed. `description_hash` is a SHA-256 of the cleaned description.

**When something fails:**

| Failure | Effect |
|---|---|
| A company's fetch fails | Logged in `runs.errors`. Its jobs and `last_polled_at` are untouched, and the run continues |
| One job is malformed, or the database rejects it | That job is skipped and logged (each job has its own savepoint). It still counts as present on the board, so it isn't marked inactive |
| An exception escapes, or the database connection is lost | The whole run rolls back (see [Gotchas](#gotchas)) |

### Adapters

Every source implements `SourceAdapter` (`sources/base.py`): `fetch() -> list[RawJob]`, then `normalize(raw) -> JobPosting`. An adapter handles one company's board. `fetch()` raises `HttpError` on a bad response, and `normalize()` raises `ValueError` on a malformed job.

| | Greenhouse | Lever | Ashby |
|---|---|---|---|
| `posted_at` | `first_published`, else `updated_at` | `createdAt` | `publishedAt` |
| Remote type | Guessed from the location text | `workplaceType`, else guessed | `workplaceType`, else guessed |
| Salary kept | First USD range | USD, annual only | First USD annual salary |
| Quirk | HTML is escaped twice | Description is split across several fields | Unlisted jobs are skipped |

`jobs` has no currency or pay-period column, so pay that isn't in USD (or, for Lever and Ashby, isn't annual) is dropped rather than stored wrongly.

**To add an ATS:** write the adapter, add it to `default_adapter_factory()`, extend `ATSType` in `config.py`, write a migration for the `companies.ats_type` check, and add its URL patterns to `detect_ats.py`.

### HTTP client

All source requests go through `HttpClient`:
- Up to 3 retries on 429, 500, 502, 503, 504 and connection errors, with exponential backoff. Honors a numeric `Retry-After`.
- At least 1 second between requests to the same host (configurable).
- Optional disk cache for GET requests, off unless `HTTP_CACHE_DIR` is set.
- After the last retry a bad response is *returned*, not raised, so callers must check `status_code`.

### Seed list and `detect-ats`

`config/companies.yaml` is only the seed; the `companies` table is what gets polled. On re-import, leaving out `notes` or `priority` keeps the database value.

`detect-ats <url>` looks for a supported board in the URL, then in the page's links. It confirms each match against the board's API and prints YAML to paste into the seed list. `detect_ats()` raises `HttpError` when a page or board can't be read, so an empty list always means "no supported board".

## E3: LLM foundation

### How a call works

```mermaid
flowchart TD
    start["complete_structured(prompt, schema, stage=…)"] --> model["Pick the stage's model and price"]
    model --> budget{"Today's spend + worst case<br/>over the limit?"}
    budget -->|yes| exceeded["BudgetExceeded<br/>no call made"]
    budget -->|no| call["Provider call<br/>native JSON schema"]
    call --> log["Log the attempt<br/>tokens, cost, latency"]
    log --> valid{"Usable?"}
    valid -->|yes| done["Validated Pydantic object"]
    valid -->|"invalid, first time"| retry["Add the validation error<br/>to the prompt"]
    retry --> budget
    valid -->|"invalid twice, cut off or refused"| failed["LLMOutputError"]
```

Use `build_llm_client(settings, call_logger, max_cost_usd=…)` to get a client. `complete_text()` works the same way but has no validation, retry or `system=` prefix.

**What callers need to handle**

| Exception | Meaning | Expected response |
|---|---|---|
| `BudgetExceeded` | The call could pass the limit, so it wasn't made | Stop the stage cleanly; leave remaining jobs in `new` |
| `LLMOutputError` | The output is unusable | Mark that job `errored` and continue |
| `ConfigError` | Missing model, price or API key | Let it stop the run |

Provider errors, such as network failures, are logged and re-raised unchanged.

### The pieces

- **Stages:** `extract`, `assess`, `tailor`, `verify`. Each uses `LLM_MODEL_<STAGE>`, falling back to `LLM_MODEL_DEFAULT`. Every model needs an entry in `config/llm_prices.yaml`.
- **Provider:** Anthropic only. `LLM_PROVIDER=openai` and the `LLM_VERIFY_PROVIDER` / `LLM_VERIFY_API_KEY` settings exist but raise `ConfigError` when used.
- **Budget:** checked before every attempt, retries included. The worst case assumes a full-length answer (8,192 tokens, or 16,000 for `tailor`, thinking included) and no cache hit. Calls in progress on other threads count at their worst case until their real cost is logged. The day resets at local midnight.
- **Caching:** put text shared by many calls, such as the profile, in `system=`. It is sent first and marked for Anthropic's cache. Anything that varies per job goes in `prompt`.
- **Logging:** `CallLogger` is passed in: `DbCallLogger` for real use, `MemoryCallLogger` in client tests. The API key is redacted from logged errors.
- **Prompts:** `load_prompt("assess")` returns the highest version of `prompts/assess_v<N>.md`. `.render(**values)` fills the placeholders and fails if one is missing. Store `.prompt_version` (e.g. `assess_v1`) with results. Write literal braces as `{{` and `}}`.

### Testing LLM code

Use the `fake_llm` fixture from `tests/fakes.py`. It replaces what `build_llm_client()` returns, so pipeline code must get its client from there.

```python
fake_llm.set_response("assess", {"fit_score": 80})                  # same answer every time
fake_llm.set_response("assess", [first_answer, LLMOutputError("bad")])  # in order; the last one repeats
```

## E4: Hacker News (not built)

No Hacker News code exists. This section is the plan from `BACKLOG.md` plus what the current code implies. It is scheduled near the end of v1, after E16 and the E12 alert emails.

**Plan**
- **S4.1:** find the latest `whoishiring` thread, download its top-level comments and store them, skipping any already stored.
- **S4.2:** use the `extract` stage to turn each comment into zero or more roles, with one `JobPosting` per role.

**Already in place**
- `jobs.company_id` can be null, with the name in `company_name`.
- `source` is free text, so `"hn"` needs no migration. Role IDs will be `<comment_id>:<n>`.
- Closing missing jobs works per company, so it can't touch Hacker News jobs.
- The `extract` stage and its model setting exist.

**To settle before starting**
1. **One comment can hold several roles**, but `SourceAdapter.normalize()` returns exactly one `JobPosting`. Either the protocol changes or extraction happens before it.
2. **`run_ingest()` loops over companies**, and `_store_posting()` requires one. Hacker News needs its own entry point and a way to store jobs without a company.
3. **Raw comments have no table.** Storing them needs a migration or a file store.
4. **Commits:** extraction costs money, so it can't share ingest's single transaction (see [Gotchas](#gotchas), "Transactions").

## E5: Profile, filters & scoring

`talent-radar score` filters and groups new jobs, then scores the ones that pass.

### Experience bank

`load_profile()` reads `PROFILE_PATH` (default `profile/experience_bank.yaml`) through `Settings`. If that file is missing, the error tells you to copy `profile/experience_bank.example.yaml`. Tests load the example file only.

| Item | ID rule | Notes |
|---|---|---|
| Experience, project, education | lowercase slug (`northwind`) | Dates look like `Oct 2025 – Present` or `Jun 2023 – Aug 2023`. Education and projects also accept `Dec 2024` or `Fall 2023` |
| Fact | `section.slug`, prefix must match the parent id | `all_facts()` returns experience, project, and education facts |
| Skill | `skill.slug` | Optional `evidence` lists fact IDs; unknown IDs fail validation |

Tiers are derived, not stored on each fact:

| Where the fact lives | Tier |
|---|---|
| `experience` | `professional` |
| project with `kind: personal` | `personal` |
| project with `kind: class`, or `education` | `academic` |

A skill's tier is the strongest evidence tier (`professional` > `personal` > `academic`). A skill with no evidence is valid; `profile check` prints a warning.

`get_fact()`, `get_skill()` and `all_facts()` are the lookup helpers later stages should use.

**Fields only resumes use** (S8.1) are optional, so a bank without them still scores jobs. None of them reach the scoring prompt.
- Contact details, `location`, project `dates`, `coursework` and skill `group` are for the page.
- `note`, `status` and `do_not_claim` limit what may be claimed. `tailor` puts them in its prompt; `verify.py` checks `status` and `do_not_claim`, but not `note`. `Fact.status` falls back to its project's; an entry's `note` isn't copied onto its facts.
- `never_mention` holds confidential names, as text or `{term, case_sensitive}`. Read it with `confidential_terms()`. Don't put it in a prompt, log or error. It is left out of the bank's `repr`.

### Hard filters

`run_filters()` loads active `new` jobs and applies rules in this order: title, location, `exclude_phrases`, clearance, sponsorship, seniority, salary. The first failure wins. Failures become `filtered_out` with `status_reason` = `rule: reason`. Rules are conservative: a years range, a missing salary, or a location that names no specific place lets the job through.

- Title keywords match whole words or phrases, so `intern` does not catch `Internal`. A multi-word `title_include` phrase is removed before `title_exclude` runs, so excluding `staff` still keeps `Member of Technical Staff`. Exclude `sales engineer`, not `sales`, or titles like `Forward Deployed Engineer (Post-Sales)` are lost.
- Location uses `preferences.locations`. A named place that matches none of them fails, including Stockholm, Singapore and Bellevue. Bare `Remote`, `United States`, `N/A` and blank pass. `CA` counts as California in `Menlo Park, CA` and `US-CA-Menlo Park`, and as Canada in `Toronto, CA` and `CA-Ontario-Toronto`. Bare `NY` does not count as New York City.
- Clearance fails only when it must already be held (`Active TS/SCI clearance`). "Or willing to obtain", a plus, or a "What we value" section passes. A profile whose `work_authorization` mentions a clearance skips the rule.
- Years: `8+ years` in a requirements section fails when `max_years_required` is 4. Only wording on the same line can soften it. A range, "preferred", or "or equivalent" passes. Soft lead-ins such as "ideally" or "you might thrive" let a requirement one year over the max pass. "15+ years ago" is ignored as company history.
- Salary drops a job only when `salary_max` is at least 20,000 and below `min_base_salary`. A max under 20,000 is treated as unknown, because Greenhouse hourly pay can be stored as if it were annual.
- After filtering, jobs with the same company, the same normalized title and similar descriptions (at least 0.85 by word) are grouped. The earliest `first_seen_at` stays `new`; the others become `duplicate`. A new posting also joins a matching job that is already scored and live, or that I acted on, so a city added later isn't scored again.

`talent-radar score --dry-run` prints per-rule counts and writes nothing. `--refilter` moves active `filtered_out` jobs back to `new` first.

### Fit scoring

**The model reports evidence; code decides.** `run_scoring()` in `pipeline/assess.py` sends one job per call. The model returns `JobEvidence`: requirements (met / partial / missing, with fact IDs), years requested, blockers, role family, level and red flags. It is never asked for a score. `pipeline/fit.py` then does two things, with no LLM or database:

1. **`check_evidence()`** drops what can't be traced. Unknown fact IDs go, and a requirement left with none becomes `missing`. `met` backed only by academic facts becomes `partial`. A blocker is ignored unless its quote is in the posting, and so is a number of years that isn't. A cited skill ID is replaced by its evidence facts.
2. **`score_evidence()`** computes the score (0 to 100) and the decision.

| Part of the score | Points |
|---|---|
| Requirements, weighted 3 for `must` and 1 for `nice`; `partial` counts half | up to 65 |
| Role family | 0 to 20 |
| Below senior level | 10 |
| Open to the first city in `preferences.locations` | 5 |

| Decision | When |
|---|---|
| `skip` | Any blocker; 6+ years; security, research, hardware, legal or IT support; score below 50 (below 70 at 5 years) |
| At most `maybe` | 3 to 5 years, even if only preferred; senior in practice; infrastructure or identity; public sector |
| `apply` | Score of 70 or more and none of the above |

These rules and numbers are personal and live as constants in `fit.py`. They were set from 30 hand-labeled jobs, so treat them as provisional until the E7 eval. `assessments.evidence` keeps the checked evidence, so a new weight or cutoff can be applied without calling the model again (no command does this yet).

**Run behavior**
- Order: company `priority`, then newest `posted_at` (else `first_seen_at`). Jobs with no company come last.
- `SCORE_CONCURRENCY` jobs (default 5) are scored at once. Worker threads only call the LLM; the main thread does all database work, and `_BufferedCallLogger` carries the call records across. The first job runs alone so the others can reuse the cached profile.
- When a run stops early, or on Ctrl+C, calls in progress are finished and saved. A second Ctrl+C doesn't save them.
- Each job is committed on its own. Filter and scoring results share one `runs` row, including `total_cost_usd`.
- `LLMOutputError` marks the job `errored`. `--retry-errored` moves those back to `new` before filtering.
- `BudgetExceeded` ends the run and leaves the rest `new` (`counts.budget_reached`).
- Provider failures (network, bad key) leave the job `new`. Three in a row end the run.
- `--rescore` adds a new assessment and keeps the old one. If it fails, the job stays `scored`.

The prompt file has two parts split by `<!-- job -->`. The first (instructions, facts, skills) is the same for every job and cached. The candidate's name is not sent. Scores vary between identical runs by about 6 points on average, so borderline jobs can change decision.

## E6: Digest

`talent-radar digest` builds the digest, sends it to me, and records it. `--preview` prints the Markdown version and stops there.

- **`build_digest()` only reads.** Call `record_digest()` after the digest is delivered. It adds a `runs` row of kind `digest` with the shown job IDs in `counts.job_ids`, so previews and failed sends don't use up jobs.
- **Jobs:** active, status `scored`, latest assessment not `skip`, and not in an earlier digest. Jobs posted over 90 days ago go below all newer ones, and those over a year old go last (`AGE_CUTOFFS_DAYS`). None are hidden, because some companies keep one posting up for years. In each age group `apply` comes before `maybe`, and within each the order mixes recency and score: `60 × 0.5^(days since posted / 14) + 0.4 × score` (constants in `digest.py`). A job with no posting date uses `first_seen_at`. Jobs beyond `DIGEST_TOP_N` are counted and stay eligible for the next digest.
- **Shown once:** a job never comes back, even if `--rescore` raises its score.
- **Reason:** the first sentence of the assessment's `reasoning`. `decision_reasons` appear as a note.
- **Filter counts** are summed from `score` runs started since the last digest. `--refilter` runs count the same jobs again.
- **The budget note** follows the latest scoring run that finished. A killed run never saves its scoring counts.
- **Rendering:** `render_html()` escapes everything. `render_markdown()` escapes Markdown characters in job text. Only `http(s)` URLs become links.

**Sending** (`notify/`)
- `notifiers_for(settings)` builds the channels in `DIGEST_CHANNEL` and checks all their settings, so a missing one stops the command before anything is sent. `send_digest()` does the rest. The daily run uses both.
- **One successful channel is enough** for the digest to be recorded. The failed one is reported, not retried, and the command exits with 1.
- **No automatic retries**, because a timeout doesn't say whether the message arrived.
- **Email:** always encrypted, with the server's certificate checked. Headers hold no text from postings.
- **Webhook:** Discord only. Long digests are split between jobs. If a later message fails, the digest isn't recorded (unless email worked), so the first jobs repeat next time.
- **The webhook URL is a secret,** and `httpx` logs every URL at INFO. `DiscordNotifier` silences those logs while it sends, which is why it doesn't use `HttpClient`.

### Daily run (S6.4)

`talent-radar run` calls `run_daily()`: ingest, then filters and scoring, then the digest. Each stage has its own session, and a failure is recorded instead of raised, so the next stage still runs. The command exits with 1 if any stage failed.

**What counts as a failed stage**

| Stage | Failed when |
|---|---|
| ingest | It crashes, or no company could be checked. If only some fail, the digest has a note but the stage is `ok` |
| score | It crashes, or stops early because LLM calls keep failing. Reaching the budget isn't a failure |
| digest | It crashes, its settings are incomplete, or any channel fails, even if another one worked |

- **`run_ingest()` and `run_scoring()` don't raise** when every board is unreachable or the provider is down, so `run_daily()` checks their results.
- **Problems go at the top of the digest** (`Digest.problems`). A crash shows only the error's type, because its text could hold a secret; the log has the rest. `ConfigError` messages are shown in full.
- **`runs`:** the stages keep their own rows, which the digest depends on. One more row of kind `run` holds the outcomes, and its `total_cost_usd` repeats the score row's, so don't add them up.
- **Ctrl+C while scoring** saves the calls in progress and sends no digest.
- **No database, no digest.** `scripts/daily_run.sh` starts Docker and the database first and logs a failure.
- `poll_tier` is still ignored (S16.4).

### Shortlisting

- `shortlist` takes several IDs. Problems are reported at the end, the other jobs are still saved, and the command exits with 1.
- **The note is stored in `status_reason`,** which the next status change overwrites. For a job shortlisted from `filtered_out`, it replaces the filter reason.
- **Nothing undoes a shortlist.** From `shortlisted` a job can only move forward or be closed.
- `jobs list` hides postings that have left the board. `--status` includes them, marked `(off board)`.

### Applications (S9.3)

- `mark-applied` only records what I did. It adds an `applications` row and moves the job to `applied`.
- It works from `approved` and `shortlisted`. A `scored` or `filtered_out` job passes through `shortlisted` first.
- Running it again on an `applied` job updates the details given. A new `--date` also moves the follow-up date.
- The shortlist note becomes the application's note unless `--note` is given. `status_reason` then holds a summary of the dates, for `jobs list`.
- Follow-up dates skip weekends but not public holidays. Nothing reminds me yet (E12).

## E8: Resumes (S8.1–S8.5, S8.8)

```mermaid
flowchart LR
    base["base_resume.yaml"] -->|build_base_resume| resume["TailoredResume<br/>text + source_ids, skill_ids"]
    llm["tailor_job()"] --> resume
    resume -->|assemble_resume| page["AssembledResume"]
    bank["experience_bank.yaml"] -->|"names, titles, dates, skills"| page
    page -->|render_resume| pdf["PDF, page count, space left"]
```

- **Generated content can't change a header.** `TailoredResume` has no field for a company, title, date or skill name, and rejects unknown fields. `assemble_resume()` copies them from the bank.
- **`check_references()`** reports every unknown or repeated ID at once. A bullet may cite only facts from its own role or project; a summary sentence may cite any. It checks IDs, not whether the wording is true (that is `verify.py`, below, and S8.5).
- **In the base file,** a bullet is a fact ID (used word for word) or `text` with `source_ids`.
- **Missing details** (email, location, project dates, skill group) fail in `assemble_resume()`, and only for entries on the page. Phone, links and coursework may be absent.
- **Order:** entries, bullets and skills keep the order given. Skill groups appear in the order `skill_ids` first mentions them. All education is shown.
- **`render_resume()`** takes an `AssembledResume` and returns the PDF bytes, page count and space left at the bottom in points (0 when it runs over). It never shrinks or cuts anything; fitting is `onepage.py`. `render-base` writes the base resume to `output/base_resume.pdf`.
- **Space left** is measured from an empty element at the end of the template (`END_MARKER`). Keep it last.
- **Liberation Serif is bundled** in `render/fonts/`, so lines break in the same places on every computer.
- **WeasyPrint is imported inside a function,** because the import fails without Pango. On a Mac, `_homebrew_libraries()` lets it find Homebrew's copy. Don't import `weasyprint` anywhere else.

### Tailoring (S8.3)

`tailor_job()` drafts, fact-checks and fits a resume for one active `shortlisted`, `draft_ready` or `approved` job, then makes it `draft_ready`. `talent-radar tailor` and the jobs page both call it.

- **Checks before paying:** the job's status, whether PDFs can be made, details missing from the bank, and `never_mention` names in anything the prompt would contain except the posting. That last error names the place, never the name. Lines of an old assessment that contain one are left out of the prompt.
- **The model must show the base resume's roles,** and code puts them in the base order. It picks the bullets, projects and skills. Other roles and education can only support summary sentences.
- **IDs are checked inside the schema** (`_checked_answer()`), so the client's one retry covers unknown facts and facts from the wrong entry, and tells the model what was wrong. Unknown skills are dropped with a warning instead.
- **`drafts.content` is a `DraftContent`:** the `TailoredResume`, `TailorNotes`, a copy of the shortlist note, the assessment used, the model, the prompt version and the `PageFit` (none on drafts made before S8.8).
- **Commits:** it commits before and after every call (so a failed call still counts towards the budget) and with the draft. The job is locked and its status checked again before saving, because the call can take a minute.
- **Nothing is saved unless the draft was checked.** If a call fails, the job and any earlier draft stay as they were. The digest lists drafts only for `draft_ready` jobs.
- **A new draft** marks the job's earlier one `rejected`, even if it was approved, with "replaced by a newer draft". This happens only once the new one is saved.

### Rule check (S8.4)

`check_resume()` in `pipeline/verify.py` checks every sentence against the facts it cites, without an LLM, and returns a `RuleReport` with pass, warn or fail and reasons. `rule_check()` does one sentence.

- **Fail:** wrong or unknown sources, a number or name that isn't in the cited facts, a claim stronger than the fact ("over 50%" from "50%"), `do_not_claim` and `never_mention` terms, and release words ("shipped", "now live") on unfinished work.
- **Warn:** a dropped "about" or "over", release words on work with no `status`, words such as "led" or "owned" that the facts don't use, several clients when there was one, em dashes and filler.
- **Names:** a skill is fine when a cited fact is in its `evidence`. `GENERAL_TERMS` are ignored; never add a real tool there.
- **Confidential names** are removed before the other rules run, because their reasons quote the sentence and S8.5 sends reasons to the LLM.
- **What it misses:** a real number attached to the wrong result, subtle overstatement, and an unknown tool that is lowercase or starts the sentence.
- **If you change a rule,** run it on the real facts too: every fact should pass when it cites itself.

### Fact check and repair (S8.5)

`fact_check()` in `pipeline/factcheck.py` takes a resume and returns one with only supported sentences, plus the `VerifierReport` saved in `drafts.verifier_report`.

1. **Check** every sentence with the rules and, in one call, the `verify` model. It sees each sentence's cited facts, their limits and status, and the rules' findings.
2. **Rewrite** every flagged sentence in one call to the `tailor` model. The prompt holds only those sentences and their facts, so it's cheap. Rewrites are checked again.
3. **Replace** what still fails with the unused base sentence that shares most of its facts, checked too. It's skipped when other sentences already cover those facts.
4. **Drop** the rest. A role always keeps a bullet (a fact word for word, if need be), an empty project is removed, and a resume with no summary raises `NoSummaryLeft`.

- **No answer is never a pass.** The schema needs a result for every sentence, and a failed check call means no draft. A failed rewrite call only skips step 2.
- **Warnings** get one rewrite, but the sentence survives if that doesn't help, and is listed as worth another look.
- **The report numbers sentences as in the original draft,** so they can differ from the final resume.
- **Testing:** `tests/test_factcheck.py` scripts the LLM by words in the sentence. Elsewhere, set a `verify` answer with IDs `s1`, `s2` and so on.

### One-page fit (S8.8)

`fit_to_page()` in `pipeline/onepage.py` runs after the fact check. It renders the real PDF after each change (about 0.3 seconds) and only moves whole bullets.

- **Too long:** it removes the last bullet of the last project, then of the top project down to 2, then of the oldest role with more than one. This relies on the tailoring prompt listing the most relevant first. If nothing is left to remove, the draft is saved with a warning, and `approve_draft()` refuses it.
- **4 or more lines free:** it adds unused base bullets that share no fact with their entry, after one `verify` call for all of them. Any finding, even a warning, rules a bullet out. If that call fails, the resume is kept as it is.
- **It never adds after removing,** so it can't swap a tailored bullet for a base one.
- **Preview:** the `tailor` command writes a PDF to `output/drafts/`, with a DRAFT watermark that doesn't change the layout (`render_resume(..., draft=True)`).

### Approving (S14.5)

`pipeline/drafts.py` previews, approves and downloads. `current_draft()` is the job's newest resume that isn't `rejected`.

- **`approve_draft()` checks again,** because the bank may have changed since: the rules, `never_mention` names anywhere on the page, and the page count. It also refuses a draft with no verifier report, and any but the newest. It makes no LLM call.
- **It saves the PDF** to `output/resumes/<job ID>-<company>-<title>.pdf`, sets `drafts.rendered_path` (relative to the project root), and moves the draft and job to `approved`. The download is that file, named `<my name>_Resume_<company>.pdf`.
- **One render at a time:** `render_resume()` holds a lock, because the page can show a preview while another resume is being fitted.

## E14: Jobs page (S14.0, S14.5)

`talent-radar web` serves one page on `127.0.0.1` until Ctrl+C. `create_app(port, scope, load_files)` builds the app; tests pass their own session scope, settings and profile.

- **The buttons call `pipeline/tracking.py`,** like the CLI. A `TrackingError` becomes a 409 whose `message` is shown on that job's card, and the session rolls back.
- **Matches** has live `scored` jobs without `skip`, in the digest's order (both use `match_order()` from `digest.py`, as does Shortlisted). Jobs already sent in a digest are included.
- **Shortlisted and Applied** include postings that left the board. Shortlisted also has `draft_ready` and `approved` jobs, with a tag. E12 must add `replied` and `follow_up_due`.
- **A `draft_ready` or `approved` job works like a shortlisted one** (`PICKED_STATUSES`): its note can be changed, and it can be closed or marked applied. From `draft_ready`, applying goes through `shortlisted`, so an unused draft is never recorded as approved.
- **Not interested** (`close_job()`) moves a `scored` job or one in `PICKED_STATUSES` to `closed`, which is terminal. It refuses other statuses, so an out-of-date page can't close an application.
- **An untouched date isn't sent.** Otherwise an out-of-date page could replace the date of an application already recorded.
- **Other sites are kept out:** the `Host` must be ours (against DNS rebinding), and any request that changes something needs our own `Origin`. A missing `Origin` is refused, so `curl` needs the header too. The Content-Security-Policy blocks inline scripts and styles, so keep them in `web/static/`.
- FastAPI's docs pages are turned off.

### Generating resumes (S14.5)

- **`ResumeQueue` (`web/generate.py`)** runs `tailor_job()` on one background thread, so two jobs can't race for the daily budget. A job already queued or being written isn't started again. This doesn't cover a `tailor` command running in a terminal at the same time.
- **Progress is kept in memory.** The page asks for it every 2 seconds, also after a reload. If the server stops, the draft is lost (calls already made are still paid for) and any earlier one is unchanged.
- **Generate** shortlists a `scored` job first. Its note is saved as the shortlist note, which the tailoring prompt already uses.
- **`GET /jobs/<id>/card`** returns one card's HTML, which replaces the one on the page when a resume is done or approved.
- **Approving sends the draft's ID,** so an out-of-date page can't approve a draft I haven't seen.
- **Testing:** in `tests/test_web_resumes.py` the background thread shares the test's session, so wait for it (`wait()`) before using the session.

## E16: Company discovery (S16.1–S16.3)

### Loading candidates (S16.1)

`talent-radar discover candidates` reads `config/discovery_sources/yc.json`, which I download myself, into `discovery_candidates`. It makes no network calls, adds no `runs` row, and never touches `companies` or `jobs`.

- **The whole file is checked first,** so one bad entry stops the command before anything is saved.
- **Finding the stored row:** the source's own ID, then `website_domain`, then (if either side has no website) `ats_type` + `ats_slug`. The ID matters because closed companies often have no website left in the dump, and because a company can change its website.
- **Open companies are handled before closed ones,** and a row is used once per run. Otherwise a closed company sharing a website would retire an open one: Uiflow (acquired) is listed under `ycombinator.com`.
- **`discovered_via` decides who owns the facts.** That source overwrites them, even with null. Any other source only fills empty ones. No source overwrites `status`, `last_probed_at` or a known job board; `notes` only gains a line when a company is retired.
- **Retired is final:** a company that becomes active again stays `rejected`.
- **`raw_metadata`** keeps each source's full entry under its name, e.g. `raw_metadata["yc"]["one_liner"]`.
- **To add a source:** write a loader that returns `CandidateRecord`s, and add it to `DiscoverySource` and `_LOADERS`.

### Checking boards (S16.2)

`talent-radar discover probe` calls `run_probe()`. It writes only to `discovery_candidates` and one `runs` row of kind `discover`.

- **Order:** never checked, then failed checks, then those last checked over 30 days ago, oldest first. `promoted` and `rejected` ones are never checked.
- **Finding the board** (`find_board()`): the known board, links on the website, links on up to two careers pages, then the company's name on Ashby, Greenhouse and Lever. With several, the most matches wins.
- **A name match sets `board_guessed`,** because it can be another company's board. In a sample of 30, 2 of 5 were wrong. A guessed board isn't treated as known: the next check looks for a real link first.
- **Rules:** `BOARD_RULES` in `filters.py` (title and location). The others need the description and run in `score` after promotion, so some matches will still be filtered out.
- **Unknown is not "no board":** a site that is down, returns 5xx or limits requests counts as failed. It keeps its earlier result and `last_probed_at`, gets a `probe_error`, and is retried next time. A 403 or 404 website counts as a page without links, so the name is still tried.
- **Results:** `match_count` (every matching posting), `matching_roles` (the first 5), and `status` `probed` or `unsupported_ats`.
- **Commits after each company,** and holds no transaction during requests. The row is locked and its status checked again before saving, so dismissing a company during a run isn't undone.
- **No HTTP cache,** even with `HTTP_CACHE_DIR` set, or a recheck would see the old board.

### Promoting and rejecting (S16.3)

`promote_candidate()` and `reject_candidate()` in `discover/promote.py` lock the candidate and call `flush()`; the caller commits. Nothing calls them until S16.7. A refusal raises `PromotionError`, whose message can be shown as it is.

- **Who can be promoted:** a `probed` candidate with a board and at least one match. A guessed board also needs `board_confirmed=True`, even if that board is already on the watchlist.
- **Already on the watchlist:** only an empty `team_size` is filled in, and the candidate becomes `promoted`. Boards are compared ignoring case, because guesses are lower case and seeds such as `Valon` aren't.
- **Priority** (`promotion_priority()`): 150 for a known size of 50 or fewer with New York among its locations or saved matching roles, otherwise 50. Only 5 roles are saved, so a New York role beyond those is missed. It's set once, on adding.
- **Rejecting is final,** and refused for a promoted candidate because its jobs would still be collected.

## Gotchas

Things that are easy to get wrong. Some are deliberate and some are limitations.

**Transactions**
- `ingest` runs in **one transaction**. If the process dies or an exception escapes, every company's results from that run are lost.
- `DbCallLogger` doesn't commit. A rollback erases the record of money already spent, and the daily budget then under-counts. **LLM stages should commit after each job.** It also can't be shared between threads.

**Budget**
- `max_cost_usd` replaces the daily limit but is still compared with **everything spent today**. It is not a separate allowance for one run.
- Scoring reads today's spend from `llm_calls`, so calls made outside the pipeline aren't counted.

**Ingest**
- Deleting a company from `companies.yaml` doesn't stop it being polled. Changing its slug there creates a second company.
- If a closed original comes back after its duplicate was reopened, both stay visible. Nothing merges them again.
- The same role listed in several locations by one source is merged later by `score`, not by ingest.
- The HTTP cache never expires. With `HTTP_CACHE_DIR` set, `ingest` keeps seeing old boards.
- Greenhouse pay ranges carry no pay period in the fields we read, so an hourly range would be stored as if it were annual.

**Locations** (these matter for the S5.3 filters)
- Remote locations keep the country exactly as posted: `Remote - US`, `Remote-US` and `Remote (US)` are all possible, so filters need to handle each form.
- `NYC or Remote` gets `remote_type = remote`.
- Without other hints, New York, San Francisco and Los Angeles are guessed as `onsite`. Other cities are `unknown`.
- Capital `LA` becomes `Los Angeles`, except after a comma, where it is taken as Louisiana (`New Orleans, LA`). So `NYC, LA` keeps `LA` as written.

**LLM schemas**
- `dict` fields are rejected, because Anthropic's structured output can't fill them. Use a list of models.
- Limits such as `ge=0` aren't enforced by Anthropic. They are checked when the response is validated.

## Tests

| Kind | How it works |
|---|---|
| Unit | No network. Adapters use real saved responses from `tests/fixtures/` over a mocked transport |
| `@pytest.mark.db` | Real Postgres (`TEST_DATABASE_URL`) through `db_session`, rolled back after each test |
| Snapshot | Digest output is compared with `tests/__snapshots__/`. After an intended change, run `uv run pytest --snapshot-update` and review the diff |
| `@pytest.mark.live` | Real network or LLM calls. Skipped unless `--run-live` is passed |

Ingest tests run the real adapters over a mocked transport. `run_ingest()` also accepts an `adapter_factory` if a test needs a fake source. CI runs lint, migrations and everything except live tests.
