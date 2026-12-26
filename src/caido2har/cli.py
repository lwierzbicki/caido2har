"""click entry point for caido2har. Argument parsing only — logic is in core."""

from __future__ import annotations

import sys
from pathlib import Path

import click

from .core import _DEFAULT_MAX_DECODED_MB, __version__, caido_to_har


@click.command()
@click.version_option(version=__version__)
@click.option(
    "-i",
    "--input",
    "input_path",
    type=click.Path(exists=True, dir_okay=False, readable=True, allow_dash=True, path_type=Path),
    required=True,
    help="Path to Caido JSON export (input). Use - for stdin.",
)
@click.option(
    "-o",
    "--output",
    "output_path",
    type=click.Path(dir_okay=False, allow_dash=True, path_type=Path),
    required=True,
    help="Path to HAR file to write (output). Use - for stdout (the run "
    "summary then goes to stderr).",
)
@click.option(
    "--strict",
    "strict",
    is_flag=True,
    help="Exit with code 3 if any entries were skipped.",
)
@click.option(
    "--max-decoded",
    "max_decoded_mb",
    type=click.IntRange(min=0),
    default=_DEFAULT_MAX_DECODED_MB,
    help="Cap on cumulative decompressed bytes for the whole run (request "
    "and response bodies), in MiB. Bodies beyond the cap keep their wire "
    "bytes. 0 disables decompression entirely (bodies are never inflated).",
)
@click.option(
    "--host",
    "hosts",
    multiple=True,
    metavar="GLOB",
    help="Only write entries whose URL host matches this glob "
    "(case-insensitive, e.g. '*.example.com'). Repeatable.",
)
@click.option(
    "--status",
    "statuses",
    multiple=True,
    type=click.IntRange(min=0, max=999),
    help="Only write entries with this response status code. Repeatable.",
)
@click.option(
    "--method",
    "methods",
    multiple=True,
    metavar="METHOD",
    help="Only write entries with this request method (case-insensitive). Repeatable.",
)
@click.option(
    "--keep-unanswered",
    "keep_unanswered",
    is_flag=True,
    help="Keep requests that have no response, with a status-0 placeholder "
    "response, instead of skipping them.",
)
@click.option(
    "--compact",
    "compact",
    is_flag=True,
    help="Write single-line JSON instead of indented output (smaller files).",
)
def cli(
    input_path: Path,
    output_path: Path,
    strict: bool,
    max_decoded_mb: int,
    hosts: tuple[str, ...],
    statuses: tuple[int, ...],
    methods: tuple[str, ...],
    keep_unanswered: bool,
    compact: bool,
) -> None:
    """Convert Caido JSON export to HAR file."""
    try:
        summary = caido_to_har(
            input_path,
            output_path,
            max_decoded_mb,
            keep_unanswered=keep_unanswered,
            hosts=hosts,
            statuses=statuses,
            methods=methods,
            compact=compact,
        )
    except ValueError as e:
        # input-validation failures surface as clean CLI errors (exit 1)
        raise click.ClickException(str(e)) from e
    except OSError as e:
        # filesystem failures (unwritable output dir, full disk, bad path)
        # surface as a clean, actionable CLI error rather than a traceback
        raise click.ClickException(f"Failed to write output HAR: {e}") from e
    total_skipped = summary["skipped_missing"] + summary["skipped_error"]
    if strict and total_skipped > 0:
        # exit 3, distinct from click's own usage-error exit 2
        sys.exit(3)
    if summary["written"] == 0 and total_skipped > 0:
        # a total conversion failure must not look like success in pipelines
        click.echo(
            "[ERROR] No entries could be converted; no HAR written (see warnings above)",
            err=True,
        )
        sys.exit(1)


if __name__ == "__main__":
    cli()
