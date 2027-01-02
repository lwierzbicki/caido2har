# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- CONNECT entries now derive their URL scheme from the tunnel target rather
  than the client->proxy hop's `is_tls` flag: a CONNECT to port 443 over a
  cleartext hop correctly yields `https://` instead of `http://` (#2).

### Changed
- Contributions are issues-only: `CONTRIBUTING.md` and the README Philosophy
  section replace the pull-request guide. The README documents installing from
  PyPI.

## [0.11] - 2026-12-26

Robustness fixes plus pipeline and filtering options. Output changes for
existing users are listed under *Changed*.

### Added
- `-i -` reads the export from stdin and `-o -` writes the HAR to stdout; with
  the HAR on stdout the run summary moves to stderr.
- `--host GLOB`, `--status INT`, and `--method METHOD` filters (repeatable) to
  subset the written entries. Filtered-out entries are not counted as skipped.
- `--keep-unanswered` keeps requests that have no response, with a status-0
  placeholder response, instead of skipping them.
- `--compact` writes single-line JSON.
- Each entry carries `_caido_id` and, when present, `_caido_source`.
- `sameSite` on response cookies.
- Python 3.14 in the CI matrix and classifiers.

### Changed
- Response cookie `expires` is now ISO 8601 (`2015-10-21T07:28:00.000Z`) as
  HAR 1.2 requires, instead of the raw `Set-Cookie` date; unparseable dates
  are omitted.
- Header lines and reason phrases that are not valid UTF-8 are decoded as
  Latin-1 instead of being replaced with `U+FFFD`; non-UTF-8 bytes in the
  request target are percent-encoded in `request.url`.
- The "No entries could be converted" error is written to stderr, not stdout.
- `caido_to_har()` returns two more summary keys, `unanswered` and `filtered`.
- `core.py` no longer imports `click` (stdlib-only conversion core).

### Fixed
- `-i x.har.tmp -o x.har` destroyed the input export: the atomic-write temp
  file used the fixed name `<output>.tmp`. It now gets a unique name, so it
  can no longer collide with the input or an unrelated sibling file.
- `"port": Infinity` aborted the whole run with a traceback.
- A `created_at` digit string longer than 4300 digits aborted the whole run.
- A non-finite `response.created_at` wrote `"time": Infinity`, which is not
  valid JSON; an oversized integer `duration` raised `OverflowError`. The
  writer now refuses to emit `NaN`/`Infinity` at all.
- De-chunking was quadratic in the number of chunks (32 MiB in 4 KiB chunks
  took about 10 s; now linear).
- A non-numeric status code was echoed in the skip warning.

## [0.10] - 2026-10-05

Security and robustness fixes found in a post-migration audit. Conversion
output for well-formed entries is unchanged.

### Security
- The per-entry skip warning no longer echoes the raw request/response line to
  stderr. That line routinely carries secrets in the query string (tokens,
  session ids); only the entry index and id are logged now. The request- and
  status-line parse errors were likewise stripped of the raw line.

### Fixed
- `--max-decoded 0` now truly disables decompression: bodies are never
  inflated. Previously the body was fully decompressed (up to the 1 GiB
  per-body cap) and only then discarded, so `0` did not avoid the work. The
  same short-circuit skips inflation once the cumulative run budget is spent.
- Filesystem write failures (unwritable output directory, full disk, a path
  whose parent is not a directory) now surface as a clean `Error:` message and
  exit 1, instead of a raw Python traceback.

### Changed
- Binary request bodies that are not valid UTF-8 are now emitted base64-encoded
  with `postData.encoding: "base64"` (mirroring the response side) so the bytes
  survive a round-trip, instead of being written to `postData.text` with lossy
  U+FFFD replacement characters. HAR 1.2 defines no `postData.encoding` field,
  so this is a documented non-standard extension; text and form-urlencoded
  bodies are unaffected.

## [0.9] - 2026-10-05

Project structure migrated onto the shared pentest-tools baseline. No change to
conversion output — HAR bytes, warnings, and exit codes are identical to 0.8
for the same input.

### Changed
- **Breaking:** minimum Python raised to 3.11 (was 3.8). Dropped 3.8–3.10.
- Moved the single-file script to a `src/caido2har/` package: `core.py` (pure
  conversion logic) and `cli.py` (the `click` entry point). Public API and the
  `caido2har` console command are unchanged.
- Tests split into `tests/unit/` and `tests/integration/`.

### Added
- `ruff` (lint/format) and `mypy --strict` configuration; `core.py` is now fully
  type-annotated.
- `Makefile` (`setup`/`lint`/`typecheck`/`test`/`build`), release workflow
  (PyPI Trusted Publishing), `CONTRIBUTING.md`, `SECURITY.md`, and this changelog.

### Removed
- `requirements.txt` — dependencies now live in `pyproject.toml`
  (`[project.optional-dependencies] dev`).

## [0.8] and earlier

Pre-dates this changelog. Single-file `caido2har.py`; see the git history for
0.5–0.8 (audit fixes, decompression-bomb guards, request-body decompression).
