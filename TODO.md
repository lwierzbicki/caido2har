# TODO — caido2har

## Missing Features

- **stdin/stdout support:** `-i -` reads from stdin and `-o -` writes to stdout
  for pipeline use.

- **Filter options:** add `--host GLOB`, `--status INT`, `--method METHOD` to
  subset entries before writing.

- **Multiple input files:** accept glob or multiple `-i` args and merge into a
  single HAR.

- **`--version` flag:** expose the tool version via `click.version_option`;
  keep the version in one place (`__version__`).

- **Pretty/compact output:** `--compact` flag to skip `indent=2` for smaller
  files.

## Packaging

- **`pyproject.toml`:** add `[project]` metadata and a `[project.scripts]` entry
  point so the tool is installable via `pip install -e .`.

## Code quality

- **Extract `mimeType` helper:** `_get_mime_type` is already shared; the TODO
  here is to also share the `Content-Type` param-stripping logic rather than
  relying on `split(";")` in one place.

- **Typed return signatures:** add return type hints to `parse_raw_request` and
  `parse_raw_response` (plain `dict[str, ...]`).