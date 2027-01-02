# Talent Radar

A personal job-search agent: it collects postings from public job boards, scores them against my experience, and drafts tailored resumes where every sentence traces back to a real fact. Nothing is ever submitted or sent automatically.

Work in progress. See `ARCHITECTURE.md` for how the code works today, `PROJECT_PLAN.md` for the full design and `BACKLOG.md` for the stories.

## Setup

Requires [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 if needed), Docker, and Pango for making PDFs:

- **macOS:** `brew install pango`. The app finds Homebrew's copy itself, so there are no paths to set.
- **Debian/Ubuntu:** `sudo apt-get install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0`

```sh
make install     # create .venv and install dependencies
cp .env.example .env
make db-up       # start Postgres + pgvector in Docker and wait until it's healthy
make db-migrate  # apply migrations to DATABASE_URL
make test
```

The default `.env.example` URLs match `docker-compose.yml` (user, password and database `talent_radar`, on `localhost:5432`). If port 5432 is taken, start the database with `POSTGRES_PORT=5433 make db-up` and change the port in both URLs in `.env`.

### Test database

Tests marked `db` use a separate database, `TEST_DATABASE_URL` (default `talent_radar_test`). The test run creates it if needed and migrates it once per session. Each test runs inside a transaction that is rolled back afterwards, even if the code under test calls `commit()`. If `TEST_DATABASE_URL` isn't set, `db` tests are skipped (or fail, with `pytest --require-db`); if it's set but the database is down, they fail.

### CI

`.github/workflows/ci.yml` runs on every push and pull request: it starts a pgvector Postgres service container, installs Pango, installs the project with `uv sync --locked`, runs `ruff check` and `ruff format --check`, applies migrations, and runs `pytest -m "not live" --require-db`, so `db` tests can't be silently skipped and `live` tests never run. The test run refuses to start if `TEST_DATABASE_URL` equals `DATABASE_URL`.

### Migrations

Alembic migrations live in `src/talent_radar/db/migrations/`. Create one with `uv run alembic revision -m "describe change"`; it reads the database URL from settings, never from `alembic.ini`.

## Configuration

Settings are read from `.env` in the project root (and the environment, which takes precedence), so commands work from any subdirectory. Only `DATABASE_URL` is required; `.env.example` lists every setting. LLM models are set per stage (`LLM_MODEL_EXTRACT`, `_ASSESS`, `_TAILOR`, `_VERIFY`), each falling back to `LLM_MODEL_DEFAULT`. Every model ID must have an entry in `config/llm_prices.yaml`. The LLM client (`talent_radar.llm.client`) is the only code that calls a provider; it uses Anthropic structured output and logs every attempt.

`MAX_DAILY_COST_USD` is a hard limit on LLM spend per day (local time). Before each call the client adds the call's worst-case cost to today's total in `llm_calls`, and raises `BudgetExceeded` without calling the provider if that would pass the limit. Text shared by many calls, such as the profile, is passed as `system=` so Anthropic can cache it; cache reads and writes are priced at their own rates.

`config/companies.yaml` is the **seed / pinned** company list (hand-curated starting watchlist). Each entry has `name`, `ats_type` (`greenhouse`, `lever` or `ashby`), `ats_slug`, `careers_url`, and optional `notes` / `priority`. After import (S2.5), the DB `companies` table is the runtime source of truth.

## Commands

| Command | What it does |
|---|---|
| `make install` | Install dependencies with uv |
| `make lint` | `ruff check` and `ruff format --check` |
| `make format` | Auto-fix lint issues and format code |
| `make test` | Run the test suite (start the database first for `db` tests) |
| `make db-up` / `make db-down` | Start / stop the Postgres container (data is kept in a named volume) |
| `make db-migrate` | Apply Alembic migrations to `DATABASE_URL` |
| `make schedule-install` / `make schedule-uninstall` | Start / stop the daily run at 8:00 (macOS; see [Daily run](#daily-run)) |

The app itself runs as `uv run talent-radar <command>` (or `talent-radar` with `.venv` activated); `talent-radar --help` lists the commands, most of which are placeholders for now. `--verbose` / `-v` turns on debug logs. Logs are JSON lines on stderr, with a `stage` field when a pipeline stage logs.

Implemented commands:
- `uv run talent-radar ingest` — import the seed watchlist and pull jobs from Greenhouse, Lever, and Ashby boards.
- `uv run talent-radar detect-ats <url>` — detect a company's ATS from a careers or board URL and print a YAML snippet for `config/companies.yaml`. Prints `unknown / unsupported ATS` when no supported board is found, and exits with 1 if the site can't be read.
- `uv run talent-radar profile check` — validate `PROFILE_PATH` (default `profile/experience_bank.yaml`) and print a short summary. Copy `profile/experience_bank.example.yaml` to that path before the first check.
- `uv run talent-radar score [--dry-run] [--refilter] [--limit N] [--max-cost USD] [--rescore] [--retry-errored]` — apply hard filters to active `new` jobs, group the same role posted in several locations, then score what's left with the LLM (this costs money), printing progress, cost and elapsed time. `--dry-run` prints filter counts only: it saves nothing and makes no LLM calls. `--max-cost` replaces `MAX_DAILY_COST_USD` for the run and counts everything spent today. `SCORE_CONCURRENCY` in `.env` sets how many jobs are scored at once (default 5). Ctrl+C stops after saving the jobs in progress.
- `uv run talent-radar digest [--preview]` — send yourself the best matches you haven't been shown yet (up to `DIGEST_TOP_N`), by email, Discord or both (`DIGEST_CHANNEL`). See `.env.example` for the settings. `--preview` prints it instead, saves nothing and needs no email or Discord settings. Each job is sent once, so running it again sends the next ones.
- `uv run talent-radar run [--max-cost USD]` — `ingest`, `score` and `digest` in one go. If a stage fails, the others still run, the digest says what failed, and the command exits with 1. `--max-cost` works as in `score`. Running it again the same day sends the next jobs.
- `uv run talent-radar jobs list [--status STATUS] [--min-score N] [--limit N]` — list your open matches (live `scored` jobs and the ones you picked, without `skip`), best first. `--status` shows every job in one status instead.
- `uv run talent-radar shortlist <job_id>... [--note "..."]` — mark jobs you want to apply to and print their links. Run it again with `--note` to change the note.
- `uv run talent-radar tailor <job_id>` — write a resume for a shortlisted job and fact-check it (about $0.16 with Opus writing and Haiku checking). Sentences that fail are rewritten once, then replaced with your base resume's wording or dropped, and the output says which and why. The job becomes `draft_ready`. **The checks can miss things, so read the draft against its sources.** It is then fitted to one page by removing or adding whole bullets, and a preview PDF marked DRAFT is saved in `output/drafts/`. Running it again replaces the draft. Set the models with `LLM_MODEL_TAILOR` and `LLM_MODEL_VERIFY`.
- `uv run talent-radar mark-applied <job_id> [--channel "..."] [--contact "..."] [--note "..."] [--date YYYY-MM-DD]` — record an application you submitted yourself; nothing is sent. Sets a follow-up date 5 business days later. Works on jobs you haven't shortlisted. Run it again to correct the details. See them with `jobs list --status applied`.
- `uv run talent-radar render-base` — turn `profile/base_resume.yaml` into `output/base_resume.pdf`, and print the page count and the space left. Warns if it runs over one page; it never shrinks or cuts anything to fit.
- `uv run talent-radar web [--port N] [--no-open]` — open the jobs page in your browser (`http://127.0.0.1:8765`), with tabs for Matches, Shortlisted and Applied. Its buttons do the same as `shortlist` and `mark-applied`, and "Not interested" closes a job for good. **Generate resume** does the same as `tailor` in the background (about $0.16, one at a time); when it's done, the card shows what the checks changed and a preview. **Approve and download** saves the final PDF in `output/resumes/` and downloads it. Nothing is sent. Only this computer can reach it. Ctrl+C stops it.

- `uv run talent-radar discover candidates [--source yc]` — load or refresh possible companies from a file you downloaded (see [Company discovery](#company-discovery)). It doesn't change the watchlist or cost anything.
- `uv run talent-radar discover probe [--limit N] [--source yc] [--max-team-size N] [--location TEXT] [--hiring-only] [--recheck-days N]` — find candidates' Greenhouse, Lever or Ashby boards and count the roles that pass your title and location rules. Free, and the watchlist is unchanged. It checks up to 200 companies (`--limit`), and skips ones checked in the last 30 days (`--recheck-days`). `--max-team-size`, `--location` and `--hiring-only` leave out companies where that isn't known. A board marked "guessed" was found only by the company's name, so **it may belong to another company**. Ctrl+C keeps what is done.

### Company discovery

Candidates are companies that could join the watchlist. They are stored separately and are never polled or scored. The first source is the Y Combinator directory, from the public [yc-oss](https://github.com/yc-oss/api) dump (about 11 MB):

```sh
curl -fL https://yc-oss.github.io/api/companies/all.json -o config/discovery_sources/yc.json
uv run talent-radar discover candidates
```

The file is git-ignored because its publisher states no license, so don't commit it. To refresh, download it again and rerun the command. That updates each company's facts, keeps your notes and progress, and rejects companies YC no longer lists as active (unless you promoted them). Companies with no website are skipped.

Then check which of them have a matching role:

```sh
uv run talent-radar discover probe --source yc --max-team-size 50 --location "New York" --hiring-only
```

Do both about once a month: download a fresh YC file, load it, and probe. Roles open and close, so a company with nothing today may have a match next month.

### Daily run

`make schedule-install` makes launchd run the pipeline every day at 8:00 on a Mac. Run it again if you move the repo or change the plist. `make schedule-uninstall` removes it.

- **What runs:** `scripts/daily_run.sh` starts Docker Desktop and the database if needed, waits up to two minutes for the network, then runs `talent-radar run`. The plist template is `config/launchd/com.talent-radar.daily.plist`; change the time there.
- **To test it now:** `launchctl kickstart gui/$(id -u)/com.talent-radar.daily`. This is a real run: it spends LLM budget and sends a digest.
- **Log:** `~/Library/Logs/talent-radar.log`. It is never trimmed.
- **If the Mac was asleep at 8:00,** the run starts when it wakes. If it was shut down or you were logged out, that day is skipped; run `talent-radar run` yourself.
- **The Mac is kept awake during a run,** but closing the lid still puts it to sleep.
- **No digest at all** means the database or Docker didn't start, or sending failed. The log says which.

**Why not GitHub Actions?** Its machines are deleted after each run and can't reach a database on your Mac, so job statuses, past digests and the daily budget would be lost. It would need a hosted Postgres, with your profile and keys stored as secrets.

The experience bank schema lives in `talent_radar.profile`, and the resume schemas in `talent_radar.resume`. Your default resume goes in `profile/base_resume.yaml`: copy `profile/base_resume.example.yaml` to start, then run `render-base`. Tests load the example files, never the real ones.

The LLM client is a library used by `score` and `tailor`. It is not a CLI command of its own. Unit tests mock the provider and never need `LLM_API_KEY`. Prompts live in `prompts/<name>_v<N>.md` with YAML front matter; `load_prompt(name)` returns the latest version unless a version is given.

Tests marked `live` (real network or LLM calls) are skipped by default. Run them with `uv run pytest --run-live`.
