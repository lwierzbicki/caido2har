# TODO — caido2har

## Missing Features

- **stdin/stdout support:** `-i -` reads from stdin and `-o -` writes to stdout
  for pipeline use.

- **Filter options:** add `--host GLOB`, `--status INT`, `--method METHOD` to
  subset entries before writing.

- **Multiple input files:** accept glob or multiple `-i` args and merge into a
  single HAR.

- **Pretty/compact output:** `--compact` flag to skip `indent=2` for smaller
  files.

- **CSV export input:** Caido can also export traffic as CSV; accept it in
  addition to JSON.

## Code quality

- **Typed return signatures:** add return type hints to `parse_raw_request` and
  `parse_raw_response` (plain `dict[str, ...]`).

## Post-audit notes (2026-10-03, first audit)

All first-pass audit findings were fixed in `caido2har.py` 0.4 (absolute-form /
authority-form request lines, Host-header port normalization, IPv6 bracketing,
base64-encoded binary response bodies with `content.encoding`, strict base64
validation, wrapped-root unwrapping + clean errors, blank query params, obs-fold
joining, `redirectURL` from `Location`, first-boundary-wins head/body split,
`--strict` exit code, de-chunking).

## Post-audit notes (2026-10-03, pre-open-source audit)

Fixed in 0.5: gzip/`x-gzip`/`deflate` response decompression (`content.size` =
decoded length, `content.compression` = bytes saved, `bodySize` unchanged as
the wire size; conservative fallback keeps undecodable bytes untouched),
`postData.params` for urlencoded request bodies, `headersSize` computed from
raw bytes, `--version` flag, `pyproject.toml` with a `caido2har` console
script, and the dead Caido docs link (docs moved to `docs.caido.io`).

## Post-audit notes (2026-10-03, second pre-open-source audit)

Fixed in 0.6 — three whole-run crashes on malformed entry fields, one
resource-exhaustion guard, one data-quality bug:

- **Non-dict `response` values** (strings, lists, numbers) used to raise
  `AttributeError` mid-run; they now skip like missing payloads.
- **Out-of-range `created_at`** (microsecond timestamps, year > 9999,
  huge ints, `NaN`, `Infinity`) used to raise `ValueError`/`OSError`;
  it now falls back to the epoch default and the entry still converts.
- **Non-numeric `duration`/`time`/`time_ms`** used to raise `TypeError`
  in `sum(timings.values())`; garbage values are now ignored, numeric
  strings are coerced, and negatives fall through to the `created_at`
  delta.
- **Decompression bomb guard:** gzip/deflate decoding is capped at 1 GiB
  of output; oversized decodes keep the wire bytes untouched (verified:
  a 7 MiB export expanding to 6 GiB peaks at ~1.2 GiB RSS).
- **`postData.params` no longer parsed from compressed request bodies**
  (`Content-Encoding` present → params stay `[]`); `identity` still
  parses.

Remaining open items (unchanged):

- **Verify transfer/content decoding against live Caido:** confirm whether
  Caido stores chunked responses as wire-format framing and compressed bodies
  as compressed bytes, or already decoded in `raw`. Current code only
  de-chunks when the `Transfer-Encoding: chunked` header is present AND the
  body carries strictly valid chunked framing, and only decompresses when the
  `Content-Encoding` bytes actually decode — so both storage shapes are
  handled conservatively — but a live export would settle it. While at it,
  verify how HTTP/2 conversations are serialized into `raw`.

- **Binary request bodies:** HAR 1.2 defines no `encoding` field for
  `postData`, so binary request bodies still use replacement characters.
  If fidelity matters for your pipeline, consider emitting a sidecar or
  extending HAR beyond spec.