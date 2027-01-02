"""The `talent-radar` command line."""

import time
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated

import typer

from talent_radar.config import ConfigError, Settings, get_settings
from talent_radar.db.models import JobStatus
from talent_radar.db.session import session_scope
from talent_radar.discover.candidates import DiscoverySource
from talent_radar.logging import configure_logging
from talent_radar.pipeline.ingest import IngestResult, run_ingest
from talent_radar.sources.http import HttpClient, HttpError

if TYPE_CHECKING:
    from talent_radar.notify.deliver import Delivery

MAX_ID = 2**31 - 1  # the largest ID the database can hold

app = typer.Typer(
    help="Talent Radar: collect, score and draft job applications. Nothing is ever sent for you.",
    no_args_is_help=True,
)
profile_app = typer.Typer(help="Experience bank commands.", no_args_is_help=True)
app.add_typer(profile_app, name="profile")
jobs_app = typer.Typer(help="Browse collected jobs.", no_args_is_help=True)
app.add_typer(jobs_app, name="jobs")
discover_app = typer.Typer(help="Find companies for the watchlist.", no_args_is_help=True)
app.add_typer(discover_app, name="discover")


@app.callback()
def main(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show debug logs."),
) -> None:
    configure_logging(verbose=verbose)


def _not_implemented() -> None:
    typer.echo("not implemented")


def _format_duration(seconds: float) -> str:
    minutes, secs = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def _print_elapsed(started: float) -> None:
    typer.echo(f"  {'elapsed':<18} {_format_duration(time.monotonic() - started)}")


def _http_client(settings: Settings) -> HttpClient:
    return HttpClient(
        timeout=settings.http_timeout_seconds,
        min_host_delay_seconds=settings.http_min_host_delay_seconds,
        cache_dir=settings.resolved_http_cache_dir,
    )


def _print_delivery(delivery: "Delivery") -> None:
    if delivery.sent:
        channels = " and ".join(delivery.sent)
        typer.echo(f"digest sent by {channels}: {len(delivery.digest.jobs)} jobs")
    for name, problem in delivery.failed.items():
        typer.echo(f"{name} failed: {problem}", err=True)
    if not delivery.sent:
        typer.echo("Nothing was sent, so these jobs will be in the next digest.", err=True)


def _print_ingest_summary(result: IngestResult) -> None:
    rows = [
        ("fetched", result.fetched),
        ("new", result.new),
        ("updated", result.updated),
        ("duplicate", result.duplicate),
        ("errors", result.errors),
        ("companies polled", result.companies_polled),
        ("companies failed", result.companies_failed),
        ("first poll companies", result.first_poll_companies),
        ("closed", result.closed),
        ("reactivated", result.reactivated),
        ("reopened", result.reopened),
    ]
    typer.echo("ingest summary")
    for label, value in rows:
        typer.echo(f"  {label:<18} {value}")
    if result.error_details:
        typer.echo("errors")
        for detail in result.error_details:
            company = detail.get("company", "?")
            typer.echo(f"  {company}: {detail.get('error', '')}")


@app.command("detect-ats")
def detect_ats_command(url: str) -> None:
    """Detect Greenhouse, Lever, or Ashby from a careers or board URL."""
    from talent_radar.sources.detect_ats import (
        UNKNOWN_ATS_MESSAGE,
        detect_ats,
        format_yaml_snippets,
    )

    settings = get_settings()
    with _http_client(settings) as http:
        try:
            matches = detect_ats(url, http)
        except HttpError as error:
            typer.echo(f"Couldn't check it: {error}", err=True)
            raise typer.Exit(code=1) from error
    if not matches:
        typer.echo(UNKNOWN_ATS_MESSAGE)
        return
    typer.echo(format_yaml_snippets(matches))


@app.command()
def ingest() -> None:
    """Fetch new postings from the company watchlist."""
    started = time.monotonic()
    settings = get_settings()
    with _http_client(settings) as http, session_scope() as session:
        result = run_ingest(session, companies_path=settings.companies_path, http=http)
    _print_ingest_summary(result)
    _print_elapsed(started)


@profile_app.command("check")
def profile_check() -> None:
    """Validate the experience bank and print a short summary."""
    from talent_radar.profile import ProfileError, format_profile_check, load_profile

    try:
        bank = load_profile()
    except ProfileError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    typer.echo(format_profile_check(bank))


@app.command()
def score(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show filter counts only. Saves nothing and makes no LLM calls."
    ),
    refilter: bool = typer.Option(
        False, "--refilter", help="Move filtered-out jobs back to new and re-run filters."
    ),
    limit: int | None = typer.Option(None, "--limit", min=0, help="Score at most N jobs."),
    max_cost: float | None = typer.Option(
        None,
        "--max-cost",
        min=0,
        help="Replace MAX_DAILY_COST_USD for this run. Counts everything spent today.",
    ),
    rescore: bool = typer.Option(False, "--rescore", help="Also score already-scored jobs again."),
    retry_errored: bool = typer.Option(
        False, "--retry-errored", help="Move errored jobs back to new first."
    ),
) -> None:
    """Filter new jobs, then score the ones that pass against the experience bank."""
    from talent_radar.pipeline.assess import format_score_summary, reopen_errored, run_scoring
    from talent_radar.pipeline.filters import format_filter_summary, run_filters
    from talent_radar.profile import ProfileError, load_profile

    try:
        bank = load_profile()
    except ProfileError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    started = time.monotonic()

    def show_progress(done: int, total: int, cost: Decimal) -> None:
        elapsed = time.monotonic() - started
        left = elapsed / done * (total - done)
        typer.echo(
            f"scored {done}/{total}  ${cost:.4f}  elapsed {_format_duration(elapsed)}"
            f"  about {_format_duration(left)} left"
        )

    with session_scope() as session:
        if retry_errored and not dry_run:
            typer.echo(f"errored jobs reopened: {reopen_errored(session)}")
        filtered = run_filters(session, bank, dry_run=dry_run, refilter=refilter)
        typer.echo(format_filter_summary(filtered))
        if dry_run:
            _print_elapsed(started)
            return
        session.commit()
        try:
            scored = run_scoring(
                session,
                get_settings(),
                bank,
                limit=limit,
                max_cost_usd=max_cost,
                rescore=rescore,
                run_id=filtered.run_id,
                on_progress=show_progress,
            )
        except ConfigError as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(code=1) from error
    typer.echo(format_score_summary(scored))
    _print_elapsed(started)


@app.command()
def digest(
    preview: bool = typer.Option(
        False, "--preview", help="Print the digest. Sends and saves nothing."
    ),
) -> None:
    """Send the daily digest to yourself."""
    from talent_radar.notify.deliver import notifiers_for, send_digest
    from talent_radar.pipeline.digest import build_digest, render_markdown

    settings = get_settings()
    if preview:
        with session_scope() as session:
            typer.echo(render_markdown(build_digest(session, top_n=settings.digest_top_n)))
        return
    try:
        notifiers = notifiers_for(settings)
    except ConfigError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    with session_scope() as session:
        delivery = send_digest(session, notifiers, top_n=settings.digest_top_n)
    _print_delivery(delivery)
    if delivery.failed:
        raise typer.Exit(code=1)


@app.command()
def run(
    max_cost: float | None = typer.Option(
        None,
        "--max-cost",
        min=0,
        help="Replace MAX_DAILY_COST_USD for this run. Counts everything spent today.",
    ),
) -> None:
    """Run ingest, score and digest in order. One stage failing doesn't stop the others."""
    from talent_radar.pipeline.assess import format_score_summary
    from talent_radar.pipeline.daily import run_daily

    started = time.monotonic()
    settings = get_settings()
    with _http_client(settings) as http:
        result = run_daily(
            session_scope,
            settings,
            http,
            max_cost_usd=max_cost,
            on_progress=lambda done, total, cost: typer.echo(f"scored {done}/{total}  ${cost:.4f}"),
        )
    if result.ingest:
        _print_ingest_summary(result.ingest)
    if result.score:
        typer.echo(format_score_summary(result.score))
    if result.delivery:
        _print_delivery(result.delivery)
    if result.interrupted:
        typer.echo("Interrupted, so no digest was sent.", err=True)
    _print_elapsed(started)
    for stage, problem in result.failures.items():
        typer.echo(f"{stage} failed: {problem}", err=True)
    if result.failures:
        raise typer.Exit(code=1)


@app.command()
def shortlist(
    job_ids: Annotated[
        list[int],
        typer.Argument(help="Job numbers from the digest or `jobs list`.", min=1, max=MAX_ID),
    ],
    note: str | None = typer.Option(None, "--note", help="Why you want it. Added to every job."),
) -> None:
    """Mark jobs as ones you want to apply to."""
    from talent_radar.pipeline.tracking import TrackingError, shortlist_job

    problems = []
    with session_scope() as session:
        for job_id in dict.fromkeys(job_ids):
            try:
                typer.echo(shortlist_job(session, job_id, note))
            except TrackingError as error:
                problems.append(str(error))
    for problem in problems:
        typer.echo(problem, err=True)
    if problems:
        raise typer.Exit(code=1)


@jobs_app.command("list")
def jobs_list(
    status: Annotated[
        JobStatus | None,
        typer.Option(help="Show every job in this status, instead of your open matches."),
    ] = None,
    min_score: int | None = typer.Option(
        None, "--min-score", min=0, max=100, help="Only jobs scored at least this high."
    ),
    limit: int = typer.Option(25, "--limit", min=1, help="Show at most N jobs."),
) -> None:
    """List your open matches: scored and shortlisted jobs, best first."""
    from rich.console import Console

    from talent_radar.pipeline.tracking import jobs_table, list_jobs

    with session_scope() as session:
        rows, total = list_jobs(session, status=status, min_score=min_score, limit=limit)
        if not rows:
            typer.echo("No jobs match.")
            return
        Console().print(jobs_table(rows))
    more = ". Use --limit to see more" if total > len(rows) else ""
    typer.echo(f"{len(rows):,} of {total:,} jobs{more}")


@discover_app.command("candidates")
def discover_candidates(
    source: Annotated[
        DiscoverySource, typer.Option(help="Which downloaded company list to load.")
    ] = DiscoverySource.YC,
) -> None:
    """Load or refresh possible companies from a file you downloaded. The watchlist is unchanged."""
    from talent_radar.discover.candidates import (
        format_candidate_summary,
        load_source,
        refresh_candidates,
    )

    try:
        records = load_source(source, get_settings())
    except ConfigError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    with session_scope() as session:
        result = refresh_candidates(session, source, records)
    typer.echo(format_candidate_summary(source, result))


@discover_app.command("probe")
def discover_probe(
    limit: int = typer.Option(200, "--limit", min=1, help="Check at most N companies."),
    source: Annotated[
        DiscoverySource | None, typer.Option(help="Only companies from this list.")
    ] = None,
    max_team_size: int | None = typer.Option(
        None, "--max-team-size", min=1, help="Skip larger companies and unknown sizes."
    ),
    location: str | None = typer.Option(
        None, "--location", help='Only companies there, as the list writes it, e.g. "New York".'
    ),
    hiring_only: bool = typer.Option(
        False, "--hiring-only", help="Only companies the list marks as hiring."
    ),
    recheck_days: int = typer.Option(
        30, "--recheck-days", min=0, help="Check again after this many days."
    ),
) -> None:
    """Look for matching roles on candidates' job boards. Free; the watchlist is unchanged."""
    from talent_radar.discover.probe import ProbeFilters, format_probe_summary, run_probe
    from talent_radar.profile import ProfileError, load_profile

    try:
        bank = load_profile()
    except ProfileError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    started = time.monotonic()
    settings = get_settings()
    # No cache, or a recheck would see the old board. Short waits, because some sites are dead.
    http = HttpClient(
        timeout=min(settings.http_timeout_seconds, 15),
        max_retries=1,
        min_host_delay_seconds=settings.http_min_host_delay_seconds,
    )
    with http, session_scope() as session:
        result = run_probe(
            session,
            http,
            bank,
            ProbeFilters(source, max_team_size, location, hiring_only),
            limit=limit,
            recheck_days=recheck_days,
            on_progress=lambda done, total, line: typer.echo(f"{done}/{total}  {line}"),
        )
    typer.echo(format_probe_summary(result))
    _print_elapsed(started)


@app.command()
def tailor(
    job_id: Annotated[int, typer.Argument(help="A shortlisted job.", min=1, max=MAX_ID)],
) -> None:
    """Draft a tailored resume for a shortlisted job. Costs money."""
    from talent_radar.pipeline.drafts import file_slug
    from talent_radar.pipeline.tailor import format_draft, tailor_job
    from talent_radar.pipeline.tracking import TrackingError
    from talent_radar.profile import load_profile
    from talent_radar.render.pdf import render_resume
    from talent_radar.resume import load_base_resume

    started = time.monotonic()
    try:
        settings, bank, base = get_settings(), load_profile(), load_base_resume()
        with session_scope() as session:
            result = tailor_job(
                session,
                settings,
                bank,
                base,
                job_id,
                on_progress=lambda step: typer.echo(f"{step}...", err=True),
            )
    except (ConfigError, TrackingError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    typer.echo(format_draft(result))
    path = settings.output_dir / "drafts" / f"{file_slug(result.job_label)}-draft.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_resume(result.assembled, draft=True).pdf)
    typer.echo(f"Preview: {path}")
    _print_elapsed(started)


@app.command()
def review() -> None:
    """Review drafts waiting for approval."""
    _not_implemented()


@app.command("render-base")
def render_base() -> None:
    """Make a PDF of your base resume and check that it fits one page."""
    from talent_radar.profile import load_profile
    from talent_radar.render.pdf import RenderError, render_resume
    from talent_radar.resume import assemble_resume, build_base_resume, load_base_resume

    settings = get_settings()
    try:
        bank = load_profile()
        rendered = render_resume(assemble_resume(bank, build_base_resume(bank, load_base_resume())))
    except (ConfigError, RenderError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error

    path = settings.output_dir / "base_resume.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(rendered.pdf)
    typer.echo(f"Saved {path}")
    if rendered.fits_one_page:
        inches = rendered.space_left / 72
        typer.echo(f"1 page. Space left: {inches:.1f} in (lines of text: {rendered.lines_left}).")
    else:
        typer.echo(f"Warning: it's {rendered.page_count} pages. Shorten it to fit one.", err=True)


@app.command("mark-applied")
def mark_applied(
    job_id: int = typer.Argument(help="Job number.", min=1, max=MAX_ID),
    channel: str | None = typer.Option(
        None, "--channel", help='How you applied, e.g. "referral". Default: company site.'
    ),
    contact: str | None = typer.Option(None, "--contact", help="Who you're in touch with."),
    note: str | None = typer.Option(None, "--note", help="Anything to remember."),
    applied_on: Annotated[
        datetime | None,
        typer.Option("--date", formats=["%Y-%m-%d"], help="When you applied. Default: today."),
    ] = None,
) -> None:
    """Record that you submitted an application yourself. Nothing is sent."""
    from talent_radar.pipeline.tracking import TrackingError, record_application

    try:
        with session_scope() as session:
            message = record_application(
                session,
                job_id,
                channel=channel,
                contact=contact,
                note=note,
                applied_on=applied_on.date() if applied_on else None,
            )
    except TrackingError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    typer.echo(message)


@app.command()
def web(
    port: int = typer.Option(8765, "--port", min=1024, max=65535, help="Port to listen on."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open it in the browser."),
) -> None:
    """Open the jobs page: shortlist jobs and mark them applied. Only this computer can see it."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from talent_radar.web.server import PortInUse, serve

    try:
        with session_scope() as session:
            session.execute(text("SELECT 1"))
    except OperationalError as error:
        typer.echo("Can't reach the database. Start it with `make db-up`.", err=True)
        raise typer.Exit(code=1) from error
    try:
        serve(port, open_browser=open_browser)
    except PortInUse as error:
        typer.echo(f"Port {port} is already in use. Is the page already open? Or try --port.")
        raise typer.Exit(code=1) from error


@app.command()
def label() -> None:
    """Label jobs apply / maybe / skip for evals."""
    _not_implemented()


@app.command("eval")
def eval_() -> None:
    """Run evaluations."""
    _not_implemented()


@app.command()
def stats() -> None:
    """Show cost, volume and error statistics."""
    _not_implemented()
