"""Render an assembled resume as a PDF and measure how well it fits one page (S8.2)."""

from __future__ import annotations

import logging
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from jinja2 import Environment, PackageLoader, StrictUndefined

from talent_radar.resume import AssembledResume

RENDER_DIR = Path(__file__).resolve().parent
HOMEBREW_LIB_DIRS = ("/opt/homebrew/lib", "/usr/local/lib")  # Apple silicon, Intel

# WeasyPrint measures in CSS pixels (96 per inch); PDFs use points (72 per inch).
POINTS_PER_PIXEL = 0.75
PAGE_MARGIN = 36.0  # points
LINE_HEIGHT = 12.1  # points, one line of body text
END_MARKER = "resume-end"

# The jobs page can preview one resume while another is being fitted. One at a time is safe.
_render_lock = threading.Lock()


class RenderError(Exception):
    """The PDF can't be made on this computer."""


@dataclass(frozen=True)
class RenderedResume:
    """A PDF and how it fits. `space_left` is in points, and 0 when it runs over one page."""

    pdf: bytes
    page_count: int
    space_left: float

    @property
    def fits_one_page(self) -> bool:
        return self.page_count == 1

    @property
    def lines_left(self) -> int:
        """Whole lines of body text that would still fit on the page."""
        return int(self.space_left / LINE_HEIGHT)


def require_pdf_support() -> None:
    """Raise `RenderError` if PDFs can't be made here. Call it before doing paid work."""
    with _render_lock:
        _load_weasyprint()


def render_resume(resume: AssembledResume, *, draft: bool = False) -> RenderedResume:
    """Render `resume` to PDF. Never shrinks or cuts anything to make it fit.

    `draft` adds a watermark, which doesn't change the layout.
    """
    with _render_lock:
        return _render(resume, draft=draft)


def _render(resume: AssembledResume, *, draft: bool) -> RenderedResume:
    document = (
        _load_weasyprint()
        .HTML(string=_render_html(resume, draft=draft), base_url=RENDER_DIR)
        .render()
    )
    page_count = len(document.pages)
    space_left = 0.0
    if page_count == 1:
        page = document.pages[0]
        end_of_content = page.anchors[END_MARKER][1]
        space_left = max(0.0, (page.height - end_of_content) * POINTS_PER_PIXEL - PAGE_MARGIN)
    return RenderedResume(
        pdf=document.write_pdf(), page_count=page_count, space_left=round(space_left, 1)
    )


def _render_html(resume: AssembledResume, *, draft: bool) -> str:
    environment = Environment(
        loader=PackageLoader("talent_radar", "render/templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    environment.filters["href"] = lambda link: link if "://" in link else f"https://{link}"
    template = environment.get_template("resume.html.j2")
    return template.render(
        resume=resume, page_margin=PAGE_MARGIN, end_marker=END_MARKER, draft=draft
    )


def _load_weasyprint() -> ModuleType:
    """Import WeasyPrint only when needed, because it fails without the Pango system library."""
    # It logs every step at INFO, even while loading. Its warnings use another logger.
    logging.getLogger("weasyprint.progress").setLevel(logging.WARNING)
    try:
        with _homebrew_libraries():
            import weasyprint
    except OSError as error:
        raise RenderError(
            "Can't make PDFs: the Pango library wasn't found. On a Mac, run `brew install pango`. "
            "On Linux, see Setup in README.md."
        ) from error
    return weasyprint


@contextmanager
def _homebrew_libraries() -> Iterator[None]:
    """Let the import find Homebrew's libraries, which uv's Python doesn't look for.

    Python reads this variable each time it searches for a library, so setting it here is enough.
    It's restored afterwards so that programs we start don't inherit it.
    """
    if sys.platform != "darwin":
        yield
        return
    name = "DYLD_FALLBACK_LIBRARY_PATH"
    before = os.environ.get(name)
    os.environ[name] = ":".join([*([before] if before else []), *HOMEBREW_LIB_DIRS])
    try:
        yield
    finally:
        if before is None:
            del os.environ[name]
        else:
            os.environ[name] = before
