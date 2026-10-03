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

- **Typed return signatures:** add return type hints to `parse_raw_request` and
  `parse_raw_response` (plain `dict[str, ...]`).

## Post-audit notes (2026-10-03)

All 2026-10-03 audit findings were fixed in `caido2har.py` 0.4 (absolute-form /
authority-form request lines, Host-header port normalization, IPv6 bracketing,
base64-encoded binary response bodies with `content.encoding`, strict base64
validation, wrapped-root unwrapping + clean errors, blank query params, obs-fold
joining, `redirectURL` from `Location`, first-boundary-wins head/body split,
`--strict` exit code, de-chunking). Two items remain open:

- **Verify de-chunking against live Caido:** confirm whether Caido stores
  chunked responses as wire-format framing or already-decoded in `raw`.
  Current code only de-chunks when the `Transfer-Encoding: chunked` header is
  present AND the body carries strictly valid chunked framing, so both storage
  shapes are handled conservatively — but a live export would settle it.

- **Binary request bodies:** HAR 1.2 defines no `encoding` field for
  `postData`, so binary request bodies still use replacement characters.
  If fidelity matters for your pipeline, consider emitting a sidecar or
  extending HAR beyond spec.