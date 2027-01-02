# caido2har

Convert [Caido](https://caido.io/) proxy exports (JSON or CSV, one file or several merged) into a HAR (HTTP Archive 1.2) file.

One small dependency. Point it at a Caido export (base64-encoded raw HTTP
traffic) and it produces a standard HAR that browser DevTools, Burp Suite,
`jq`, and HAR-consuming tooling can read.

## Why

Caido stores captured proxy traffic as base64-encoded HTTP blobs in its JSON and CSV
export formats, but most downstream tooling speaks HAR. `caido2har` bridges the
two offline — no running Caido instance — so an export can be turned into a
portable HAR anywhere Python runs.

## Install

Requires Python 3.11+.

From PyPI (puts a `caido2har` command on your PATH):

```bash
pipx install caido2har   # or: pip install caido2har
```

From a checkout:

```bash
pip install .
```

For development (editable install with test/lint/type tooling):

```bash
pip install -e ".[dev]"   # or: make setup
```

Only runtime dependency is `click`.

## Usage

```bash
caido2har -i export.json -o output.har

# a CSV export works the same way (the format is detected from the content)
caido2har -i export.csv -o output.har

# merge several exports into one HAR: repeat -i, or quote a glob so caido2har expands it
caido2har -i monday.json -i tuesday.csv -o week.har
caido2har -i 'exports/*.json' -o all.har

# pipeline use: read stdin, write the HAR to stdout (summary goes to stderr)
cat export.json | caido2har -i - -o - --compact | jq '.log.entries | length'

# subset: only failed API calls, keeping requests that never got a response
caido2har -i export.json -o api-errors.har --host '*.api.example.com' --status 500 --status 0 --keep-unanswered
```

| Flag | Description |
|------|-------------|
| `-i / --input PATH` | Path to a Caido JSON or CSV export (format detected from the content). Repeatable: several inputs are merged into one HAR in the order given. A quoted glob pattern is expanded to the files it matches, sorted by path. `-` reads stdin (at most once) |
| `-o / --output` | Path to write the HAR file (must differ from every input — by path, symlink, or hardlink); `-` writes to stdout and moves the run summary to stderr |
| `--host GLOB` | Only write entries whose URL host matches the glob (case-insensitive, e.g. `*.example.com`). Repeatable |
| `--status INT` | Only write entries with this response status code. Repeatable |
| `--method METHOD` | Only write entries with this request method (case-insensitive). Repeatable |
| `--keep-unanswered` | Keep requests that have no response, with a status-0 placeholder response, instead of skipping them |
| `--compact` | Write single-line JSON instead of indented output |
| `--max-decoded` | Cap on cumulative decompressed bytes (request and response bodies) for the whole run, in MiB (default 2048). Bodies beyond the cap keep their wire bytes; `0` disables decompression |
| `--strict` | Exit with code 3 if any entries were skipped |
| `--version` | Show the tool version and exit |

Entries with missing or unparseable request/response blobs are skipped with a
warning on stderr; all other entries are written normally. With
`--keep-unanswered`, a request whose response is missing is kept instead
(`response.status` is `0`, `headersSize`/`bodySize` are `-1`) and does not
count as skipped. Repeating one filter flag ORs its values; different filter
flags AND together. Filters apply after parsing, and filtered-out entries are
not "skipped" (they do not trigger `--strict`). Exit codes: `0`
success (including a valid empty export), `1` invalid input, a refused
in-place overwrite, or nothing converted at all (nothing is written in that
case — an existing output file is left untouched), `2` CLI usage error
(click's own convention: bad flags, missing options, out-of-range values),
`3` `--strict` with skipped entries.

### Multiple inputs

- **Order:** entries are written in input order (the order of the `-i` options, with each glob's matches sorted by path), then in-file order. Nothing is sorted by timestamp.
- **Globs:** a `-i` value that names an existing file is always taken literally, even when the name contains `*`, `?`, or `[`. Otherwise a value containing one of those characters is expanded by caido2har (`**` matches recursively; directories and, as in the shell, dot-files are not matched). A pattern that matches no file, a path that does not exist, a directory, and an unreadable file are usage errors (exit `2`), and nothing is converted.
- **Duplicates:** nothing is de-duplicated. The same request exported into two files yields two entries, and a file listed twice (directly or through overlapping patterns) is converted twice, with a warning. `_caido_id` is only unique within one export.
- **Whole-run options:** `--host`/`--status`/`--method`, `--keep-unanswered`, and the `--max-decoded` budget apply to the merged set as a whole (the budget is shared, not per file). `--strict` exits `3` when an entry of any input was skipped. The "nothing converted" exit `1` applies only when no entry of any input converted; a file whose entries all fail does not fail the run while another file contributes entries.
- **Bad files:** an input that cannot be read, is not valid UTF-8, or is not a valid JSON/CSV export aborts the whole run with exit `1` and nothing is written (the message names the file when there are several). Only per-entry problems are soft failures.
- **Warnings:** with several inputs, per-entry warnings name the file, e.g. `Skipping entry 3 of b.json (id=17): ...` (`<stdin>` for `-`), and the summary adds a `Merged N input files` line. With a single input the messages are unchanged.
- **stdin:** `-` may be combined with files and is read at its position in the order, but can be given only once.

## Caido export format

Caido exports a traffic table ("Export all / current rows") either "As JSON" or "As CSV"; both are accepted and carry the same fields ([official format reference](https://docs.caido.io/app/guides/exports_requests)).

### JSON

A JSON array. Each object contains base64-encoded raw HTTP traffic:

```json
[
  {
    "id": 1,
    "host": "www.example.com",
    "method": "GET",
    "path": "/",
    "query": "",
    "port": 443,
    "is_tls": true,
    "raw": "<base64 HTTP request>",
    "source": "intercept",
    "created_at": 1755348935446,
    "response": {
      "id": 1489,
      "status_code": 200,
      "raw": "<base64 HTTP response>",
      "created_at": 1755348935578
    }
  }
]
```

Notes:

- `created_at` is epoch **milliseconds** (converted to HAR's ISO 8601
  `startedDateTime`); epoch seconds/milliseconds serialized as numeric
  strings are coerced through the same path
- The official export has no `response.duration`; `timings.wait` is computed
  from the request/response `created_at` delta. Exports that do carry a
  `duration`/`time`/`time_ms` field use it directly.
- Hand-made files using ISO 8601 `created_at` strings still work (a
  lowercase `z` suffix is normalized to `Z`; date-only and timezone-naive
  strings pass through as-is, being valid ISO 8601)

### CSV

A header row followed by one comma-separated row per request, as shown in the official format reference above (the sample there is vendored as `tests/fixtures/caido_official_export.csv` and converts to the same HAR entries as the JSON sample):

```csv
id,host,method,path,length,port,raw,is_tls,query,file_extension,source,alteration,edited,parent_id,created_at,response_id,response_status_code,response_raw,response_length,response_alteration,response_edited,response_parent_id,response_created_at
1,www.example.com,GET,/,500,443,<base64 HTTP request>,true,,,intercept,none,false,,1755348935446,1489,200,<base64 HTTP response>,1615,none,false,,1755348935578
```

- The columns are the JSON fields flattened: the nested `response` object becomes the `response_*` columns. Each row is rebuilt into the JSON entry shape and goes through the same conversion.
- `raw` and `response_raw` are the same base64 blobs as in JSON, so bodies stay byte-exact. Empty fields are nulls; `id`, `port`, `created_at` and the other numeric columns are read back as numbers and `is_tls`/`edited` as booleans.
- Columns are matched by header name, not position, so the header row is required; only the `raw` column is mandatory. A row whose `response_*` columns are all empty is a request without a response.
- Detection is by content, not file name: input starting with `[` or `{` is JSON; otherwise a first row containing a `raw` column is a CSV header. There is no format flag.
- A row with the wrong number of fields is skipped with a warning like any other bad entry (entry numbers count data rows from 0, blank lines excluded); malformed CSV quoting fails the whole file.

The resulting HAR can be loaded into browser DevTools, processed with `jq`, or
piped into a HAR extractor such as
[`har2disk`](https://github.com/lwierzbicki/har2disk) to mirror responses to
disk.

## Features

- Handles both `\r\n` and `\n` line endings (headers, head/body split, and
  chunked framing)
- Decodes base64-encoded request/response blobs (strict validation — corrupt
  blobs are skipped with a warning, never silently mangled); UTF-8 BOM
  prefixed exports are accepted
- Malformed entry fields never crash a conversion: non-dict `response`
  values are skipped like missing payloads, `created_at` values that are
  not a number, a numeric string, or a valid ISO 8601 string (including
  `NaN`/`Infinity`, bools, and garbage strings) fall back to the epoch
  default, and garbage `duration`/`time`/`time_ms` values fall through to
  the next timing source
- Reconstructs the URL from scheme/TLS, host, and the request-line path (query
  string preserved without duplication); absolute-form request lines
  (`GET http://host/x`) are used as-is, and CONNECT authority-form takes its
  `host:port` from the request line
- `is_tls` string forms (`"false"`, `"0"`, …) coerce like booleans; plain
  `0`/`1` numbers coerce to `false`/`true`; other garbage (`null`,
  containers) defaults to TLS so scheme and port stay consistent
- Normalizes `Host` header ports and IPv6 hosts (no `:8080:8080` or
  unbracketed `::1` in URLs); non-string host metadata falls back to the
  `Host` header instead of being stringified into the URL
- Parses `Cookie:` headers into `request.cookies` and `Set-Cookie:` headers into
  `response.cookies` (`path`/`domain`/`expires`/`httpOnly`/`secure`/`sameSite`);
  `Expires` dates are converted to ISO 8601 as HAR 1.2 requires
- Folds `Set-Cookie` `Max-Age` into the cookie's `expires` (HAR 1.2 has no field for it): `expires` is the response `Date` header plus `Max-Age` seconds, and `Max-Age` wins over `Expires` when both are present (RFC 6265 section 5.3). Without a parseable `Date` header the anchor is the response's `created_at` from the export, then the request's `created_at`. A zero or negative `Max-Age` (already expired) yields the anchor time itself; a value reaching past year 9999 is clamped to `9999-12-31T23:59:59.000Z`
- Header bytes are never replaced with `U+FFFD`: header lines and reason
  phrases that are not valid UTF-8 are decoded as Latin-1 (one code point per
  byte, so the original bytes are recoverable), and non-UTF-8 bytes in the
  request target are percent-encoded in `request.url`
- Each entry carries `_caido_id` (and `_caido_source` when present) so it can
  be traced back to its Caido row — custom `_`-prefixed fields are permitted
  by HAR 1.2
- Joins obs-fold header continuation lines (RFC 7230 §3.2.4)
- Populates `postData.mimeType` and `response.content.mimeType` from
  `Content-Type` (params like `;charset=` stripped)
- `bodySize` is computed from raw byte length, not character count (correct for
  multi-byte UTF-8 and binary bodies)
- Populates `timings.wait` and `entry.time` from `response.duration` when
  present, else from the request/response `created_at` delta (epoch ms) in
  official exports
- Binary response bodies that fail UTF-8 decoding are emitted base64-encoded
  with `content.encoding: "base64"` (per HAR 1.2) so bytes survive round-trips
- Binary **request** bodies that fail UTF-8 decoding are likewise emitted
  base64-encoded with `postData.encoding: "base64"` so bytes survive
  round-trips. HAR 1.2 defines no `encoding` field for `postData`, so this
  mirrors the response convention as a documented extension (readers that
  ignore unknown fields see base64 text; byte-aware readers can decode it)
- Chunked bodies (`Transfer-Encoding: chunked`) are de-chunked when the
  framing validates (CRLF or LF terminators)
- Decompresses `gzip`/`x-gzip`/`deflate` bodies — responses **and**
  requests — after de-chunking (`content.size` becomes the decompressed
  length and `content.compression` the bytes saved; `bodySize`/`postData`
  stay the wire size); compressed streams that end early or carry
  trailing garbage, or bytes under an unsupported coding (`br`, `zstd`)
  or that fail to decode, are kept untouched
- Decompression is capped at 1 GiB per body and 2048 MiB (configurable via
  `--max-decoded`) of cumulative decoded output per run (zip-bomb guards) —
  decodes beyond either cap keep the wire bytes untouched instead of
  exhausting memory; `content.compression` is only reported when positive
- Populates `postData.params` for `application/x-www-form-urlencoded`
  request bodies (blank values kept) — from unencoded, `identity`, or
  successfully decompressed bodies; bodies under an unsupported or failed
  `Content-Encoding` yield no params, since wire bytes are not form data
- Computes `headersSize` (request and response) from the raw message bytes
- Populates `response.redirectURL` from `Location` headers
- Unwraps wrapped input roots (`{"data": {"requests": {"nodes": [...]}}}`);
  invalid or non-array input fails with a clear message
- Reads Caido CSV exports as well as JSON (detected from the content), including `raw` fields larger than the `csv` module's default 128 KiB field limit
- Merges several inputs (repeated `-i`, quoted globs, JSON and CSV mixed) into one HAR in a documented order, without de-duplication
- Refuses to write over any input export — by path, symlink, or hardlink —
  and writes the output atomically (temp file + rename), so a crash cannot
  leave a partial HAR behind
- A run that converts nothing writes no output at all and exits `1`, so a
  failed conversion can never clobber the previous HAR or look like
  success in a pipeline

## Requirements

Python 3.11+

- `click>=8.1`

## Development

Source lives under `src/caido2har/` — `core.py` (pure conversion logic) and
`cli.py` (the `click` entry point). Common tasks run through the `Makefile`:

```bash
make setup      # venv + editable install with dev extras
make lint       # ruff check
make typecheck  # mypy --strict
make test       # pytest with coverage
make build      # sdist + wheel
```

## Tests

```bash
make test       # or: pytest
```

## Known Limitations

- Each export is loaded into memory whole (one input at a time) and so is the resulting HAR — not suited to very large exports
- The CSV layout is taken from the sample in Caido's documentation, which has no field that needs quoting and no request without a response. Quoted fields are read per RFC 4180 and an unanswered request is assumed to have empty `response_*` columns; neither has been checked against a CSV exported from a running Caido instance
- Merged entries are never de-duplicated or re-sorted by time, and the HAR does not record which input file an entry came from
- A glob pattern given to `-i` is not tilde-expanded (`'~/exports/*.json'` does not match; leave the `~/` part unquoted)
- A `Set-Cookie` `Expires` date that does not parse is omitted from the cookie (the raw value is still present in `response.headers`)
- `Set-Cookie` `Max-Age` is mapped only when there is a time to anchor it to: with no parseable `Date` header and no usable `created_at` on the response or request, it is left unmapped and any `Expires` attribute is used instead (the conversion time is never used). A `Max-Age` that is not an integer (optional `-`, then digits) is ignored the same way. When the anchor is the request's `created_at`, `expires` is early by the response latency; sub-second precision of a `created_at` anchor is dropped
- A header line that is not valid UTF-8 is decoded as Latin-1 as a whole, so
  a consumer cannot tell the two decodings apart from the HAR alone
- `postData.encoding: "base64"` on binary request bodies is a non-standard
  extension (HAR 1.2 has no such field). Readers that ignore unknown fields
  will treat the base64 text as the literal body; byte-aware readers can
  decode it
- Date-only and timezone-naive ISO `created_at` strings pass through
  verbatim (valid ISO 8601, but not full UTC datetimes)
- De-chunking and content decoding are gated on the `Transfer-Encoding` /
  `Content-Encoding` headers plus strict validation of the actual bytes;
  behavior against live chunked or compressed exports should be verified
  against a running Caido instance

## Philosophy

caido2har is an opinionated, open-source (not open-contribution) project, so external pull requests and suggested code patches or implementations are not needed or accepted (pull requests are restricted to the maintainer). What genuinely helps is opening an [Issue](https://github.com/lwierzbicki/caido2har/issues) with clear bug reports and reproduction steps, test cases, real-world diagnostics (including `caido2har --version`, the Caido version, and a redacted export that reproduces the problem), or feature and design directions. Security problems go through [SECURITY.md](SECURITY.md) instead.

## Acknowledgments

- The [HAR 1.2 specification](http://www.softwareishard.com/blog/har-12-spec/)
  by Jan Odvárko — the output format this tool targets.
- [Caido](https://caido.io/) — the source of the JSON and CSV export formats that
  `caido2har` reads.

## License

[MIT](LICENSE) © 2026 Lukasz Wierzbicki