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
    type=click.Path(exists=True, dir_okay=False, readable=True, path_type=Path),
    required=True,
    help="Path to Caido JSON export (input).",
)
@click.option(
    "-o",
    "--output",
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    required=True,
    help="Path to HAR file to write (output).",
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
def cli(input_path: Path, output_path: Path, strict: bool, max_decoded_mb: int) -> None:
    """Convert Caido JSON export to HAR file."""
    try:
        summary = caido_to_har(input_path, output_path, max_decoded_mb)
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
        click.echo("[ERROR] No entries could be converted; no HAR written (see warnings above)")
        sys.exit(1)


if __name__ == "__main__":
    cli()
