# Rules for coding-agent sessions

These apply to every session in this repo. `PROJECT_PLAN.md` describes what we're building; `BACKLOG.md` lists the stories; `ARCHITECTURE.md` describes what's built so far (read it before exploring the code).

## Scope
- Implement exactly one story per session: the one named in the prompt. Don't start others.
- Only touch files the story needs. If another file must change, say so in the summary.
- If the spec is ambiguous or contradicts itself, stop and ask. Don't guess.
- List every assumption you made in the final summary.

## Tests
- Never weaken, skip or delete an existing test to make new code pass. If an existing test looks wrong, stop and explain why.
- No real LLM or network calls in unit tests. Use fixtures, `tests/fakes.py` and mocked transports.
- Database tests are marked `@pytest.mark.db` and use the `db_session` fixture (each test runs in a rolled-back transaction).
- Live tests are marked `@pytest.mark.live` and are skipped by default.
- Tests use `profile/*.example.yaml`, never the real profile files.

## Code
- All Python lives in `src/talent_radar/`. Read data files (`config/`, `profile/`, `prompts/`) through paths from `talent_radar.config`, never by importing them or using `sys.path` tricks.
- Every LLM call goes through `talent_radar.llm.client`. Prompts live in `prompts/`, not in Python strings.
- Use only the dependencies approved in `PROJECT_PLAN.md` (Hard rule 7). Ask before adding anything else.
- Job status changes go through `transition_status()` and the transition table in `PROJECT_PLAN.md` §4.

## Hard rules (summary; see `PROJECT_PLAN.md` §2)
- Nothing is ever submitted or sent to anyone other than Daniel (`DIGEST_TO`).
- No LinkedIn scraping.
- No generated sentence without `source_ids` that trace to the experience bank.
- No secrets in code; new settings go in `.env.example`.

## Finishing
Run `make lint` and `make test` (with the database up). Then summarize: what changed, assumptions made, and how to verify it manually.
