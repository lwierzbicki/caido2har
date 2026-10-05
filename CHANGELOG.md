# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
