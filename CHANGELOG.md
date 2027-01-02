# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `-i` is repeatable and several inputs are merged into one HAR: entries are written in input order, then in-file order, and nothing is de-duplicated (a file listed twice is converted twice, with a warning). Filters, `--keep-unanswered`, and the `--max-decoded` budget apply to the merged set, and `--strict` covers every input. A file that cannot be read or parsed aborts the run with exit `1` and the message names it; per-entry warnings name the input file when there are several. `-` (stdin) may be combined with files but given only once (#4).
- A `-i` value that does not name an existing file but contains `*`, `?`, or `[` is expanded as a glob pattern (`**` recursive), its matches sorted by path; a pattern matching no file is a usage error (exit `2`). An existing path is always taken literally (#4).
- Caido CSV exports ("As CSV") are accepted as input, detected from the content, alongside JSON; both can be mixed in one run. Rows are matched by header name and rebuilt into the JSON entry shape, so the official CSV sample converts to the same HAR entries as the official JSON sample. A row with the wrong number of fields is skipped with a warning; malformed CSV fails the file (#4).
- `expand_inputs()` in the Python API resolves `-i` values (paths, globs, `-`) into the ordered input list, and `caido_to_har()` accepts a sequence of input paths as well as a single path.
- Response cookie `Max-Age` is folded into `expires` (HAR 1.2 has no field for it): the response `Date` header plus `Max-Age` seconds, in the same ISO 8601 form as converted `Expires` dates. Without a parseable `Date` header the anchor is the response's `created_at`, then the request's; with none of these `Max-Age` stays unmapped, and the conversion time is never used. Zero or negative values yield the anchor time itself, values reaching past year 9999 are clamped to `9999-12-31T23:59:59.000Z`, and a non-integer `Max-Age` is ignored (#5).
- `parse_raw_response()` takes an optional `reference_time` (a `datetime`; naive values are taken as UTC), the `Max-Age` anchor for a response without a parseable `Date` header.

### Fixed
- CONNECT entries now derive their URL scheme from the tunnel target rather
  than the client->proxy hop's `is_tls` flag: a CONNECT to port 443 over a
  cleartext hop correctly yields `https://` instead of `http://` (#2).

### Changed
- Repeating `-i` now merges the inputs; previously the last `-i` silently replaced the earlier ones.
- Input-path problems keep exit `2`, but the messages for a missing, unreadable, or directory input are now produced by caido2har (`File '...' does not exist.` is unchanged; a path with glob characters that matches nothing reports the pattern instead).
- An input file that cannot be read after the path check now reports `Failed to read input ...` instead of `Failed to write output HAR: ...`.
- A response cookie carrying both `Max-Age` and `Expires` now reports the `Max-Age`-derived `expires`, as RFC 6265 section 5.3 gives `Max-Age` precedence; previously the `Expires` date was reported.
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
