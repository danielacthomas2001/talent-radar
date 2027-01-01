"""Fit a fact-checked resume to one page by removing or adding whole bullets (S8.8).

Nothing is reworded or shrunk. Added bullets come from the base resume and go through the full
fact check first.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator

from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import SQLAlchemyError

from talent_radar.config import ConfigError
from talent_radar.pipeline.factcheck import Ask, supported_bullets
from talent_radar.profile import ExperienceBank
from talent_radar.render.pdf import RenderedResume, render_resume
from talent_radar.resume import ResumeEntry, SourcedText, TailoredResume, assemble_resume

logger = logging.getLogger(__name__)

# Less than this isn't worth filling: most bullets take two lines.
FILL_FROM_LINES = 4
# The most relevant project keeps this many bullets while roles still have some to spare.
TOP_PROJECT_BULLETS = 2


class BulletChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    where: str
    text: str


class PageFit(BaseModel):
    """How the saved resume fits, and what was changed to get there."""

    model_config = ConfigDict(extra="forbid")

    page_count: int
    space_left: float  # points; 0 when it runs over one page
    lines_left: int
    removed: list[BulletChange]
    added: list[BulletChange]
    notes: list[str]

    @property
    def fits(self) -> bool:
        return self.page_count == 1


def fit_to_page(
    bank: ExperienceBank,
    base: TailoredResume,
    resume: TailoredResume,
    ask: Ask,
    *,
    avoid: frozenset[str] = frozenset(),
    on_progress: Callable[[str], None] | None = None,
) -> tuple[TailoredResume, RenderedResume, PageFit]:
    """Return a copy of `resume` that fits one page if possible, its PDF, and what changed.

    `avoid` holds sentences that already failed the fact check, so they aren't added back.
    """
    report = on_progress or (lambda _step: None)
    resume = resume.model_copy(deep=True)
    removed: list[BulletChange] = []
    added: list[BulletChange] = []
    notes: list[str] = []

    def render() -> RenderedResume:
        return render_resume(assemble_resume(bank, resume))

    report("fitting the page")
    page = render()
    while not page.fits_one_page and (change := _remove_one(resume)) is not None:
        removed.append(change)
        page = render()

    if not removed and page.fits_one_page and page.lines_left >= FILL_FROM_LINES:
        unused = list(_unused_bullets(base, resume, avoid))
        try:
            unused = supported_bullets(bank, ask, unused) if unused else []
        except (ConfigError, SQLAlchemyError):
            raise
        except Exception as error:
            # The resume is finished without this, so a failed call must not lose it.
            logger.warning("couldn't check extra bullets", extra={"error": str(error)})
            notes.append("Nothing was added, because the extra bullets couldn't be checked")
            unused = []
        entries = {entry.entry_id: entry for entry in resume.experience + resume.projects}
        for where, bullet in unused:
            entries[where].bullets.append(bullet)
            longer = render()
            if longer.fits_one_page:
                page = longer
                added.append(BulletChange(where=where, text=bullet.text))
            else:
                entries[where].bullets.pop()  # a shorter one may still fit

    if not page.fits_one_page:
        notes.append(
            f"It's still {page.page_count} pages, and there is nothing left to remove without "
            "emptying a role. Shorten its bullets before using it"
        )
    return (
        resume,
        page,
        PageFit(
            page_count=page.page_count,
            space_left=page.space_left,
            lines_left=page.lines_left,
            removed=removed,
            added=added,
            notes=notes,
        ),
    )


def _remove_one(resume: TailoredResume) -> BulletChange | None:
    """Remove the least important bullet. None when every role and the top project has one left.

    Projects and bullets are listed most relevant first, and roles newest first.
    """
    entry: ResumeEntry | None = None
    if len(resume.projects) > 1:
        entry = resume.projects[-1]
    elif resume.projects and len(resume.projects[0].bullets) > TOP_PROJECT_BULLETS:
        entry = resume.projects[0]
    else:
        # The oldest role first, then whatever the top project can spare.
        candidates = [*reversed(resume.experience), *resume.projects]
        entry = next((item for item in candidates if len(item.bullets) > 1), None)
    if entry is None:
        return None
    bullet = entry.bullets.pop()
    if not entry.bullets:
        resume.projects.remove(entry)
    return BulletChange(where=entry.entry_id, text=bullet.text)


def _unused_bullets(
    base: TailoredResume, resume: TailoredResume, avoid: frozenset[str]
) -> Iterator[tuple[str, SourcedText]]:
    """Base bullets for the entries shown that don't repeat a fact already there."""
    from_base = {entry.entry_id: entry.bullets for entry in base.experience + base.projects}
    for entry in resume.experience + resume.projects:
        covered = {source for bullet in entry.bullets for source in bullet.source_ids}
        for bullet in from_base.get(entry.entry_id, []):
            if bullet.text not in avoid and covered.isdisjoint(bullet.source_ids):
                covered |= set(bullet.source_ids)
                yield entry.entry_id, bullet


def format_fit(fit: PageFit) -> list[str]:
    size = f"1 page, lines left: {fit.lines_left}" if fit.fits else f"{fit.page_count} pages"
    lines = [f"ONE-PAGE FIT ({size})"]
    lines += [f"  REMOVED {item.where}: {item.text}" for item in fit.removed]
    lines += [f"  ADDED {item.where}: {item.text}" for item in fit.added]
    lines += [f"  {'NOTE' if fit.fits else 'WARNING'}: {note}" for note in fit.notes]
    return lines
