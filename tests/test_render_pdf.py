"""S8.2: rendering a resume to PDF."""

from __future__ import annotations

import builtins
import os
from collections.abc import Iterator
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader
from typer.testing import CliRunner

from talent_radar.cli import app
from talent_radar.config import get_settings
from talent_radar.profile import load_profile
from talent_radar.render.pdf import RenderError, _homebrew_libraries, render_resume
from talent_radar.resume import (
    AssembledResume,
    assemble_resume,
    build_base_resume,
    load_base_resume,
)

PROFILE_DIR = Path(__file__).resolve().parents[1] / "profile"


@pytest.fixture
def resume() -> AssembledResume:
    bank = load_profile(PROFILE_DIR / "experience_bank.example.yaml")
    base = load_base_resume(PROFILE_DIR / "base_resume.example.yaml")
    return assemble_resume(bank, build_base_resume(bank, base))


def with_bullets(resume: AssembledResume, bullets: list[str]) -> AssembledResume:
    return replace(resume, experience=[replace(resume.experience[0], bullets=bullets)])


def read(pdf: bytes) -> PdfReader:
    return PdfReader(BytesIO(pdf))


def text_of(pdf: bytes) -> str:
    """All text, with line breaks turned into spaces."""
    return " ".join(" ".join(page.extract_text() for page in read(pdf).pages).split())


def test_example_resume_is_one_readable_page(resume: AssembledResume) -> None:
    rendered = render_resume(resume)
    text = text_of(rendered.pdf)

    assert rendered.pdf.startswith(b"%PDF")
    assert rendered.page_count == len(read(rendered.pdf).pages) == 1
    assert rendered.fits_one_page
    assert resume.name in text
    for section in resume.experience + resume.projects:
        for bullet in section.bullets:
            assert bullet in text


def test_sections_and_headers_are_read_in_order(resume: AssembledResume) -> None:
    text = text_of(render_resume(resume).pdf)
    role = resume.experience[0]
    expected = [
        resume.name,
        resume.email,
        "PROFESSIONAL SUMMARY",
        "EXPERIENCE",
        f"{role.title} {role.dates}",
        f"{role.company} {role.location}",
        "PROJECTS",
        "EDUCATION",
        "SKILLS",
        f"{resume.skills[0].name}: {', '.join(resume.skills[0].skills)}",
    ]

    positions = [text.find(item) for item in expected]

    assert -1 not in positions
    assert positions == sorted(positions)


def test_page_is_letter_size_with_bundled_fonts_and_no_images(resume: AssembledResume) -> None:
    page = read(render_resume(resume).pdf).pages[0]
    fonts = {str(font.get_object()["/BaseFont"]) for font in page["/Resources"]["/Font"].values()}

    assert (page.mediabox.width, page.mediabox.height) == (612, 792)
    assert fonts and all("Resume-Serif" in font for font in fonts)
    assert not page.images


def test_links_are_clickable(resume: AssembledResume) -> None:
    linked = replace(resume, links=["github.com/someone", "https://example.com/me"])

    page = read(render_resume(linked).pdf).pages[0]

    targets = [note.get_object()["/A"]["/URI"] for note in page["/Annots"]]
    assert targets == ["https://github.com/someone", "https://example.com/me"]


def test_special_characters_are_shown_as_text(resume: AssembledResume) -> None:
    bullet = "Fixed <b>flaky</b> workflow & C++ tests {{ name }} for José"

    assert bullet in text_of(render_resume(with_bullets(resume, [bullet])).pdf)


def test_optional_parts_can_be_missing(resume: AssembledResume) -> None:
    text = text_of(render_resume(replace(resume, phone=None, links=[], projects=[])).pdf)

    assert "PROJECTS" not in text
    assert "None" not in text
    assert " | " not in text


def test_space_left_shrinks_by_the_lines_added(resume: AssembledResume) -> None:
    before = render_resume(with_bullets(resume, ["One line."] * 2))
    after = render_resume(with_bullets(resume, ["One line."] * 5))

    assert before.space_left - after.space_left == pytest.approx(3 * 13.1, abs=0.3)


def test_space_left_reaches_zero_when_the_page_is_full(resume: AssembledResume) -> None:
    """The lines reported as left really fit, and going well past them doesn't."""
    start = render_resume(with_bullets(resume, ["One line."]))
    fitting = int(start.space_left / 13.1)

    full = render_resume(with_bullets(resume, ["One line."] * (1 + fitting)))
    over = render_resume(with_bullets(resume, ["One line."] * (3 + fitting)))

    assert full.fits_one_page
    assert full.space_left < 13.1
    assert not over.fits_one_page
    assert (over.page_count, over.space_left, over.lines_left) == (2, 0.0, 0)


def test_missing_pango_gives_a_clear_error(
    resume: AssembledResume, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_import = builtins.__import__

    def fail(name: str, *args: object, **kwargs: object) -> object:
        if name == "weasyprint":
            raise OSError("cannot load library 'libpango'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail)

    with pytest.raises(RenderError, match="brew install pango"):
        render_resume(resume)


@pytest.mark.parametrize("before", [None, "/custom/lib"])
def test_library_path_is_restored(before: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "DYLD_FALLBACK_LIBRARY_PATH"
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.delenv(name, raising=False)
    if before:
        monkeypatch.setenv(name, before)

    with _homebrew_libraries():
        inside = os.environ[name].split(":")

    assert "/opt/homebrew/lib" in inside
    assert before is None or inside[0] == before
    assert os.environ.get(name) == before


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A temporary project folder whose profile files are copies of the examples."""
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("PROFILE_PATH", str(PROFILE_DIR / "experience_bank.example.yaml"))
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused")
    get_settings.cache_clear()
    base_path = get_settings().base_resume_path
    base_path.parent.mkdir()
    base_path.write_bytes((PROFILE_DIR / "base_resume.example.yaml").read_bytes())
    yield tmp_path
    get_settings.cache_clear()


def test_render_base_saves_the_pdf(project: Path) -> None:
    result = CliRunner().invoke(app, ["render-base"])

    assert result.exit_code == 0, result.output
    assert "1 page. Space left:" in result.output
    assert "Warning" not in result.output
    assert len(read((project / "output/base_resume.pdf").read_bytes()).pages) == 1


def test_render_base_warns_when_over_one_page(project: Path) -> None:
    path = get_settings().base_resume_path
    long_text = "Built a reporting service. " * 400
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "Backend engineer building Python services and data pipelines.", long_text
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, ["render-base"])

    assert result.exit_code == 0, result.output
    assert "Warning: it's 2 pages" in result.output
    assert (project / "output/base_resume.pdf").exists()


def test_render_base_reports_a_missing_base_resume(project: Path) -> None:
    get_settings().base_resume_path.unlink()

    result = CliRunner().invoke(app, ["render-base"])

    assert result.exit_code == 1
    assert "Base resume not found" in result.output
    assert not (project / "output").exists()
