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

```bash
pip install -r requirements.txt
```

Only dependency is `click`.

## Usage

```bash
python caido2har.py -i export.json -o output.har
```

| Flag | Description |
|------|-------------|
| `-i / --input` | Path to Caido JSON export |
| `-o / --output` | Path to write the HAR file |

Entries with missing or unparseable request/response blobs are skipped with a
warning on stderr; all other entries are written normally.

## Caido export format

Caido exports a JSON array. Each object contains base64-encoded raw HTTP traffic:

```json
[
  {
    "id": "abc123",
    "host": "example.com",
    "port": 443,
    "is_tls": true,
    "path": "/api/users",
    "created_at": "2024-06-01T12:00:00Z",
    "raw": "<base64 HTTP request>",
    "response": {
      "raw": "<base64 HTTP response>",
      "duration": 42
    }
  }
]
```

The resulting HAR can be loaded into browser DevTools, processed with `jq`, or
piped into a HAR extractor such as
[`har2disk`](https://github.com/lwierzbicki/har2disk) to mirror responses to
disk.

## Features

- Handles both `\r\n` and `\n` line endings
- Decodes base64-encoded request/response blobs
- Reconstructs the URL from scheme/TLS, host, and the request-line path (query
  string preserved without duplication)
- Parses `Cookie:` headers into `request.cookies` and `Set-Cookie:` headers into
  `response.cookies` (`path`/`domain`/`expires`/`httpOnly`/`secure`)
- Populates `postData.mimeType` and `response.content.mimeType` from
  `Content-Type` (params like `;charset=` stripped)
- `bodySize` is computed from raw byte length, not character count (correct for
  multi-byte UTF-8 and binary bodies)
- Populates `timings.wait` and `entry.time` from Caido's response duration when
  present
- Binary bodies that fail UTF-8 decoding fall back to replacement characters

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
- Non-standard Caido field shapes (alternate timing/response key names) are
  handled on a best-effort basis

## Acknowledgments

- The [HAR 1.2 specification](http://www.softwareishard.com/blog/har-12-spec/)
  by Jan Odvárko — the output format this tool targets.
- [Caido](https://caido.io/) — the source of the JSON export format that
  `caido2har` reads.

## License

[MIT](LICENSE) © 2026 Lukasz Wierzbicki