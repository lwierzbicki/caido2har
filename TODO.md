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
  body carries strictly valid chunked framing, and only decompresses when
  the `Content-Encoding` bytes actually decode — so both storage shapes are
  handled conservatively — but a live export would settle it. While at it,
  verify how HTTP/2 conversations are serialized into `raw`.

- **Binary request bodies:** HAR 1.2 defines no `encoding` field for
  `postData`, so binary request bodies still use replacement characters.
  If fidelity matters for your pipeline, consider emitting a sidecar or
  extending HAR beyond spec.

## Post-audit notes (2026-10-04, third audit)

Fixed in 0.7 — four data-quality bugs, one resource guard, two
failure-mode/UX gaps (all verified by execution before fixing):

- **Garbage string `created_at` passed through verbatim** into the required
  `startedDateTime` field ("yesterday", "0", …). Strings now pass through
  only when they parse as ISO 8601 (probed with a `Z` → `+00:00` rewrite for
  Python <3.11); everything else — garbage strings, bools (an `int`
  subclass), non-scalars — falls back to the epoch default, matching the
  original docstring's claim.
- **CONNECT port discarded:** the authority-form request line carries the
  tunnel target `host:port`, but only the host was used and the entry's
  port metadata substituted. `_split_authority()` now returns the port too
  and the request line wins when it has one (bracketed IPv6 handled).
  Residual: the CONNECT URL *scheme* still derives from `is_tls`, which for
  a cleartext client→proxy hop yields `http://` even when the tunnel target
  is TLS — needs the live-Caido verification above to settle what `is_tls`
  means for CONNECT rows.
- **Negative `content.compression`** for incompressible payloads (a 2-byte
  body gzip'd to 22 wire bytes reported `compression: -20`).
  `content.size` is now always the decoded length; `compression` is only
  emitted when positive.
- **`is_tls` truthiness:** string forms like `"false"` were truthy →
  `https://`. They now coerce like booleans (`"false"`/`"0"`/`"no"`/`"off"`
  → plain HTTP).
- **Per-body-only bomb guard:** the 1 GiB cap protected against a single
  bomb but N entries × cap accumulated in memory (verified: 40 × 100 MiB
  bombs in a ~13 MiB export peaked at 4.13 GiB RSS). A cumulative
  `_DecodeBudget` now caps total decoded output per run (default 2048 MiB,
  `--max-decoded` flag, `0` disables decompression); over-budget bodies
  keep their wire bytes and a warning names the count. The same export now
  peaks at ~2.2 GiB with 20/40 bodies left as wire bytes.
- **In-place overwrite:** `-i file -o file` silently replaced the source
  export with the HAR. Same-path (after symlink resolution) is now refused
  with a clean error and the source is left intact.
- **Silent total failure:** a run that converted zero entries (all
  skipped) exited 0, which pipelines read as success. It now exits 1 with
  an explicit message; `--strict` keeps its documented exit-2 contract, and
  a valid empty export (`[]`) still exits 0.