# Talent Radar: Project Plan

> **For the coding agent:** This is the plan for a personal job-search agent. Read the whole document and `AGENTS.md` before writing any code. Work on **one story from `BACKLOG.md` per session** and stop when it's done. Follow the **Hard rules** section with no exceptions.

---

## 1. What we're building

Talent Radar is a personal AI agent that:

1. **Collects** new job postings from sources with official access (applicant tracking system job boards, Hacker News "Who's Hiring", job-alert emails).
2. **Filters and scores** each job against my background, returning a structured, explained assessment.
3. **Notifies** me with a daily digest of the best matches.
4. **Drafts** a tailored resume (and later, an outreach message) for jobs I pick, where every claim is traceable to my real experience.
5. **Waits for my approval** at every step that leaves the system. I submit applications and send messages myself.

It's both a tool I use every day and a portfolio project. Code quality, tests, evaluations and documentation matter as much as features.

### Skills it should show
- Agents and LLM workflows with **structured outputs** (Pydantic)
- **Grounded generation** with automated fabrication checks
- **Human-in-the-loop** approval flows
- **Evaluations** with real metrics (precision, recall, agreement with my own labels)
- **Embeddings** for duplicate detection
- **Observability** (traces, token cost, failures)
- Clean backend engineering (FastAPI, PostgreSQL, tests, Docker)

---

## 2. Hard rules (must not be broken)

1. **Never submit or send anything on my behalf.** The system must contain no code path that submits an application, or sends a message or email to anyone other than me. The only outbound messages allowed are the digest and reminders, delivered to my own fixed address (`DIGEST_TO`) or my own webhook. "Apply" means: show me the drafts and open the application URL. I click submit myself.
2. **No scraping of LinkedIn** or any site whose terms forbid it. Use only public APIs, official job-board feeds and emails I've received.
3. **Never invent facts in a resume or message.** Generated content may only use facts from `profile/experience_bank.yaml`. This covers every generated sentence (summary, bullets, outreach), not just bullets. Job titles, company names, dates and numbers are copied exactly from the bank, never generated. Skills are selected from the bank by ID, never written freely. Any sentence that can't be traced to a source must be rejected.
4. **Secrets live in `.env`** (never committed). Add `.env.example` with placeholder values.
5. **Read-only access to my accounts.** The Gmail integration (Milestone 5) uses the `gmail.readonly` scope only.
6. **Respect rate limits.** Cache responses, back off on errors, keep polling intervals modest (at most every few hours per source).
7. **Dependencies: use the approved list; ask for anything else.** Approved: `httpx`, `typer`, `rich`, `sqlalchemy`, `alembic`, `psycopg[binary]`, `pgvector`, `pydantic`, `pydantic-settings`, `pyyaml`, `jinja2`, `fastapi`, `uvicorn`, `weasyprint`, `anthropic`, `openai`, `pytest`, `syrupy`, `ruff`, `pypdf` (tests only). Ask before adding anything else or changing the architecture described here.
8. **Keep personal data out of the public repo.** The real `profile/experience_bank.yaml`, `profile/base_resume.yaml`, `evals/labels.csv` and `output/` are git-ignored. Commit `*.example.yaml` versions with fictional data. Tests and CI use only the example files.

---

## 3. Tech stack

| Area | Choice | Notes |
|---|---|---|
| Language | Python 3.12 | |
| Packaging | `uv` (or pip with `pyproject.toml`) | |
| API / app | FastAPI | Local jobs page (S14.0), where resumes are also generated, approved and downloaded (S14.5). Listens on `127.0.0.1` only |
| Database | PostgreSQL + `pgvector` | Run in Docker Compose |
| ORM / migrations | SQLAlchemy 2.x + Alembic | |
| Schemas | Pydantic v2 | All LLM outputs validated against Pydantic models |
| LLM | Anthropic or OpenAI SDK behind a thin client interface | Model set **per stage** in config (cheap for extraction/scoring, stronger for tailoring, a different model for verification). Use the provider's native structured output (tool calling / JSON schema), never parse JSON out of free text. Use prompt caching for the shared profile prefix. |
| Embeddings | Any embeddings API, stored in pgvector | |
| Orchestration | Plain Python pipeline for v1; LangGraph optional later | Keep v1 simple |
| Scheduling | APScheduler or cron / GitHub Actions | Daily run at 8:00 with launchd on my Mac |
| Resume rendering | HTML/Jinja template → PDF (WeasyPrint or Playwright) | |
| Notifications | Email digest (SMTP) or Discord/Slack webhook | Configurable |
| Tests | pytest | Mock LLM and HTTP calls in unit tests. DB tests run against real Postgres (Docker locally, a service container in CI), each test inside a rolled-back transaction |
| Lint / format | ruff | |

---

## 4. Architecture

```
   Company discovery (feeds the watchlist; not a job source)
     public ATS directories / YC dumps / manual lists
                   │
                   ▼
            companies (DB watchlist)  ◄── seed: config/companies.yaml
                   │
            ┌──────┴──────────────────────────────────────────────┐
            │ Greenhouse │ Lever │ Ashby │ HN Who's Hiring │ Alerts │
            └──────┬───────────────────────────────────────────────┘
                   ▼
           [1] Ingest & normalize  ──►  jobs (raw + normalized)
                   ▼
           [2] Deduplicate (hash + embedding similarity)
                   ▼
           [3] Hard filters (rules: title, location, clearance, sponsorship, seniority)
                   ▼
           [4] LLM fit assessment (structured output)  ──►  assessments
                   ▼
           [5] Daily digest  ──►  me
                   ▼   (I shortlist a job)
           [6] Tailored resume draft  ──►  [7] Fabrication verifier
                   ▼
           [8] Approval queue (review the changes)  ──►  I apply manually
                   ▼
           [9] Pipeline tracker + follow-up reminders (v2)

   Cross-cutting: run logs, token/cost tracking, eval harness
```

Greenhouse, Lever and Ashby are **per-company** boards: their APIs return one company's jobs at a time. Coverage therefore depends on the watchlist size. Discovery grows that list; it does not replace the adapters.

### Job status workflow
Happy path: `new → scored → shortlisted → draft_ready → approved → applied (marked by me) → replied → closed`

Allowed transitions (this table is the source of truth; `db/repository.py` copies it exactly):

| From | To | When |
|---|---|---|
| `new` | `filtered_out` | A hard filter fails (reason stored in `status_reason`) |
| `new` | `duplicate` | Same job already exists (`canonical_job_id` set) |
| `duplicate` | `new` | Its canonical job closed on its board before I acted on it, and this posting is still live |
| `new` | `scored` | Assessment stored |
| `new` | `errored` | Assessment failed after retry (error stored in `status_reason`) |
| `errored` | `new` | I retry (`talent-radar score --retry-errored`) |
| `filtered_out` | `new` | Filters changed and I re-run them (`talent-radar score --refilter`) |
| `filtered_out` | `shortlisted` | I override the filter manually |
| `scored` | `shortlisted` | I shortlist it |
| `shortlisted` | `draft_ready` | Draft tailored and verified |
| `shortlisted` | `applied` | I applied with my own resume and mark it applied |
| `draft_ready` | `approved` | I approve the draft |
| `draft_ready` | `shortlisted` | I reject the draft (reason stored on the draft); can re-tailor |
| `approved` | `applied` | I mark it applied |
| `approved` | `shortlisted` | I change my mind and want a new draft |
| `applied` | `replied` / `follow_up_due` | Reply detected or logged / follow-up date reached |
| `follow_up_due` | `applied` | I followed up; the follow-up timer resets |
| `follow_up_due` | `replied` | Reply detected or logged |
| any except `closed` and `duplicate` | `closed` | I close it, or it's rejected / I withdraw |

`closed` is terminal, and `duplicate` can only go back to `new`. "Acted on" means `shortlisted` or any later status, including `closed`. Re-scoring (`--rescore`) adds a new assessment row without changing status. Whether a posting is still live is tracked separately in `jobs.is_active`, not as a status.

---

## 5. Data sources (verify current API details before implementing)

| Source | Method | Notes |
|---|---|---|
| Greenhouse | Public job board API: `boards-api.greenhouse.io/v1/boards/{company}/jobs?content=true` | Per-company board token |
| Lever | Public postings API: `api.lever.co/v0/postings/{company}?mode=json` | Per-company slug |
| Ashby | Public job board API: `api.ashbyhq.com/posting-api/job-board/{company}` | Per-company name |
| Job-alert emails | Gmail API, read-only, filtered by label (e.g. BuiltIn, Wellfound alerts) | Extract job links and details. Catches companies on Workday and other ATSs the board adapters miss. Built before Hacker News. |
| Hacker News "Who's Hiring" | HN Algolia API / official HN API; monthly thread by user `whoishiring` | Each top-level comment is one posting; use an LLM to pull out structured fields |

**Company watchlist (source of truth is the `companies` table):**
- `config/companies.yaml` is the **seed / pinned** list (hand-curated companies that should always stay on the watchlist). Import it into the DB; do not keep a second editable runtime list.
- Discovery (see §5.1) proposes additional companies; you promote them into the watchlist (default: reviewable add, not silent inserts).
- Include a helper that detects a company's ATS from its careers URL (`detect-ats`).

Each source is an adapter with the same interface:
```python
class SourceAdapter(Protocol):
    name: str
    def fetch(self) -> list[RawJob]: ...
    def normalize(self, raw: RawJob) -> JobPosting: ...
```

### 5.1 Company discovery (feeds the watchlist)

Discovery finds **companies**, not jobs. Matching openings still come from the Greenhouse / Lever / Ashby adapters (and later alerts / HN).

**Sources (prefer public dumps and official board APIs; Hard rule 2):**
| Source | Role | Notes |
|---|---|---|
| Hand seed (`companies.yaml`) | M1 starting watchlist | 75–100 high-signal companies (YC hiring in NYC / Remote-US, known FDE employers, a few NYC portfolio picks). Pin these. |
| YC directory dump (e.g. yc-oss JSON) | Candidate names + websites | First source to build. Filter by team size, location and hiring flag, starting with New York companies of 2–50 people; then `detect-ats` + probe. |
| Public ATS board directories (e.g. LastRound-style Greenhouse/Lever/Ashby slug lists) | Candidate slugs | No reliable location field — probe boards lightly and keep companies with a title+location match. Full ~10k sweeps are **optional and later**, after filters and cost limits are proven. Weekly cadence at most; daily poll only the watchlist matches. |
| VC / "fastest growing" lists | Weak candidate names | Prefer downloadable or manually curated files under `config/discovery_sources/`. Do not scrape sites whose terms forbid it. Use growth lists (not team size) as a **weak priority tiebreaker**, never as a hard filter — a live matching posting beats headcount growth. |

**Commands (shape):**
1. `discover candidates` — refresh candidate files into a reviewable candidate set (not yet on the watchlist).
2. `discover probe` — for each candidate: detect ATS (or use a known slug), light-fetch the board, apply title+location rules.
3. Companies page in the local web app — review probed matches and add or dismiss each one with a button. Nothing joins the watchlist without that click.

Repeat about monthly with a fresh YC file; `discover probe` rechecks candidates last checked more than 30 days ago.

**Do not** auto-write thousands of companies into the daily poll loop. Promote only when a probe finds a matching open role (or when you pin manually).

**Miami / other cities:** only add a city to `preferences.locations` if you would take the job. Location prefs drive hard filters; example cities create permanent false positives. Leave locations as `[New York, Remote-US]` unless you decide otherwise.

---

## 6. Data model (first draft)

**Conventions (decided in E1):**
- Enum-like columns (`jobs.status`, `jobs.remote_type`, `drafts.type`, `drafts.status`, `runs.kind`, `labels.*`, `assessments.decision`, `assessments.level_estimate`) are stored as `VARCHAR` with a `CHECK` constraint, and modelled in Python as `StrEnum`s. Native Postgres enum types are not used, so values can be added with a simple migration.
- All timestamps are timezone-aware (`timestamptz`).
- Deleting a job cascades to its assessments, drafts, applications and labels. `llm_calls.job_id` and `llm_calls.run_id` are set to null instead, so cost history survives.

- **companies**: id, name, ats_type, ats_slug, careers_url, notes, pinned, discovered_via, priority, team_size, last_matched_at, last_polled_at, poll_tier, created_at, updated_at
  - The active watchlist. Jobs from Hacker News or alert emails that mention a company not on the watchlist leave `jobs.company_id` null (no automatic company row).
  - `pinned`: true for seed entries from `companies.yaml`; discovery never removes pinned rows.
  - `discovered_via`: `seed` | `yc` | `ats_directory` | `vc_list` | `manual` | … (how this company entered the watchlist).
  - `priority`: integer (higher = score and poll first when the daily budget is tight). Favorites 200; promoted companies with 50 people or fewer and a New York location or matching role 150; other seed companies 100; other promoted companies 50.
  - `team_size`: nullable; copied from the discovery source when known (added in S16.3).
  - `last_matched_at`: last time a job from this company passed the title+location hard filters (drives hot vs cold polling).
  - `poll_tier`: `hot` (daily) or `cold` (weekly). Hot = matched recently, high priority, or pinned.
- **jobs**: id, company_id (nullable), company_name, source, source_job_id, url, title, location, remote_type, salary_min, salary_max, description_text, posted_at, first_seen_at, last_seen_at, is_active, dedupe_key, description_hash, canonical_job_id (for duplicates), status, status_reason, updated_at
  - `company_id`: set only for jobs from a watchlist company; null for Hacker News and email jobs.
  - `company_name`: the company name as posted, set for every job.
  - `remote_type`: `remote` | `hybrid` | `onsite` | `unknown`.
  - `source_job_id`: unique per source. A source item holding several roles gets one ID per role (Hacker News: `<comment_id>:<n>`).
  - `dedupe_key`: normalized `company_name` + title + location (exact-duplicate detection).
  - `description_hash`: hash of the cleaned description (detects edited postings).
  - `status_reason`: why a job was filtered out or errored.
  - `embedding` (vector) is **not** added in v1. It arrives with M4 in its own migration, with a dimension fixed to the chosen embedding model.
- **assessments**: id, job_id, model, prompt_version, fit_score, decision, evidence (json), decision_reasons (json), matches (json), gaps (json), red_flags (json), level_estimate, reasoning, created_at, tokens_in, tokens_out, cost_usd
- **drafts**: id, job_id, type (resume | outreach), content (json), rendered_path, verifier_report (json), status (draft | approved | rejected), rejection_reason, human_edited (bool), overrides (json: sentences I force-approved and why), created_at, updated_at
- **applications**: id, job_id, applied_at, channel, contact_name, last_contact_at, next_follow_up_at, notes, created_at, updated_at
- **runs**: id, kind (ingest | score | digest | run | discover), started_at, finished_at, counts (json), errors (json), total_cost_usd
- **llm_calls**: id, stage, model, prompt_version, tokens_in, tokens_out, cached_tokens, latency_ms, cost_usd, success, error, job_id (nullable), run_id (nullable), created_at
- **labels** (for evals): job_id (primary key: one label per job), my_decision (apply | maybe | skip), notes, split (dev | holdout), sampled_from (scored | filtered_out), created_at

---

## 7. My profile (source of truth)

`profile/experience_bank.yaml` is the **only** place facts come from. Every item has a stable ID. The real file is git-ignored (Hard rule 8). `profile/experience_bank.example.yaml` has the same structure with fictional data and is what tests use.

```yaml
person:
  name: Daniel Thomas
  location: New York, NY
  work_authorization: US citizen, no sponsorship needed
preferences:
  locations: [New York, Remote-US]   # add cities only if you'd take the job (e.g. Miami)
  min_base_salary: null   # fill in
  exclude_phrases: [security clearance required, active clearance]
  max_years_required: 4          # "N+ years" with N above this is filtered out
  target_roles: [AI Engineer, Forward Deployed Engineer, Backend Engineer, Founding Engineer]
  title_include: [engineer, developer, swe]            # title must contain one of these
  title_exclude: [staff, principal, director, manager, sales engineer, account engineer, account executive, designer, recruiter, intern, internship]
experience:
  - id: ct
    company: Creation Technologies
    title: Software Engineer, Backend (Contract)
    dates: Oct 2025 – Present
    facts:
      - id: ct.platform_backend
        text: Built the AI backend service of a private-markets product now live (Python, FastAPI, LangGraph, PostgreSQL).
      - id: ct.tool_framework
        text: Built a framework converting OpenAPI/REST contracts into 30+ AI-callable tools with validated parameters and standardized error handling.
      # ... every resume bullet and any extra true detail, one fact per entry
projects:
  - id: ledger
    name: Personal Ledger
    kind: personal   # class | personal
    facts:
      - id: ledger.cli
        text: Built a command-line tool that categorizes bank transactions with Python.
education:
  - id: stateu
    school: State University
    degree: B.S. Computer Science
    dates: Sep 2020 – May 2024
    facts: []        # optional; class/course facts go here
skills:
  - id: skill.python
    name: Python
    evidence: [ct.platform_backend]   # fact IDs that show where the skill was used
  # ... resumes select skills by ID; they are never written freely
```

Optional fields (S8.1), shown in the example file:
- **For the page:** `email`, `phone` and `links` on `person`; `location` on experience and education; `dates` on projects; `coursework` on education; `group` on skills.
- **Limits on claims:** `note` on experience, projects and facts, `status` (`live`, `prototype`, `in_development`) on facts and projects, and top-level `do_not_claim` and `never_mention`. Notes are for the LLM and the verifier and are never printed. `never_mention` holds confidential names, so only code checks it and it is never sent to an LLM.

Dates use `Mon YYYY – Present` or `Mon YYYY – Mon YYYY`. Education and projects can also use a single date (`Dec 2024`, or a season such as `Fall 2023`). Experience, project and education IDs are lowercase slugs. Fact and skill IDs use `section.slug`, and a fact ID must start with its parent slug. Fact tiers are derived: experience is `professional`, a `personal` project is `personal`, and a `class` project or education fact is `academic`. A skill's tier is the strongest tier among its evidence facts. `profile/experience_bank.example.yaml` is the fictional file tests load.

Copy everything from my current resume into this file first. More detailed true facts can be added later. The more there is in the bank, the better the tailoring.

---

## 8. Pipeline stages in detail

### [1] Ingest: first run, edits and closed postings
- **Watchlist order:** poll `hot` companies every daily run; `cold` companies on their weekly cadence (or when `--include-cold` is set). Within a run, fetch higher-`priority` companies first.
- **Same source, seen again:** upsert by (`source`, `source_job_id`); update `last_seen_at` and the company's `last_polled_at`. If `description_hash` changed, update the description but keep the status (no automatic re-score).
- **Closed postings:** for full-board sources (Greenhouse, Lever, Ashby), a job missing from a company's latest *successful* fetch gets `is_active = false`. A failed fetch never marks jobs inactive. Inactive jobs are excluded from the digest, tailoring and review.
- **New company (first successful poll after add/promote):** score open roles that pass hard filters, regardless of `posted_at`. Cap cost with `--max-cost` / `MAX_DAILY_COST_USD` and company `priority` so a large watchlist add cannot blow the budget. Do **not** hide still-open roles with an age cutoff — discovery adds companies continuously, and a 14-day drop would hide jobs you have never seen.
- **Already-tracked company:** optional age guard for *brand-new rows only* is unnecessary once filters and budget exist. Prefer leaving passing jobs as `new` and letting the scorer stop on budget.
- **Light vs full fetch (discovery probes and large sweeps):** when an ATS list endpoint can return titles/locations without full HTML, run title+location filters first. Store non-matches as `filtered_out` with the rule reason (keeps the eval sample of filtered jobs). Fetch full descriptions only for title+location hits before scoring.

### [2] Duplicate detection
- **Exact (v1):** a new job whose `dedupe_key` matches an existing job from a *different* source becomes `duplicate`, with `canonical_job_id` pointing to the earliest one. A job that is no longer active only counts as a match if I acted on it (§4), so a live posting is never hidden behind a closed one I haven't dealt with. If that happens later, ingest points the duplicate at another live match, or moves it back to `new` if there is none. Duplicates are never scored.
- **Same role, several locations (v1):** after hard filters, jobs passing filters with the same company, normalized title and similar description are grouped, together with matching jobs already scored or acted on. One is scored; the others become `duplicate` of it, and the digest lists all their locations.
- **Fuzzy (v2):** cosine similarity of description embeddings above a threshold (start at 0.92 and tune) within the same company → link to `canonical_job_id`.
- Record which sources a job appeared on (useful later for "which boards work best").

### [3] Hard filters (rules only, no LLM)
Cheap checks that run before any LLM call, driven by `preferences`:
- **Title:** must contain a `title_include` keyword and no `title_exclude` keyword. This removes the many non-engineering roles on company boards and is the biggest cost saver.
- **Location / remote fit**, **`exclude_phrases`**, **a clearance that must already be held** (willingness to obtain one passes), **sponsorship-only**.
- **Seniority:** explicit title words (Staff, Principal, …) or an explicit "N+ years" with N above `max_years_required`.
- **Salary:** drop a job only when posted `salary_max` is at least 20,000 and below `min_base_salary`. Missing pay, a max under 20,000, or a null floor lets the job pass.

Filters are **conservative**: when a rule is unsure (e.g. "3–5 years", a vague location), the job passes and the LLM decides. Record the reason for every job filtered out. The digest shows how many jobs each rule dropped, and the fit eval samples filtered-out jobs to catch rules that are too aggressive.

### Cost control
`MAX_DAILY_COST_USD` is enforced inside `llm/client.py`: before each call, today's total from `llm_calls` is checked, and the call raises `BudgetExceeded` if the limit would be passed. Stages catch it, stop cleanly, and leave remaining jobs in `new` for the next run.

**Scoring order:** when the budget may run out mid-run, score jobs from higher-`priority` companies first, then by `posted_at` / `first_seen_at` (newest first). Pinned and recently matched companies should already be done if scoring stops early.

### [4] Fit assessment (LLM, structured output)
The model reports evidence only. Code checks it, then computes `fit_score` (0–100) and `decision` (apply | maybe | skip), so weights and cutoffs can change without paying to re-score. The rules are described in `ARCHITECTURE.md`.
```python
class JobEvidence(BaseModel):
    requirements: list[Requirement]     # must/nice, met/partial/missing, experience_bank fact IDs
    years_requested: int | None
    blockers: list[Blocker]             # kind + a quote that must appear in the posting
    role_family: RoleFamily
    public_sector: bool
    red_flags: list[str]                # e.g. "actually senior", "on-site 5 days"
    level_estimate: Literal["intern", "new_grad", "junior", "mid", "senior+"]
    reasoning: str                      # 2–4 sentences
```
- Keep prompts in `prompts/` with version numbers, and store `prompt_version` on every assessment.
- Put the profile and preferences first in the prompt so the provider can cache that prefix across jobs.
- Validate output; retry once if it fails validation, then move the job to `errored`.

### [5] Daily digest
Top N new active jobs, with those posted over 90 days ago after all newer ones and those over a year old last, then `apply` before `maybe`, then by a mix of recency (weighted more) and score, each with title, company, score, a one-line reason, link (plus other locations for grouped jobs), and a "shortlist" action (a link to the local UI, or simply the job ID in v1). Also include: drafts waiting for approval, a one-line count of jobs dropped per filter rule, whether the budget limit stopped scoring early, and (v2) follow-ups due today.

### [6] Tailored resume
- Input: job + experience bank.
- Output: structured resume where **every generated sentence lists the `source_ids` it's based on**, the summary included:
```python
class SourcedText(BaseModel):
    text: str
    source_ids: list[str]   # must exist in the experience bank

class ResumeEntry(BaseModel):
    entry_id: str               # an experience or project ID
    bullets: list[SourcedText]  # may cite only facts from this entry

class TailoredResume(BaseModel):
    summary: list[SourcedText]            # 1–3 sentences, each cited
    experience: list[ResumeEntry]         # entry_id + bullets, in page order
    projects: list[ResumeEntry]
    skill_ids: list[str]                  # chosen from the bank's skills
```
- The LLM chooses, orders and rephrases facts, writes the summary sentences, and picks skill IDs. Companies, titles, dates, education and skill names are filled in by code from the bank, never generated. Unknown skill IDs are dropped.

### [7] Fabrication verifier (key feature)
For each generated sentence (summary sentences and bullets):
1. **Rule checks:** every `source_id` exists; every number, percentage, company or product name in the sentence appears in the cited source facts. Number matching is normalized ("30+" matches "30+"; "2x" matches "doubled"/"twice"; spelled-out numbers count). The capitalized first word of a sentence and common words are not treated as names.
2. **LLM check:** "Is every claim in this sentence supported by these source facts? Flag any added scope, seniority, ownership or frequency." For example, "led" when the source says "built", "most recently" when it isn't the latest, or "work directly with stakeholders" when the source says "join client check-ins". This check runs on a **different model than tailoring** (ideally a different provider) so the two don't share blind spots.
3. A sentence that fails is either regenerated (one retry) or dropped, and every result goes into `verifier_report`.

### [8] Approval queue
Resumes are generated only when I ask for one. On the local jobs page, I click **Generate resume** on a job. The draft is written, verified and fitted to one page, and the card shows what the verifier replaced, dropped or flagged. **Approve and download** is one step: it sets the job to `approved`, saves the PDF to `output/` and downloads it. Nothing can be downloaded before it passes the verifier. I open the application link and mark `applied` myself.

The page then adds how the draft differs from my base resume, editing and rejecting (S9.1, S9.2). `talent-radar tailor <job_id>` runs the same generation from the terminal; there is no terminal review.

If I edit a draft by hand and a sentence fails the rule check, I can either add the missing fact to the experience bank and re-check, or force-approve it with an explicit override. Overrides are recorded in `drafts.overrides` with my reason.

---

## 9. Evaluations (do this properly)

- `evals/labels.csv` (git-ignored): 50–100 real postings I've labeled apply / maybe / skip.
  - About 80% are sampled from scored jobs and 20% from `filtered_out` jobs, so the eval can catch filters that drop good jobs.
  - Each label is assigned once to `dev` (~70%) or `holdout` (~30%). Prompts are tuned on `dev`; reported numbers come from `holdout`.
- **Fit-assessment eval:** agreement with my labels, precision and recall for "apply", confusion matrix, and the filter miss rate (filtered-out jobs I labeled apply or maybe). Report sample sizes and 95% intervals: with ~10 "apply" labels the numbers are noisy, and the README should say so. Run on every prompt or model change and save results to `evals/results/` with the prompt version.
- **Fabrication eval:** a test set of tailored sentences with planted errors (inflated numbers, wrong timing like "most recently", overstated ownership). Measure how many the verifier catches and how many faithful sentences it wrongly flags. **I write or personally review every case.** The cases must not be generated by the same model whose verifier prompt they test, or the eval only measures the model agreeing with itself.
- **Real-output audit:** I manually audit 5 real tailored resumes and record any problems the verifier missed. This is the end-to-end check that the planted-error eval can't give.
- **Duplicate-detection eval:** a small set of known duplicate and non-duplicate pairs, with precision and recall for the threshold.
- A `make eval` command runs all of them and prints a summary table. These numbers go in the README and on the portfolio site.

---

## 10. Observability

- Log every LLM call to `llm_calls`: stage, model, prompt_version, tokens in/out, cached tokens, latency, cost, success.
- One `runs` row per pipeline run. A `talent-radar stats` command shows cost per day, jobs per source, and error rate.
- Structured logging (JSON) throughout.

---

## 11. Repo structure

```
talent-radar/
├── README.md
├── AGENTS.md                   # rules every coding-agent session follows
├── PROJECT_PLAN.md
├── BACKLOG.md
├── pyproject.toml
├── docker-compose.yml          # postgres + pgvector
├── .env.example
├── config/
│   ├── companies.yaml          # seed / pinned watchlist (imported to DB)
│   └── discovery_sources/      # curated dumps and manual candidate lists (data only)
├── profile/
│   ├── experience_bank.example.yaml   # committed, fictional
│   ├── base_resume.example.yaml       # committed, fictional
│   ├── experience_bank.yaml           # git-ignored, real
│   └── base_resume.yaml               # git-ignored, real
├── prompts/
│   ├── assess_v1.md
│   ├── hn_extract_v1.md
│   ├── tailor_v1.md
│   └── verify_v1.md
├── src/talent_radar/
│   ├── config.py               # pydantic-settings; resolves PROJECT_ROOT and data paths
│   ├── cli.py                  # typer: ingest, discover, score, digest, tailor, web, stats, eval
│   ├── logging.py
│   ├── db/ (models.py, session.py, repository.py, migrations/)
│   ├── sources/ (base.py, http.py, greenhouse.py, lever.py, ashby.py, hn.py, detect_ats.py)
│   ├── discover/ (candidates.py, probe.py, promote.py)
│   ├── pipeline/ (dedupe.py, filters.py, assess.py, digest.py, tailor.py, verify.py, diff.py)
│   ├── llm/ (client.py, schemas.py, cost.py, prompts.py, call_log.py)
│   ├── profile.py              # experience bank schema + loader
│   ├── resume.py               # resume schemas, base resume, assembly from the bank
│   ├── render/ (templates/resume.html, pdf.py)
│   ├── web/ (app.py, listing.py, server.py, templates/, static/)
│   └── notify/ (email.py, webhook.py)
├── evals/ (labels.csv [git-ignored], fabrication_cases.yaml, run_evals.py, results/)
└── tests/ (fakes.py, fixtures/, ...)
```

All Python lives under `src/talent_radar/`. Code never imports from `config/`, `profile/` or `prompts/`; it reads those files through paths resolved in `config.py`, so commands work from any directory.

---

## 12. Milestones

**`BACKLOG.md` is the source of truth for execution.** Coding agents work one story per session. The milestones below are review checkpoints for me, and each lists the epics it contains, in build order. The story-by-story order is at the top of `BACKLOG.md`.

| Milestone | Epics |
|---|---|
| M0 | E0 |
| M1 | E1, E2 |
| M2 | E3, E5, E6, S9.3, S14.0 (jobs page) |
| M3 | S8.1–S8.5, S8.8–S8.11, S14.5, E9 |
| M2.5a | S16.1–S16.3, S16.7, S16.6 (small New York startups; right after S14.5) |
| M3.5 | S8.6–S8.7 (fabrication eval), E7 (fit eval) |
| M2.5b | S16.4–S16.5 (hot/cold polling, optional directory sweep) |
| M2.6 | E12 alert ingest only (S12.1–S12.2); reply/follow-up stay with later E12 stories |
| M2.7 | E4 (HN; messier postings, after discovery and alerts) |
| Ship v1 | E10 |
| M4 | E11 |
| M5 | E12 remainder (reply detection, follow-up reminders) |
| M6 | E13, rest of E14 |
| M7 | E15 |

**M0: Setup (half a day)**
- Repo structure, `pyproject.toml`, ruff, pytest, Docker Compose with Postgres + pgvector, Alembic, settings loaded from `.env`, CLI skeleton.
- ✅ `docker compose up` and `talent-radar --help` work, and an empty test suite passes.

**M1: Ingestion (weekend 1)**
- Greenhouse, Lever and Ashby adapters. Seed `companies.yaml` with **75–100** high-signal companies (YC + known targets + a few NYC portfolio picks), not a tiny 15–25 list. Normalization, exact-duplicate removal, closed-posting detection, new-company scoring rules, storage. Discovery and HN come later.
- ✅ `talent-radar ingest` pulls real jobs into the database, and a second run doesn't duplicate them. Adapters have tests using saved sample responses.

**M2: Filter, score, digest (weekend 1–2)**
- Hard filters, `JobAssessment` with structured output, cost logging and the daily budget limit, daily digest (email or webhook), scheduled run.
- Shortlisting jobs and recording applications, first by command, then on a local jobs page.
- ✅ A daily digest arrives with scored, explained jobs, and I can track the ones I apply to.

**M3: Tailored resume, verifier, approval (weekend 2–3)**
- Experience bank complete, tailoring with `source_ids`, rule-based and LLM verifier, PDF rendering, generating and approving on the jobs page.
- ✅ **Generate resume** → **Approve and download** on the jobs page produces a verified PDF. Every generated sentence is traceable.

**M3.5: Evals**
- Fabrication eval with planted errors I've written or reviewed, plus a manual audit of 5 real tailored resumes.
- Label 60+ jobs (including some filtered-out ones) and run the first fit eval.
- ✅ Eval numbers for the verifier and the fit scores are recorded.

**M2.5: Company discovery** (in two parts: M2.5a right after S14.5, M2.5b after M3.5)
- M2.5a targets New York startups with 2–50 people, using team size from the YC directory.
- Candidate loaders (seed import, YC dump, optional ATS-directory file), probe with team size, title and location filters, reviewable promote onto the watchlist, hot/cold polling metadata.
- ✅ New matching companies can enter the watchlist without hand-editing YAML for each one; daily ingest still respects priority and budget.

**M2.6: Job-alert email ingest**
- Gmail read-only + alert parsers (E12 stories S12.1–S12.2). Catches non-Greenhouse/Lever/Ashby employers early.
- ✅ Alert jobs flow through the same filters and scoring as board jobs.

**M2.7: Hacker News "Who's Hiring"**
- HN adapter with LLM field extraction.
- ✅ The latest thread's postings are ingested and flow through filters and scoring.

**🚀 Ship v1:** README with architecture diagram, eval results and screenshots; short write-up for the portfolio site.

**M4: Embedding-based duplicate detection + source stats**
**M5: Gmail (read-only) for alert-email ingestion and reply detection; follow-up reminders after 5–7 business days**
**M6: Outreach drafts (verified the same way, never sent automatically)**
**M7 (optional): Expose Talent Radar as an MCP server (search jobs, get assessment, get drafts) for use from Claude or Cursor**

---

## 13. Coding guidelines for the agent

- Follow `AGENTS.md`.
- Use type hints everywhere and keep functions small and testable.
- Never call real LLMs or external HTTP in unit tests. Use saved samples and mocks. Mark live tests with `@pytest.mark.live`.
- Tests that need the database are marked `@pytest.mark.db`, use the rolled-back `db_session` fixture, and run in CI against a Postgres service container.
- Tests use `profile/*.example.yaml`, never the real profile.
- Keep prompts in `prompts/`, not hardcoded in Python.
- Keep every LLM call behind `llm/client.py` so models and providers can be swapped and every call gets logged.
- Prefer simple, readable code over clever abstractions. This repo will be read by interviewers.
- Update the README as features land.
