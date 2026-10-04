# caido2har

Convert a [Caido](https://caido.io/) proxy JSON export into a HAR (HTTP Archive
1.2) file.

Single file, one small dependency. Point it at a Caido export (base64-encoded
raw HTTP traffic) and it produces a standard HAR that browser DevTools, Burp
Suite, `jq`, and HAR-consuming tooling can read.

## Why

Caido stores captured proxy traffic as base64-encoded HTTP blobs in its JSON
export format, but most downstream tooling speaks HAR. `caido2har` bridges the
two offline — no running Caido instance — so an export can be turned into a
portable HAR anywhere Python runs.

## Install

Requires Python 3.8+.

From a clone (no install):

```bash
pip install -r requirements.txt
```

Or as a package (puts a `caido2har` command on your PATH):

```bash
pip install .
```

Only dependency is `click`.

## Usage

```bash
python caido2har.py -i export.json -o output.har
# or, when installed:
caido2har -i export.json -o output.har
```

| Flag | Description |
|------|-------------|
| `-i / --input` | Path to Caido JSON export |
| `-o / --output` | Path to write the HAR file (must differ from the input) |
| `--max-decoded` | Cap on cumulative decompressed response bytes for the whole run, in MiB (default 2048). Bodies beyond the cap keep their wire bytes |
| `--strict` | Exit with code 2 if any entries were skipped |
| `--version` | Show the tool version and exit |

Entries with missing or unparseable request/response blobs are skipped with a
warning on stderr; all other entries are written normally. Exit codes: `0`
success (including a valid empty export), `1` usage error, invalid input, a
refused in-place overwrite, or nothing converted at all, `2` `--strict` with
skipped entries.

## Caido export format

Caido exports a JSON array ("Export all / current rows" → "As JSON" from a
traffic table). Each object contains base64-encoded raw HTTP traffic
([official format reference](https://docs.caido.io/guides/exports_requests)):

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
  `startedDateTime`)
- The official export has no `response.duration`; `timings.wait` is computed
  from the request/response `created_at` delta. Exports that do carry a
  `duration`/`time`/`time_ms` field use it directly.
- Hand-made files using ISO 8601 `created_at` strings still work

The resulting HAR can be loaded into browser DevTools, processed with `jq`, or
piped into a HAR extractor such as
[`har2disk`](https://github.com/lwierzbicki/har2disk) to mirror responses to
disk.

## Features

- Handles both `\r\n` and `\n` line endings
- Decodes base64-encoded request/response blobs (strict validation — corrupt
  blobs are skipped with a warning, never silently mangled)
- Malformed entry fields never crash a conversion: non-dict `response`
  values are skipped like missing payloads, `created_at` values that are
  not a number or a valid ISO 8601 string (including `NaN`/`Infinity`,
  bools, and garbage strings) fall back to the epoch default, and garbage
  `duration`/`time`/`time_ms` values fall through to the next timing source
- Reconstructs the URL from scheme/TLS, host, and the request-line path (query
  string preserved without duplication); absolute-form request lines
  (`GET http://host/x`) are used as-is, and CONNECT authority-form takes its
  `host:port` from the request line
- `is_tls` string forms (`"false"`, `"0"`, …) coerce like booleans, not like
  bare truthiness
- Normalizes `Host` header ports and IPv6 hosts (no `:8080:8080` or
  unbracketed `::1` in URLs)
- Parses `Cookie:` headers into `request.cookies` and `Set-Cookie:` headers into
  `response.cookies` (`path`/`domain`/`expires`/`httpOnly`/`secure`)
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
- Chunked bodies (`Transfer-Encoding: chunked`) are de-chunked when the
  framing validates
- Decompresses `gzip`/`x-gzip`/`deflate` response bodies after de-chunking
  (`content.size` becomes the decompressed length and `content.compression`
  the bytes saved); unsupported codings (`br`, `zstd`) or bytes that fail to
  decode are kept untouched
- Decompression is capped at 1 GiB per body and 2048 MiB (configurable via
  `--max-decoded`) of cumulative decoded output per run (zip-bomb guards) —
  decodes beyond either cap keep the wire bytes untouched instead of
  exhausting memory; `content.compression` is only reported when positive
- Populates `postData.params` for `application/x-www-form-urlencoded`
  request bodies (blank values kept); bodies carrying a `Content-Encoding`
  yield no params, since compressed wire bytes are not form data
- Computes `headersSize` (request and response) from the raw message bytes
- Populates `response.redirectURL` from `Location` headers
- Unwraps wrapped input roots (`{"data": {"requests": {"nodes": [...]}}}`);
  invalid or non-array input fails with a clear message

## Requirements

Python 3.8+

- `click>=8.0`

## Tests

```bash
python -m pytest tests/
```

## Known Limitations

- The entire JSON export is loaded into memory — not suited to very large exports
- No stdin/stdout support, filtering, or multi-file merge yet (see `TODO.md`)
- Binary **request** bodies fall back to replacement characters — HAR 1.2
  defines no `encoding` field for `postData` (responses are handled via base64)
- `br`/`zstd` response codings are not decompressed (bodies are kept as
  received, base64 in `content.text` when binary)
- De-chunking and content decoding are gated on the `Transfer-Encoding` /
  `Content-Encoding` headers plus strict validation of the actual bytes;
  behavior against live chunked or compressed exports should be verified
  against a running Caido instance

## Acknowledgments

- The [HAR 1.2 specification](http://www.softwareishard.com/blog/har-12-spec/)
  by Jan Odvárko — the output format this tool targets.
- [Caido](https://caido.io/) — the source of the JSON export format that
  `caido2har` reads.

## License

[MIT](LICENSE) © 2026 Lukasz Wierzbicki