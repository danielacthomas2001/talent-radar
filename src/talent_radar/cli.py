"""The `talent-radar` command line."""

import typer

from talent_radar.logging import configure_logging

app = typer.Typer(
    help="Talent Radar: collect, score and draft job applications. Nothing is ever sent for you.",
    no_args_is_help=True,
)


@app.callback()
def main(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show debug logs."),
) -> None:
    configure_logging(verbose=verbose)


def _not_implemented() -> None:
    typer.echo("not implemented")


@app.command()
def ingest() -> None:
    """Fetch new postings from the company watchlist."""
    _not_implemented()


@app.command()
def score() -> None:
    """Filter new jobs and score them against the experience bank."""
    _not_implemented()


@app.command()
def digest() -> None:
    """Build and send the daily digest."""
    _not_implemented()


@app.command()
def run() -> None:
    """Run ingest, score and digest in order."""
    _not_implemented()


@app.command()
def shortlist() -> None:
    """Mark a job as one you want to apply to."""
    _not_implemented()


@app.command()
def tailor() -> None:
    """Draft a tailored resume for a shortlisted job."""
    _not_implemented()


@app.command()
def review() -> None:
    """Review drafts waiting for approval."""
    _not_implemented()


@app.command("mark-applied")
def mark_applied() -> None:
    """Record that you submitted an application yourself."""
    _not_implemented()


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
