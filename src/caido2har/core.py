"""Core logic for caido2har: parse Caido raw HTTP exports into HAR 1.2.

No CLI argument parsing lives here — see cli.py. Diagnostic warnings are
written to stderr via click.echo so the CLI (and its test runner) capture them.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import click

__version__ = "0.10"

# A parsed header or cookie is a small name/value mapping (cookies also carry
# bool/str attributes); HAR request/response/entry structures are nested JSON.
Header = dict[str, Any]


def _to_iso_datetime(value: Any) -> str:
    """Coerce Caido's created_at into an ISO 8601 string for HAR.

    Caido exports timestamps as epoch milliseconds (int); numeric
    strings (10+ digits: epoch seconds or milliseconds) are coerced
    through the same path. ISO 8601 strings pass through verbatim
    (a lowercase "z" suffix is normalized to "Z"; everything else —
    date-only and timezone-naive strings included — is valid ISO 8601
    as-is). Missing values, garbage strings, bools, non-scalars,
    out-of-range or non-finite numbers fall back to the epoch
    default: startedDateTime is a required HAR field and must always
    carry a valid date.
    """
    if value is None:
        return "1970-01-01T00:00:00Z"
    if isinstance(value, bool):  # before the int check: bool is an int subclass
        return "1970-01-01T00:00:00Z"
    if isinstance(value, (int, float)):
        try:
            seconds = value / 1000 if value > 1e12 else value
            dt = datetime.fromtimestamp(seconds, tz=UTC)
        except (ValueError, OSError, OverflowError):
            # out-of-range years, NaN, infinities, or platform overflows
            return "1970-01-01T00:00:00Z"
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
    if isinstance(value, str):
        text = value.strip()
        # epoch seconds/milliseconds serialized as a string: coerce
        # instead of silently losing the timestamp
        if re.fullmatch(r"\d{10,}", text):
            return _to_iso_datetime(int(text))
        # Python <3.11 cannot parse the "Z" suffix, so probe with the
        # equivalent numeric offset.
        probe = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            datetime.fromisoformat(probe)
        except ValueError:
            return "1970-01-01T00:00:00Z"
        if text.endswith("z"):  # RFC 3339 requires the uppercase form
            return text[:-1] + "Z"
        return text
    return "1970-01-01T00:00:00Z"


def decode_caido_raw(raw: str) -> bytes:
    """Base64-decode a Caido raw HTTP payload into bytes."""
    if not raw:
        raise ValueError("Empty raw data")
    compact = "".join(raw.split())
    try:
        data = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"Failed to base64-decode raw data: {e}") from e
    if not data.strip():
        raise ValueError("Decoded raw data is empty")
    return data


def _split_head_body(data: bytes) -> tuple[bytes, bytes, int]:
    """Split raw HTTP bytes into (header_section_bytes, body_bytes, sep_len).

    The first boundary wins regardless of separator form, so a body that
    contains a different separator than its header section is not split
    at the wrong offset. sep_len is the byte length of the boundary that
    was consumed (4 for CRLFCRLF, 2 for LFLF, 0 when there is no body).
    """
    boundaries = []
    crlf_idx = data.find(b"\r\n\r\n")
    if crlf_idx != -1:
        boundaries.append((crlf_idx, 4))
    lf_idx = data.find(b"\n\n")
    if lf_idx != -1:
        boundaries.append((lf_idx, 2))
    if not boundaries:
        return data, b"", 0
    idx, size = min(boundaries)
    return data[:idx], data[idx + size :], size


def _first_line(header_section: bytes) -> str:
    sep = b"\r\n" if b"\r\n" in header_section else b"\n"
    return header_section.split(sep, 1)[0].decode("utf-8", errors="replace").strip()


def _parse_header_lines(header_section: bytes) -> list[Header]:
    """Return list of {name, value} dicts from the header section (skips the first line)."""
    sep = b"\r\n" if b"\r\n" in header_section else b"\n"
    headers: list[Header] = []
    for line in header_section.split(sep)[1:]:
        line_str = line.decode("utf-8", errors="replace")
        if line_str[:1] in (" ", "\t") and headers:
            # obs-fold continuation (RFC 7230 §3.2.4): join to previous value
            headers[-1]["value"] = (headers[-1]["value"] + " " + line_str.strip()).strip()
            continue
        if ":" not in line_str:
            continue
        k, v = line_str.split(":", 1)
        headers.append({"name": k.strip(), "value": v.strip()})
    return headers


def _get_header(headers: list[Header], name: str) -> str:
    """First value of a header by case-insensitive name, '' when absent."""
    lname = name.lower()
    return next((h["value"] for h in headers if h["name"].lower() == lname), "")


def _get_mime_type(headers: list[Header]) -> str:
    return _get_header(headers, "content-type").split(";")[0].strip()


def _parse_request_cookies(headers: list[Header]) -> list[Header]:
    cookies = []
    for h in headers:
        if h["name"].lower() != "cookie":
            continue
        for part in h["value"].split(";"):
            part = part.strip()
            if "=" in part:
                name, value = part.split("=", 1)
                cookies.append({"name": name.strip(), "value": value.strip()})
            elif part:
                cookies.append({"name": part, "value": ""})
    return cookies


def _parse_response_cookies(headers: list[Header]) -> list[Header]:
    cookies = []
    for h in headers:
        if h["name"].lower() != "set-cookie":
            continue
        parts = h["value"].split(";")
        first = parts[0].strip()
        if "=" in first:
            name, value = first.split("=", 1)
            cookie = {"name": name.strip(), "value": value.strip()}
        else:
            cookie = {"name": first, "value": ""}
        for attr in parts[1:]:
            attr = attr.strip()
            lower = attr.lower()
            if lower == "httponly":
                cookie["httpOnly"] = True
            elif lower == "secure":
                cookie["secure"] = True
            elif lower.startswith("path="):
                cookie["path"] = attr[5:]
            elif lower.startswith("domain="):
                cookie["domain"] = attr[7:]
            elif lower.startswith("expires="):
                cookie["expires"] = attr[8:]
        if "name" in cookie:
            cookies.append(cookie)
    return cookies


def _split_authority(value: Any) -> tuple[str, int | None]:
    """Split 'host[:port]' (bracketed-IPv6 aware) into (host, port or None).

    A present port is returned as int; absent or malformed ports yield
    None so callers can fall back to their own metadata.
    """
    v = (value or "").strip()
    if v.startswith("["):  # [::1] or [::1]:8080
        end = v.find("]")
        if end == -1:
            return v, None
        host, rest = v[1:end], v[end + 1 :]
        if rest.startswith(":") and rest[1:].isdigit():
            return host, int(rest[1:])
        return host, None
    if v.count(":") == 1:  # host:port
        host, _, port_text = v.rpartition(":")
        if port_text.isdigit():
            return host, int(port_text)
        return host, None
    return v, None  # bare host or raw (unbracketed) IPv6


def _host_only(value: str) -> str:
    """Bare host from a Host header value or authority (drops ':port')."""
    return _split_authority(value)[0]


def _build_url(scheme: str, host: str, port: int, url_path: str) -> str:
    """scheme://host[:port]/path — brackets IPv6 hosts, hides default ports."""
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if not url_path.startswith(("/", "?", "#")):
        url_path = "/" + url_path
    default_port = 443 if scheme == "https" else 80
    if port == default_port:
        return f"{scheme}://{host_part}{url_path}"
    return f"{scheme}://{host_part}:{port}{url_path}"


_CHUNK_SIZE_RE = re.compile(rb"([0-9a-fA-F]+)(;[^\r\n]*)?(?:\r\n|\n)")


def _dechunk_body(body: bytes) -> bytes | None:
    """Strictly decode chunked transfer framing (RFC 7230 §4.1),
    accepting CRLF or LF terminators — matching the tool's leniency
    for LF-only messages elsewhere.

    Returns the decoded body, or None when the bytes are not valid chunked
    framing — the caller then keeps the body untouched.
    """
    out = bytearray()
    rest = body
    while True:
        m = _CHUNK_SIZE_RE.match(rest)
        if not m:
            return None
        size = int(m.group(1), 16)
        rest = rest[m.end() :]
        if size == 0:
            # final terminator, optional trailer section, or (lenient) nothing left
            if rest in (b"", b"\r\n", b"\n") or rest.endswith((b"\r\n\r\n", b"\n\n")):
                return bytes(out)
            return None
        if len(rest) < size + 1:
            return None
        if rest[size : size + 2] == b"\r\n":
            out += rest[:size]
            rest = rest[size + 2 :]
        elif rest[size : size + 1] == b"\n":
            out += rest[:size]
            rest = rest[size + 1 :]
        else:
            return None


def _maybe_dechunk(body_bytes: bytes, headers: list[Header]) -> bytes:
    """De-chunk the body when Transfer-Encoding says chunked AND the bytes
    actually carry valid chunked framing (stays untouched otherwise)."""
    if "chunked" in _get_header(headers, "transfer-encoding").lower():
        decoded = _dechunk_body(body_bytes)
        if decoded is not None:
            return decoded
    return body_bytes


_SUPPORTED_CODINGS = {"gzip", "x-gzip", "deflate"}

# Hard limit on decompressed body size. Responses exceeding it keep their
# wire bytes untouched, so a small compressed payload cannot exhaust memory.
_MAX_DECODED_SIZE = 1024 * 1024 * 1024  # 1 GiB

# Run-wide cap on cumulative decompressed output, in MiB. The per-body cap
# alone cannot stop an export packed with many individually-small bombs that
# accumulate in memory entry by entry.
_DEFAULT_MAX_DECODED_MB = 2048


class _DecodeBudget:
    """Cumulative byte budget for decompressed response bodies across one
    conversion. Bodies that would exceed the remaining budget keep their
    wire bytes — the same conservative fallback as the per-body cap."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0
        self.denied = 0

    def remaining(self) -> int:
        return self.limit - self.used

    def spend(self, amount: int) -> bool:
        if amount > self.limit - self.used:
            self.denied += 1
            return False
        self.used += amount
        return True


def _bounded_gzip_decompress(data: bytes) -> bytes:
    """gzip decode with a hard output cap (multi-member safe).

    Concatenated members decode in sequence. Bytes trailing the last
    member that are not a valid next member raise zlib.error, so the
    caller keeps the wire bytes instead of silently dropping the tail.
    """
    out = bytearray()
    rest = data
    while rest:
        dec = zlib.decompressobj(31)
        out += dec.decompress(rest, _MAX_DECODED_SIZE + 1)
        if len(out) > _MAX_DECODED_SIZE or dec.unconsumed_tail:
            raise ValueError("decompressed body exceeds safety cap")
        out += dec.flush()
        if len(out) > _MAX_DECODED_SIZE:
            raise ValueError("decompressed body exceeds safety cap")
        if not dec.eof:
            raise zlib.error("incomplete or truncated stream")
        rest = dec.unused_data
    return bytes(out)


def _bounded_zlib_decompress(data: bytes, wbits: int) -> bytes:
    """One-shot zlib.decompress with a hard output cap.

    Streams that end early or carry trailing bytes after the stream
    terminator raise zlib.error: the caller keeps the wire bytes rather
    than silently decoding a prefix or dropping the tail.
    """
    dec = zlib.decompressobj(wbits)
    out = dec.decompress(data, _MAX_DECODED_SIZE + 1)
    if len(out) > _MAX_DECODED_SIZE or dec.unconsumed_tail:
        raise ValueError("decompressed body exceeds safety cap")
    out += dec.flush()
    if len(out) > _MAX_DECODED_SIZE:
        raise ValueError("decompressed body exceeds safety cap")
    if not dec.eof:
        raise zlib.error("incomplete or truncated stream")
    if dec.unused_data:
        raise zlib.error("trailing data after compressed stream")
    return out


def _inflate(data: bytes) -> bytes:
    try:
        return _bounded_zlib_decompress(data, 15)
    except zlib.error:
        # Many servers send raw deflate (RFC 1951) despite the spec
        return _bounded_zlib_decompress(data, -15)


def _maybe_decompress(
    body_bytes: bytes, headers: list[Header], decode_budget: _DecodeBudget | None = None
) -> tuple[bytes, bool]:
    """Decode Content-Encoding when every coding is one we support.

    Returns (decoded_bytes, applied). applied is True only when the
    body was actually decoded; when the header is absent, uses an
    unsupported coding (br, zstd, ...), the bytes fail to decode or
    carry trailing garbage, the decoded size would exceed the
    decompression-bomb cap, or the cumulative decode_budget for the
    run is exhausted, the body is returned untouched with applied
    False — e.g. exports where Caido already stored the decoded body
    while keeping the header.
    """
    header_val = _get_header(headers, "content-encoding").strip().lower()
    if not header_val:
        return body_bytes, False
    codings = [c.strip() for c in header_val.split(",") if c.strip()]
    if not codings or not all(c in _SUPPORTED_CODINGS for c in codings):
        return body_bytes, False
    if decode_budget is not None and decode_budget.remaining() <= 0:
        # Budget already exhausted (or --max-decoded 0): skip the work
        # entirely instead of inflating up to the per-body cap only to
        # discard it. Keeps the wire bytes and counts as a denied body.
        decode_budget.denied += 1
        return body_bytes, False
    out = body_bytes
    try:
        for coding in codings:
            out = _bounded_gzip_decompress(out) if coding in ("gzip", "x-gzip") else _inflate(out)
    except (zlib.error, OSError, EOFError, ValueError):
        return body_bytes, False
    if decode_budget is not None and not decode_budget.spend(len(out)):
        return body_bytes, False
    return out, True


def parse_raw_request(
    raw: str,
    host: Any,
    is_tls: bool,
    port: Any,
    path: Any,
    decode_budget: _DecodeBudget | None = None,
) -> dict[str, Any]:
    data = decode_caido_raw(raw)
    head_bytes, body_bytes, sep_len = _split_head_body(data)

    fl = _first_line(head_bytes)
    parts = fl.split()
    if len(parts) < 2:
        # Do not echo the request line: it routinely carries secrets in the
        # query string (tokens, session ids). This message reaches stderr.
        raise ValueError("Unexpected request line format (expected method and target)")

    method = parts[0]
    _path = parts[1]  # includes query string as sent
    http_version = parts[2] if len(parts) >= 3 else "HTTP/1.1"

    headers = _parse_header_lines(head_bytes)

    scheme = "https" if is_tls else "http"
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = 443 if is_tls else 80

    # only a real host string from the export is trusted; garbage
    # metadata (numbers, containers) falls back to the Host header
    if not isinstance(host, str) or not host:
        host = _host_only(_get_header(headers, "host") or "localhost")

    if _path.startswith(("http://", "https://")):
        # Absolute-form request line (RFC 7230 §5.3.2): the URI is the URL.
        url = _path
    elif method == "CONNECT":
        # Authority-form (§5.3.3): the request line carries the tunnel
        # target host:port; a port there wins over the entry metadata.
        conn_host, conn_port = _split_authority(_path)
        if conn_port is not None:
            port = conn_port
        url = _build_url(scheme, conn_host, port, "/")
    else:
        # Prefer _path from the request line (carries query string); fall
        # back to Caido's path field or "/" only for wildcard requests.
        url_path = _path if _path and _path != "*" else (path or "/")
        url = _build_url(scheme, host, port, url_path)

    body_bytes = _maybe_dechunk(body_bytes, headers)
    # Content-Encoding on requests is decoded too (subject to the same
    # budget/cap guards as responses): postData.text should carry the
    # form data the server actually received, not compressed wire bytes
    decoded_body, body_decoded = _maybe_decompress(body_bytes, headers, decode_budget)

    query = [
        {"name": k, "value": v} for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True)
    ]
    body_size = len(body_bytes)
    mime_type = _get_mime_type(headers)
    cookies = _parse_request_cookies(headers)

    req: dict[str, Any] = {
        "method": method,
        "url": url,
        "httpVersion": http_version,
        "cookies": cookies,
        "headers": headers,
        "queryString": query,
        "headersSize": len(head_bytes) + sep_len,
        "bodySize": body_size,
    }

    if body_bytes:
        post_data: dict[str, Any] = {"mimeType": mime_type, "params": []}
        try:
            body_text = decoded_body.decode("utf-8")
        except UnicodeDecodeError:
            # Binary request body: base64-encode so the bytes survive a
            # round-trip (mirrors the response side). HAR 1.2 defines no
            # postData.encoding field, so "base64" here is a documented
            # extension — see README. No params: binary is not form data.
            post_data["text"] = base64.b64encode(decoded_body).decode("ascii")
            post_data["encoding"] = "base64"
        else:
            post_data["text"] = body_text
            # Params are parsed only when the bytes are real form data: no
            # Content-Encoding, an explicit identity coding, or a compressed
            # body that actually decoded above. Unsupported codings (br,
            # zstd) or failed decodes leave the wire bytes, which are not
            # form data.
            body_encoding = _get_header(headers, "content-encoding").strip().lower()
            if "application/x-www-form-urlencoded" in mime_type and (
                body_decoded or body_encoding in ("", "identity")
            ):
                post_data["params"] = [
                    {"name": k, "value": v} for k, v in parse_qsl(body_text, keep_blank_values=True)
                ]
        req["postData"] = post_data

    return req


def parse_raw_response(raw: str, decode_budget: _DecodeBudget | None = None) -> dict[str, Any]:
    data = decode_caido_raw(raw)
    head_bytes, body_bytes, sep_len = _split_head_body(data)

    fl = _first_line(head_bytes)
    parts = fl.split(" ", 2)
    if len(parts) < 2:
        # Do not echo the raw status line (server-controlled reason phrase).
        raise ValueError("Unexpected status line format (expected version and status code)")

    http_version = parts[0]
    status = int(parts[1])
    status_text = parts[2] if len(parts) > 2 else ""

    headers = _parse_header_lines(head_bytes)
    cookies = _parse_response_cookies(headers)
    mime_type = _get_mime_type(headers)
    redirect_url = _get_header(headers, "location")

    body_bytes = _maybe_dechunk(body_bytes, headers)
    body_size = len(body_bytes)  # entity size as received (post transfer-decode)

    content: dict[str, Any] = {
        "size": body_size,
        "mimeType": mime_type,
        "text": "",
    }
    if body_bytes:
        decoded, applied = _maybe_decompress(body_bytes, headers, decode_budget)
        # content.size is the decoded length; compression reports bytes
        # saved and is only emitted when a decode actually happened and
        # saved space (tiny incompressible payloads decode larger than
        # their wire size)
        content["size"] = len(decoded)
        if applied and len(decoded) - len(body_bytes) > 0:
            content["compression"] = len(decoded) - len(body_bytes)
        try:
            content["text"] = decoded.decode("utf-8")
        except UnicodeDecodeError:
            # HAR 1.2: binary payloads are base64 with content.encoding set
            content["text"] = base64.b64encode(decoded).decode("ascii")
            content["encoding"] = "base64"

    return {
        "status": status,
        "statusText": status_text,
        "httpVersion": http_version,
        "cookies": cookies,
        "headers": headers,
        "content": content,
        "redirectURL": redirect_url,
        "headersSize": len(head_bytes) + sep_len,
        "bodySize": body_size,
    }


def get_entry_id(item: dict[str, Any], idx: int) -> str:
    return (
        item.get("id")
        or item.get("uuid")
        or item.get("request_id")
        or item.get("hash")
        or f"index-{idx}"
    )


def _coerce_duration_ms(value: Any) -> float:
    """Best-effort coercion of a duration field to non-negative milliseconds.

    Accepts ints, floats, and numeric strings. Returns 0 for missing
    values, bools, non-numeric strings, NaN/infinities, and negatives —
    callers fall through to the next timing source.
    """
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        ms = value
    elif isinstance(value, str):
        try:
            ms = float(value.strip())
        except ValueError:
            return 0
    else:
        return 0
    if not math.isfinite(ms) or ms < 0:
        return 0
    return ms


def _unwrap_export(data: Any) -> Any:
    """Peel common container shapes (raw GraphQL responses etc.) down to
    the entry list: {"data": {"requests": {"nodes": [...]}}} -> [...]."""
    for _ in range(4):
        if not isinstance(data, dict):
            break
        for key in ("data", "requests", "nodes"):
            value = data.get(key)
            if isinstance(value, (list, dict)):
                data = value
                break
        else:
            break
    return data


def _same_source_and_output(input_path: Path, output_path: Path) -> bool:
    """True when the output names the same file as the input export —
    by resolved path (covers symlinks) or by inode (covers hardlinks)."""
    if input_path.resolve() == output_path.resolve():
        return True
    try:
        return os.path.samefile(input_path, output_path)
    except OSError:
        return False


def caido_to_har(
    input_path: Path, output_path: Path, max_decoded_mb: int | None = None
) -> dict[str, int]:
    if max_decoded_mb is None:
        max_decoded_mb = _DEFAULT_MAX_DECODED_MB
    if _same_source_and_output(input_path, output_path):
        raise ValueError(
            f"Output path ({output_path}) must differ from the input export "
            f"({input_path}) — refusing to overwrite the source export."
        )
    try:
        # utf-8-sig transparently accepts a UTF-8 BOM if one is present
        with input_path.open("r", encoding="utf-8-sig") as f:
            caido_data = json.load(f)
    except UnicodeDecodeError as e:
        raise ValueError(f"Input is not valid UTF-8 text: {e}") from e
    except json.JSONDecodeError as e:
        raise ValueError(f"Input is not valid JSON: {e}") from e

    caido_data = _unwrap_export(caido_data)
    if not isinstance(caido_data, list):
        raise ValueError(
            "Input is not a Caido export: expected a JSON array of entries "
            f"(got {type(caido_data).__name__})."
        )

    entries = []
    skipped_missing = 0
    skipped_error = 0
    decode_budget = _DecodeBudget(max_decoded_mb * 1024 * 1024)

    for idx, item in enumerate(caido_data):
        if not isinstance(item, dict):
            click.echo(f"[WARN] Skipping entry {idx}: not an object", err=True)
            skipped_error += 1
            continue

        host = item.get("host")
        path = item.get("path") or "/"
        is_tls = item.get("is_tls", True)
        if isinstance(is_tls, str):
            # string forms coerce like booleans, not like bare truthiness
            is_tls = is_tls.strip().lower() not in ("false", "0", "no", "off", "")
        elif isinstance(is_tls, int):
            # plain 0/1 numbers mean false/true
            is_tls = bool(is_tls)
        else:
            # None / containers / other garbage: the documented TLS
            # default, so scheme and port metadata stay consistent
            is_tls = True
        try:
            port = int(item.get("port") or (443 if is_tls else 80))
        except (TypeError, ValueError):
            port = 443 if is_tls else 80
        started = _to_iso_datetime(item.get("created_at"))
        req_created_at = item.get("created_at")

        raw_req = item.get("raw", "")
        resp = item.get("response")
        if not isinstance(resp, dict):
            # truthy garbage (string/list/number) has no raw payload to read
            resp = {}
        raw_resp = resp.get("raw") or item.get("response_raw", "")

        # Caido may expose response duration under various field names;
        # garbage values are skipped, not trusted
        duration_ms: float = 0
        for field in ("duration", "time", "time_ms"):
            duration_ms = _coerce_duration_ms(resp.get(field))
            if duration_ms:
                break

        # Official Caido exports carry no duration; the request/response
        # created_at pair (epoch ms) yields the same measurement.
        if not duration_ms and isinstance(req_created_at, (int, float)):
            resp_created_at = resp.get("created_at")
            if isinstance(resp_created_at, (int, float)):
                delta = resp_created_at - req_created_at
                if delta > 0:
                    duration_ms = delta

        entry_id = get_entry_id(item, idx)

        if not raw_req or not raw_resp:
            click.echo(
                f"[WARN] Skipping entry {idx} (id={entry_id}): "
                f"missing raw request or response "
                f"(raw_req_present={bool(raw_req)}, raw_resp_present={bool(raw_resp)})",
                err=True,
            )
            skipped_missing += 1
            continue

        try:
            har_req = parse_raw_request(raw_req, host, is_tls, port, path, decode_budget)
            har_resp = parse_raw_response(raw_resp, decode_budget)
        except Exception as e:
            # Never echo the raw request/response line here: it can carry
            # secrets (query-string tokens, session ids). idx + id locate the
            # offending entry without logging captured traffic.
            click.echo(
                f"[WARN] Skipping entry {idx} (id={entry_id}): {e}",
                err=True,
            )
            skipped_error += 1
            continue

        timings = {"send": 0, "wait": duration_ms, "receive": 0}

        entries.append(
            {
                "startedDateTime": started or "1970-01-01T00:00:00Z",
                "time": sum(timings.values()),
                "request": har_req,
                "response": har_resp,
                "cache": {},
                "timings": timings,
            }
        )

    if decode_budget.denied:
        click.echo(
            f"[WARN] Cumulative decompressed body data exceeded the "
            f"{max_decoded_mb} MiB cap (--max-decoded); "
            f"{decode_budget.denied} compressed body/bodies were kept as "
            f"wire bytes.",
            err=True,
        )

    har = {
        "log": {
            "version": "1.2",
            "creator": {
                "name": "caido2har",
                "version": __version__,
            },
            "entries": entries,
        }
    }

    total_skipped = skipped_missing + skipped_error
    if not entries and total_skipped:
        # A total conversion failure must not destroy a previously good
        # HAR: nothing is written and the CLI reports failure.
        return {
            "written": 0,
            "skipped_missing": skipped_missing,
            "skipped_error": skipped_error,
        }

    if output_path.parent and not output_path.parent.exists():
        output_path.parent.mkdir(parents=True, exist_ok=True)

    # Atomic write: a crash mid-dump cannot leave a partial HAR on disk,
    # and a failed run cannot clobber the previous output.
    tmp_out = output_path.with_name(output_path.name + ".tmp")
    try:
        with tmp_out.open("w", encoding="utf-8") as f:
            json.dump(har, f, indent=2)
        os.replace(tmp_out, output_path)
    except BaseException:
        tmp_out.unlink(missing_ok=True)
        raise

    click.echo(f"Wrote {len(entries)} entries to {output_path}")
    if total_skipped:
        click.echo(
            f"Skipped {total_skipped} entries "
            f"(missing raw={skipped_missing}, parse errors={skipped_error})"
        )

    return {
        "written": len(entries),
        "skipped_missing": skipped_missing,
        "skipped_error": skipped_error,
    }
