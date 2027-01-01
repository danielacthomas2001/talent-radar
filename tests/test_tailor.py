"""S8.3: tailored drafts, with a fake LLM."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fakes import FakeLLMClient
from talent_radar.cli import app
from talent_radar.config import Settings
from talent_radar.db.models import Assessment, Draft, DraftStatus, Job, JobStatus, LlmCall
from talent_radar.llm.client import BudgetExceeded, LLMOutputError
from talent_radar.llm.providers import (
    StructuredProviderResult,
    TokenUsage,
    json_schema_for_anthropic,
)
from talent_radar.pipeline import tailor
from talent_radar.pipeline.tailor import (
    REPLACED,
    TAILOR_MAX_TOKENS,
    DraftContent,
    TailorAnswer,
    TailorError,
    build_tailor_prompt,
    format_draft,
    tailor_job,
)
from talent_radar.pipeline.tracking import close_job
from talent_radar.profile import BannedTerm, ExperienceBank, load_profile
from talent_radar.resume import BaseResume, build_base_resume, load_base_resume

PROFILE_DIR = Path(__file__).resolve().parents[1] / "profile"
SECRET = "Project Bluebird"


@pytest.fixture
def bank() -> ExperienceBank:
    return load_profile(PROFILE_DIR / "experience_bank.example.yaml")


@pytest.fixture
def base() -> BaseResume:
    return load_base_resume(PROFILE_DIR / "base_resume.example.yaml")


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        llm_model_default="claude-haiku-5-5",
        llm_model_tailor="claude-opus-5-6",
        llm_api_key="test-key",
        max_daily_cost_usd=2,
    )


@pytest.fixture
def answer() -> dict[str, Any]:
    return {
        "resume": {
            "summary": [
                {"text": "Backend engineer who builds APIs.", "source_ids": ["northwind.api"]}
            ],
            # Not in the base resume's order.
            "experience": [
                {
                    "entry_id": "harbor",
                    "bullets": [{"text": "Wrote ETL jobs.", "source_ids": ["harbor.etl"]}],
                },
                {
                    "entry_id": "northwind",
                    "bullets": [{"text": "Built an API.", "source_ids": ["northwind.api"]}],
                },
            ],
            "projects": [
                {
                    "entry_id": "compiler",
                    "bullets": [{"text": "Wrote a parser.", "source_ids": ["compiler.parser"]}],
                }
            ],
            "skill_ids": ["skill.fastapi", "skill.python"],
        },
        "notes": {
            "angle": "Leads with API work.",
            "stretches": ["'builds APIs' rests on one service"],
            "questions": ["Have you used Kafka?"],
        },
    }


def add_job(session: Session, **overrides: object) -> Job:
    values: dict[str, object] = {
        "company_name": "Acme Labs",
        "source": "greenhouse",
        "source_job_id": "one",
        "url": "https://example.com/one",
        "title": "Backend Engineer",
        "location": "New York, NY",
        "description_text": "Build APIs with Kafka {and braces}.",
        "dedupe_key": "one",
        "description_hash": "a" * 64,
        "status": JobStatus.SHORTLISTED,
        "status_reason": "I like their API product",
    }
    values.update(overrides)
    job = Job(**values)  # type: ignore[arg-type]
    session.add(job)
    session.flush()
    return job


def add_assessment(session: Session, job: Job) -> Assessment:
    requirements = [
        {
            "text": "Python APIs",
            "importance": "must",
            "status": "met",
            "fact_ids": ["northwind.api", "deleted.fact"],
        },
        {"text": "Kafka", "importance": "must", "status": "missing", "fact_ids": []},
    ]
    assessment = Assessment(
        job_id=job.id,
        model="m",
        prompt_version="assess_v1",
        fit_score=80,
        decision="apply",
        evidence={
            "requirements": requirements,
            "years_requested": None,
            "blockers": [],
            "role_family": "backend",
            "public_sector": False,
            "level_estimate": "junior",
            "red_flags": [],
            "reasoning": "Strong API match.",
        },
        matches=[],
        gaps=[],
        red_flags=[],
        level_estimate="junior",
        reasoning="Strong API match.",
        tokens_in=1,
        tokens_out=1,
        cost_usd=Decimal("0.001"),
    )
    session.add(assessment)
    session.flush()
    return assessment


def drafts(session: Session) -> list[Draft]:
    return list(session.scalars(select(Draft).order_by(Draft.id)))


# --- Drafting ---


@pytest.mark.db
def test_draft_is_saved_and_headers_come_from_the_bank(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("tailor", answer)
    job = add_job(db_session)
    assessment = add_assessment(db_session, job)
    steps: list[str] = []

    result = tailor_job(db_session, settings, bank, base, job.id, on_progress=steps.append)

    page = result.assembled
    assert [(role.company, role.title, role.dates) for role in page.experience] == [
        (role.company, role.title, role.dates) for role in bank.experience
    ]
    assert [group.skills for group in page.skills] == [["FastAPI", "Python"]]
    assert page.name == bank.person.name

    [draft] = drafts(db_session)
    content = DraftContent.model_validate(draft.content)
    assert draft.id == result.draft_id
    assert draft.status == DraftStatus.DRAFT
    assert content == result.content
    assert content.notes.angle == "Leads with API work."
    assert content.shortlist_note == "I like their API product"
    assert content.assessment_id == assessment.id
    assert (content.model, content.prompt_version) == ("claude-opus-5-6", "tailor_v1")
    assert job.status == JobStatus.SHORTLISTED  # not verified yet
    assert steps == ["drafting"]


@pytest.mark.db
def test_notes_are_not_on_the_resume(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("tailor", answer)

    result = tailor_job(db_session, settings, bank, base, add_job(db_session).id)

    page = repr(result.assembled)
    for text in ["Leads with API work.", "rests on one service", "Kafka", "I like their"]:
        assert text not in page


@pytest.mark.db
def test_terminal_output_shows_sources_and_a_warning(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("tailor", answer)

    output = format_draft(tailor_job(db_session, settings, bank, base, add_job(db_session).id))

    assert "NOT FULLY FACT-CHECKED" in output
    assert "RULE CHECK (4 pass, 0 warn, 0 fail)" in output
    assert "  - Built an API.\n      from northwind.api" in output
    assert output.index("Northwind Labs") < output.index("Harbor Analytics")
    assert "Have you used Kafka?" in output


@pytest.mark.db
def test_rule_check_problems_are_shown_but_do_not_block(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient
) -> None:
    answer["resume"]["experience"][0]["bullets"][0]["text"] = "Led 9 ETL jobs."
    fake_llm.set_response("tailor", answer)

    output = format_draft(tailor_job(db_session, settings, bank, base, add_job(db_session).id))

    assert "FAIL harbor 1: 9 isn't in the cited facts" in output
    assert 'WARN harbor 1: the cited facts don\'t say "led"' in output
    assert len(drafts(db_session)) == 1


@pytest.mark.db
def test_unknown_and_repeated_skills_are_dropped_with_a_warning(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient, caplog
) -> None:
    answer["resume"]["skill_ids"] = ["skill.python", "skill.kafka", "skill.python"]
    fake_llm.set_response("tailor", answer)

    result = tailor_job(db_session, settings, bank, base, add_job(db_session).id)

    assert result.content.resume.skill_ids == ["skill.python"]
    assert result.content.dropped_skill_ids == ["skill.kafka"]
    assert "unknown skills dropped" in caplog.text


@pytest.mark.db
@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: r["summary"][0].pop("source_ids"), "source_ids"),
        (lambda r: r["summary"][0].update(source_ids=[]), "source_ids"),
        (lambda r: r["experience"][0]["bullets"][0].update(source_ids=[]), "source_ids"),
        (
            lambda r: r["experience"][0]["bullets"][0].update(source_ids=["harbor.made_up"]),
            "harbor bullet 1: unknown fact id: harbor.made_up",
        ),
        (
            lambda r: r["experience"][0]["bullets"][0].update(source_ids=["northwind.api"]),
            "northwind.api belongs to another entry",
        ),
        (lambda r: r["experience"].pop(0), "experience is missing harbor"),
        (
            lambda r: r["experience"][0].update(entry_id="ledger"),
            "ledger can't be shown under experience",
        ),
        (lambda r: r["projects"][0].update(entry_id="nowhere"), "unknown project id: nowhere"),
        (lambda r: r.update(skill_ids=["skill.kafka"]), "skill_ids has no ID"),
    ],
)
def test_bad_ids_are_rejected_before_saving(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient, change, message
) -> None:
    change(answer["resume"])
    fake_llm.set_response("tailor", answer)
    job = add_job(db_session)

    with pytest.raises(TailorError, match=message):
        tailor_job(db_session, settings, bank, base, job.id)

    assert drafts(db_session) == []
    assert job.status == JobStatus.SHORTLISTED
    assert job.status_reason == "I like their API product"


# --- Which jobs ---


@pytest.mark.db
@pytest.mark.parametrize(
    "status", [s for s in JobStatus if s != JobStatus.SHORTLISTED], ids=lambda s: s.value
)
def test_only_shortlisted_jobs_can_be_tailored(
    db_session: Session, settings, bank, base, fake_llm: FakeLLMClient, status: JobStatus
) -> None:
    job = add_job(db_session, status=status)

    with pytest.raises(TailorError, match="only shortlisted jobs"):
        tailor_job(db_session, settings, bank, base, job.id)

    assert fake_llm.calls == []


@pytest.mark.db
def test_closed_postings_are_refused(
    db_session: Session, settings, bank, base, fake_llm: FakeLLMClient
) -> None:
    job = add_job(db_session, is_active=False)

    with pytest.raises(TailorError, match="no longer on the company's board"):
        tailor_job(db_session, settings, bank, base, job.id)

    assert fake_llm.calls == []


@pytest.mark.db
def test_a_job_closed_while_drafting_gets_no_draft(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient, monkeypatch
) -> None:
    fake_llm.set_response("tailor", answer)
    job = add_job(db_session)
    write = fake_llm.complete_structured

    def close_then_write(*args: Any, **kwargs: Any) -> Any:
        close_job(db_session, job.id)
        return write(*args, **kwargs)

    monkeypatch.setattr(fake_llm, "complete_structured", close_then_write)

    with pytest.raises(TailorError, match="its status is closed"):
        tailor_job(db_session, settings, bank, base, job.id)

    assert drafts(db_session) == []


@pytest.mark.db
def test_a_new_draft_replaces_the_old_one_only_when_it_works(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("tailor", [answer, LLMOutputError("cut off"), answer])
    job = add_job(db_session)

    first = tailor_job(db_session, settings, bank, base, job.id)
    with pytest.raises(TailorError, match="no draft was written. cut off"):
        tailor_job(db_session, settings, bank, base, job.id)
    assert [draft.status for draft in drafts(db_session)] == [DraftStatus.DRAFT]
    second = tailor_job(db_session, settings, bank, base, job.id)

    old, new = drafts(db_session)
    assert (old.id, new.id) == (first.draft_id, second.draft_id)
    assert (old.status, old.rejection_reason) == (DraftStatus.REJECTED, REPLACED)
    assert new.status == DraftStatus.DRAFT


# --- Prompt ---


@pytest.mark.db
def test_prompt_has_limits_status_and_job_but_no_confidential_names(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient
) -> None:
    bank.experience[0].facts[0].note = "Only four teams use it."
    fake_llm.set_response("tailor", answer)
    job = add_job(db_session)
    add_assessment(db_session, job)

    tailor_job(db_session, settings, bank, base, job.id)

    [call] = fake_llm.calls
    system, prompt = call["system"], call["prompt"]
    assert "Limits: Works on a team of five. Don't claim to have led it." in system
    assert "Limits: Only four teams use it." in system
    assert "4 product teams. [live]" in system
    assert "### ledger: Personal Ledger (personal project, Jan 2025 – Mar 2025) [prototype]" in (
        system
    )
    assert "- vector databases" in system
    for fact in bank.all_facts():
        assert f"- {fact.id} {fact.text}" in system
    for skill in bank.skills:
        assert f"{skill.id} {skill.name}:" in system
    assert "Build APIs with Kafka {and braces}." in prompt
    assert "- [must, met] Python APIs (northwind.api)\n" in prompt
    assert "- [must, missing] Kafka" in prompt
    assert "I like their API product" in prompt
    assert bank.never_mention == [SECRET]
    assert "bluebird" not in (system + prompt).lower()
    assert call["prompt_version"] == "tailor_v1"


def test_roles_outside_the_base_resume_are_background(
    bank: ExperienceBank, base: BaseResume
) -> None:
    base.experience = base.experience[:1]

    system = build_tailor_prompt(bank, build_base_resume(bank, base)).system

    assert system.index("### northwind") < system.index("## Projects")
    assert system.index("## Background") < system.index("### harbor") < system.index("## Skills")


@pytest.mark.db
def test_a_job_without_an_assessment_can_be_tailored(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("tailor", answer)

    result = tailor_job(
        db_session, settings, bank, base, add_job(db_session, status_reason=None).id
    )

    assert "No review was saved" in fake_llm.calls[0]["prompt"]
    assert result.content.assessment_id is None
    assert result.content.shortlist_note is None


@pytest.mark.db
def test_confidential_names_in_an_old_assessment_are_left_out(
    db_session: Session, settings, bank, base, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("tailor", answer)
    job = add_job(db_session)
    assessment = add_assessment(db_session, job)
    assessment.evidence = {**assessment.evidence, "reasoning": f"Strong match from {SECRET}."}
    db_session.flush()

    tailor_job(db_session, settings, bank, base, job.id)

    prompt = fake_llm.calls[0]["prompt"]
    assert "Bluebird" not in prompt
    assert "Python APIs" in prompt


def test_schema_can_be_sent_to_the_provider(bank: ExperienceBank) -> None:
    assert json_schema_for_anthropic(TailorAnswer)
    assert json_schema_for_anthropic(tailor._checked_answer(bank, ["northwind"], []))


# --- Confidential names ---


def in_note(bank: ExperienceBank, base: BaseResume, job: Job) -> None:
    job.status_reason = f"Like {SECRET}"


def in_fact(bank: ExperienceBank, base: BaseResume, job: Job) -> None:
    bank.experience[1].facts[0].text = "Built project  BLUEBIRD."


def in_entry_note(bank: ExperienceBank, base: BaseResume, job: Job) -> None:
    bank.projects[0].note = f"Never name {SECRET}"


def in_base_bullet(bank: ExperienceBank, base: BaseResume, job: Job) -> None:
    base.experience[0].bullets[0].text = f"Built {SECRET}."  # type: ignore[union-attr]


@pytest.mark.db
@pytest.mark.parametrize(
    ("hide", "place"),
    [
        (in_note, "the shortlist note"),
        (in_fact, "harbor.etl"),
        (in_entry_note, "ledger"),
        (in_base_bullet, "the base resume's northwind bullets"),
    ],
)
def test_confidential_names_stop_the_call_without_being_repeated(
    db_session: Session, settings, bank, base, fake_llm: FakeLLMClient, hide, place: str
) -> None:
    job = add_job(db_session)
    hide(bank, base, job)

    with pytest.raises(TailorError) as caught:
        tailor_job(db_session, settings, bank, base, job.id)

    assert place in str(caught.value)
    assert "bluebird" not in str(caught.value).lower()
    assert fake_llm.calls == []


@pytest.mark.parametrize(
    ("term", "text", "found"),
    [
        (BannedTerm(term="Project Bluebird"), "the project\nbluebird API", True),
        (BannedTerm(term="Blue"), "Bluebird", False),
        (BannedTerm(term="Go", case_sensitive=True), "go faster", False),
        (BannedTerm(term="Go", case_sensitive=True), "Wrote Go.", True),
        (BannedTerm(term="C++"), "Wrote C++ code", True),
    ],
)
def test_terms_match_whole_words(term: BannedTerm, text: str, found: bool) -> None:
    assert term.found_in(text) is found


def test_never_mention_takes_plain_names_and_case_sensitive_terms(bank: ExperienceBank) -> None:
    data = bank.model_dump()
    data["never_mention"] = ["Bluebird", {"term": "Atlas", "case_sensitive": True}]

    loaded = ExperienceBank.model_validate(data)

    assert loaded.confidential_terms() == [
        BannedTerm(term="Bluebird"),
        BannedTerm(term="Atlas", case_sensitive=True),
    ]
    assert "Atlas" not in repr(loaded)


# --- The real client, with a stub provider ---


class StubProvider:
    """Returns the given answers in order and records what it was asked."""

    def __init__(self, answers: list[Any], max_tokens: int) -> None:
        self.answers = answers
        self.max_tokens = max_tokens
        self.prompts: list[str] = []

    def complete_structured(self, *, model, prompt, schema, system=None):
        self.prompts.append(prompt)
        item = self.answers.pop(0)
        if isinstance(item, Exception):
            raise item
        return StructuredProviderResult(data=item, usage=TokenUsage(tokens_in=1000, tokens_out=100))


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> Iterator[StubProvider]:
    provider = StubProvider([], 0)

    def build(_settings: Settings, *, max_tokens: int) -> StubProvider:
        provider.max_tokens = max_tokens
        return provider

    monkeypatch.setattr("talent_radar.llm.client.build_provider", build)
    yield provider


@pytest.mark.db
def test_a_wrong_source_is_retried_once_with_the_reason(
    db_session: Session, settings, bank, base, answer, stub: StubProvider
) -> None:
    bad = copy.deepcopy(answer)
    bad["resume"]["summary"][0]["source_ids"] = ["made.up"]
    stub.answers = [bad, answer]

    result = tailor_job(db_session, settings, bank, base, add_job(db_session).id)

    assert "summary sentence 1: unknown fact id: made.up" in stub.prompts[1]
    assert stub.max_tokens == TAILOR_MAX_TOKENS
    assert result.cost_usd == Decimal("0.012")  # both calls: 2 x (1000 x $4 + 100 x $20) / 1M


@pytest.mark.db
def test_failed_calls_still_count_towards_the_budget(
    db_session: Session, settings, bank, base, stub: StubProvider
) -> None:
    stub.answers = [{"resume": "nonsense"}, RuntimeError("connection reset")]
    job = add_job(db_session)

    with pytest.raises(TailorError, match="the AI call failed. connection reset"):
        tailor_job(db_session, settings, bank, base, job.id)
    db_session.rollback()  # what session_scope() does after an error

    assert db_session.scalar(select(func.count()).select_from(LlmCall)) == 2


# --- Command ---


@pytest.fixture
def command(db_session: Session, settings, bank, base, monkeypatch) -> CliRunner:
    @contextmanager
    def scope() -> Iterator[Session]:
        yield db_session

    monkeypatch.setattr("talent_radar.cli.session_scope", scope)
    monkeypatch.setattr("talent_radar.cli.get_settings", lambda: settings)
    monkeypatch.setattr("talent_radar.profile.load_profile", lambda: bank)
    monkeypatch.setattr("talent_radar.resume.load_base_resume", lambda: base)
    return CliRunner()


@pytest.mark.db
def test_command_prints_the_draft(
    db_session: Session, command: CliRunner, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("tailor", answer)

    result = command.invoke(app, ["tailor", str(add_job(db_session).id)])

    assert result.exit_code == 0, result.output
    assert "Built an API." in result.output
    assert "NOT FULLY FACT-CHECKED" in result.output


@pytest.mark.db
def test_command_reports_problems_in_one_line(
    db_session: Session, command: CliRunner, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response(
        "tailor",
        BudgetExceeded(spent=Decimal("0.9"), estimate=Decimal("0.4"), limit=Decimal("1")),
    )

    budget = command.invoke(app, ["tailor", str(add_job(db_session).id)])
    missing = command.invoke(app, ["tailor", "999999"])

    assert (budget.exit_code, missing.exit_code) == (1, 1)
    assert "LLM budget reached" in budget.output
    assert "there is no job with this ID" in missing.output
