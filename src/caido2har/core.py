"""Core logic for caido2har: parse Caido raw HTTP exports (JSON or CSV,
one or several files) into HAR 1.2.

No CLI argument parsing lives here — see cli.py. This module is stdlib-only:
diagnostic warnings go to stderr and the run summary to stdout (or to stderr
when the HAR itself is written to stdout).
"""

from __future__ import annotations

import base64
import binascii
import csv
import glob
import io
import json
import math
import os
import re
import sys
import tempfile
import zlib
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

__version__ = "0.11"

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
            try:
                return _to_iso_datetime(int(text))
            except ValueError:
                # beyond Python's int-string conversion limit (4300 digits)
                return "1970-01-01T00:00:00Z"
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


def _timestamp_to_datetime(value: Any) -> datetime | None:
    """Caido's created_at as an aware UTC datetime, or None.

    Accepts the shapes _to_iso_datetime does (epoch seconds/milliseconds
    as a number or digit string, ISO 8601 strings; a timezone-naive string
    is taken as UTC) but returns None instead of a placeholder date when
    the value is missing or unusable: callers need a real instant or
    nothing at all.
    """
    if isinstance(value, bool):  # before the int check: bool is an int subclass
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000 if value > 1e12 else value, tz=UTC)
        if isinstance(value, str):
            text = value.strip()
            if re.fullmatch(r"[0-9]{10,}", text):
                return _timestamp_to_datetime(int(text))
            return _as_utc(datetime.fromisoformat(text))
    except (ValueError, OSError, OverflowError):
        # garbage strings, out-of-range years, NaN, infinities, digit
        # strings beyond the int conversion limit, platform overflows
        return None
    return None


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


def _decode_header_bytes(raw: bytes) -> str:
    """Decode header-section bytes without losing information.

    UTF-8 when the bytes are valid UTF-8; otherwise Latin-1 (the historical
    HTTP header charset), which maps every byte to one code point and is
    therefore reversible — unlike U+FFFD replacement.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _decode_request_target(raw: bytes) -> str:
    """Request target as URL text. Valid UTF-8 passes through; otherwise the
    non-ASCII bytes are percent-encoded so the exact bytes stay recoverable."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return "".join(chr(b) if b < 0x80 else f"%{b:02X}" for b in raw)


def _first_line(header_section: bytes) -> bytes:
    sep = b"\r\n" if b"\r\n" in header_section else b"\n"
    return header_section.split(sep, 1)[0].strip()


def _parse_header_lines(header_section: bytes) -> list[Header]:
    """Return list of {name, value} dicts from the header section (skips the first line)."""
    sep = b"\r\n" if b"\r\n" in header_section else b"\n"
    headers: list[Header] = []
    for line in header_section.split(sep)[1:]:
        line_str = _decode_header_bytes(line)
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


def _cookie_expires_iso(value: str) -> str | None:
    """Set-Cookie Expires date -> ISO 8601 (HAR 1.2 requires it), or None
    when the date does not parse."""
    try:
        dt = parsedate_to_datetime(value.strip().replace("-", " "))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


# HAR dates are four-digit-year ISO 8601, so this is the latest expiry a
# cookie can carry; a Max-Age reaching past it is clamped here.
_COOKIE_EXPIRES_MAX = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
# Seconds from year 1 to year 9999 fit in 12 digits: anything longer is past
# the clamp whatever the reference time, and is never converted to an int.
_MAX_AGE_MAX_DIGITS = 12


def _as_utc(dt: datetime) -> datetime | None:
    """Normalise to aware UTC (a naive datetime is taken as UTC); None when
    the shift leaves the representable range."""
    try:
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except OverflowError:
        return None


def _http_date_to_datetime(value: str) -> datetime | None:
    """HTTP `Date` header -> aware UTC datetime, or None when it does not parse."""
    try:
        return _as_utc(parsedate_to_datetime(value.strip()))
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _cookie_max_age_expires(value: str, reference: datetime) -> str | None:
    """Set-Cookie Max-Age -> ISO 8601 expiry relative to `reference` (UTC).

    Returns None when the value is not an integer per RFC 6265 5.2.2 (an
    optional "-" followed by ASCII digits), so the attribute is ignored.
    Zero and negative values mean "already expired" and yield the reference
    time itself; values that would pass year 9999 are clamped to its last
    second.
    """
    text = value.strip()
    if not re.fullmatch(r"-?[0-9]+", text):
        return None
    digits = text.lstrip("-").lstrip("0")
    if text.startswith("-") or not digits:
        expires = reference
    elif len(digits) > _MAX_AGE_MAX_DIGITS:
        expires = _COOKIE_EXPIRES_MAX
    else:
        try:
            expires = min(reference + timedelta(seconds=int(digits)), _COOKIE_EXPIRES_MAX)
        except OverflowError:
            expires = _COOKIE_EXPIRES_MAX
    return expires.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _parse_response_cookies(
    headers: list[Header], reference_time: datetime | None = None
) -> list[Header]:
    """Parse Set-Cookie headers into HAR cookies.

    Max-Age is folded into `expires` (HAR 1.2 has no field for it), relative
    to the response `Date` header or, when that is absent or unparseable, to
    `reference_time`. With neither, Max-Age is left unmapped: the expiry is
    never derived from the wall clock.
    """
    received = _http_date_to_datetime(_get_header(headers, "date"))
    if received is None and reference_time is not None:
        received = _as_utc(reference_time)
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
        max_age_expires: str | None = None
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
                # HAR wants ISO 8601; an unparseable date is dropped rather
                # than emitted in a format validators reject
                expires = _cookie_expires_iso(attr[8:])
                if expires is not None:
                    cookie["expires"] = expires
            elif lower.startswith("samesite="):
                cookie["sameSite"] = attr[9:]
            elif received is not None and "=" in attr:
                attr_name, _, attr_value = attr.partition("=")
                if attr_name.strip().lower() == "max-age":
                    # an invalid Max-Age is ignored as if absent; among
                    # valid ones the last wins
                    max_age_expires = (
                        _cookie_max_age_expires(attr_value, received) or max_age_expires
                    )
        if max_age_expires is not None:
            # Max-Age takes precedence over Expires (RFC 6265 5.3)
            cookie["expires"] = max_age_expires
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
    # Walk the body by offset: re-slicing the remainder per chunk is
    # quadratic and stalls on large bodies sent in small chunks.
    pos = 0
    total = len(body)
    while True:
        m = _CHUNK_SIZE_RE.match(body, pos)
        if not m:
            return None
        size = int(m.group(1), 16)
        pos = m.end()
        if size == 0:
            # final terminator, optional trailer section, or (lenient) nothing left
            rest = body[pos:]
            if rest in (b"", b"\r\n", b"\n") or rest.endswith((b"\r\n\r\n", b"\n\n")):
                return bytes(out)
            return None
        end = pos + size
        if total < end + 1:
            return None
        if body[end : end + 2] == b"\r\n":
            out += body[pos:end]
            pos = end + 2
        elif body[end : end + 1] == b"\n":
            out += body[pos:end]
            pos = end + 1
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

    # split on bytes: only ASCII whitespace separates request-line tokens
    parts = _first_line(head_bytes).split()
    if len(parts) < 2:
        # Do not echo the request line: it routinely carries secrets in the
        # query string (tokens, session ids). This message reaches stderr.
        raise ValueError("Unexpected request line format (expected method and target)")

    method = _decode_header_bytes(parts[0])
    _path = _decode_request_target(parts[1])  # includes query string as sent
    http_version = _decode_header_bytes(parts[2]) if len(parts) >= 3 else "HTTP/1.1"

    headers = _parse_header_lines(head_bytes)

    scheme = "https" if is_tls else "http"
    try:
        port = int(port)
    except (TypeError, ValueError, OverflowError):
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
        # The scheme must describe the tunnel target, not the client->proxy
        # hop: is_tls can be False on a cleartext hop whose CONNECT target is
        # TLS, which would wrongly yield http. Treat the target as TLS when
        # its port is the HTTPS default (443), keeping is_tls as a fallback
        # for TLS tunnels on non-standard ports. (issue #2)
        connect_scheme = "https" if (is_tls or port == 443) else "http"
        url = _build_url(connect_scheme, conn_host, port, "/")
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


def parse_raw_response(
    raw: str,
    decode_budget: _DecodeBudget | None = None,
    reference_time: datetime | None = None,
) -> dict[str, Any]:
    """Parse a raw response into a HAR response object.

    `reference_time` is when the response was received (a naive datetime
    is taken as UTC); it anchors cookie Max-Age only when the response has
    no parseable `Date` header.
    """
    data = decode_caido_raw(raw)
    head_bytes, body_bytes, sep_len = _split_head_body(data)

    parts = _first_line(head_bytes).split(b" ", 2)
    if len(parts) < 2:
        # Do not echo the raw status line (server-controlled reason phrase).
        raise ValueError("Unexpected status line format (expected version and status code)")

    http_version = _decode_header_bytes(parts[0])
    try:
        status = int(parts[1])
    except ValueError:
        # same rule: the offending token is server-controlled, never echoed
        raise ValueError("Unexpected status line format (non-numeric status code)") from None
    status_text = _decode_header_bytes(parts[2]) if len(parts) > 2 else ""

    headers = _parse_header_lines(head_bytes)
    cookies = _parse_response_cookies(headers, reference_time)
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
    try:
        if not math.isfinite(ms) or ms < 0:
            return 0
    except OverflowError:
        # an int too large for a float is not a plausible duration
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


_STDIO = "-"


def _is_stdio(path: Path) -> bool:
    """True when the path is the conventional "-" (stdin / stdout)."""
    return str(path) == _STDIO


def _warn(message: str) -> None:
    print(message, file=sys.stderr)


def _input_label(path: Path) -> str:
    """How an input is named in warnings and errors."""
    return "<stdin>" if _is_stdio(path) else str(path)


_GLOB_MAGIC = re.compile(r"[*?\[]")


def _checked_input_file(value: str) -> Path:
    """An existing path as an input file, or a ValueError saying why not."""
    if os.path.isdir(value):
        raise ValueError(f"File '{value}' is a directory.")
    if not os.access(value, os.R_OK):
        raise ValueError(f"File '{value}' is not readable.")
    return Path(value)


def expand_inputs(values: Sequence[str]) -> list[Path]:
    """Resolve the -i values into the ordered list of input files.

    Each value is, in this order of precedence: "-" (stdin, at most once);
    an existing path, taken literally even when its name contains glob
    characters; or a glob pattern ("*", "?", "[...]", recursive "**"),
    expanded to the files it matches, sorted by path. The given order is
    kept and nothing is de-duplicated. A value that names no file raises
    ValueError.
    """
    paths: list[Path] = []
    for value in values:
        if value == _STDIO:
            if any(_is_stdio(p) for p in paths):
                raise ValueError("stdin (-) can be given as an input only once.")
            paths.append(Path(_STDIO))
        elif not value:
            raise ValueError("Input path is empty.")
        elif os.path.exists(value):
            paths.append(_checked_input_file(value))
        elif _GLOB_MAGIC.search(value):
            matches = sorted(m for m in glob.glob(value, recursive=True) if os.path.isfile(m))
            if not matches:
                raise ValueError(
                    f"Input pattern '{value}' matches no files "
                    "(check the pattern, or pass the export paths explicitly)."
                )
            paths.extend(_checked_input_file(m) for m in matches)
        else:
            raise ValueError(f"File '{value}' does not exist.")
    return paths


def _read_input_text(input_path: Path) -> str:
    """Read one export, from a file or stdin for "-", as text."""
    try:
        data = sys.stdin.buffer.read() if _is_stdio(input_path) else input_path.read_bytes()
    except OSError as e:
        raise ValueError(
            f"Failed to read input {_input_label(input_path)}: {e.strerror or e}"
        ) from e
    try:
        # utf-8-sig transparently accepts a UTF-8 BOM if one is present
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"Input is not valid UTF-8 text: {e}") from e


class _RowError:
    """Stands in for a CSV row that cannot become an entry; the conversion
    loop reports it as a skipped entry (a soft failure) with this reason."""

    def __init__(self, reason: str) -> None:
        self.reason = reason


# Columns of the official Caido CSV export that are numbers / booleans in the
# JSON export. They are converted back so both formats feed identical entries
# to the conversion ("response_" is stripped from the name first).
_CSV_INT_COLUMNS = frozenset({"id", "length", "port", "parent_id", "created_at", "status_code"})
_CSV_BOOL_COLUMNS = frozenset({"is_tls", "edited"})
_CSV_RESPONSE_PREFIX = "response_"
# 18 digits always fit a signed 64-bit integer; anything longer stays text
_CSV_INT_RE = re.compile(r"-?[0-9]{1,18}")


def _csv_value(name: str, text: str) -> Any:
    """One CSV field as the value the JSON export would carry: an empty
    field is null, numeric and boolean columns regain their type, and
    everything else (the base64 raw blobs included) stays verbatim text."""
    if text == "":
        return None
    if name in _CSV_INT_COLUMNS and _CSV_INT_RE.fullmatch(text):
        return int(text)
    if name in _CSV_BOOL_COLUMNS and text in ("true", "false"):
        return text == "true"
    return text


def _csv_row_to_item(names: Sequence[str], row: Sequence[str]) -> dict[str, Any]:
    """Rebuild the JSON-export entry shape from a flat CSV row: the
    response_* columns nest under "response", which is omitted when every
    one of them is empty (a request without a response)."""
    item: dict[str, Any] = {}
    response: dict[str, Any] = {}
    for name, text in zip(names, row, strict=True):
        if name.startswith(_CSV_RESPONSE_PREFIX) and len(name) > len(_CSV_RESPONSE_PREFIX):
            key = name[len(_CSV_RESPONSE_PREFIX) :]
            response[key] = _csv_value(key, text)
        else:
            item[name] = _csv_value(name, text)
    if any(value is not None for value in response.values()):
        item["response"] = response
    return item


def _raise_csv_field_limit() -> int:
    """Lift csv's 128 KiB per-field cap (raw blobs are routinely larger) and
    return the previous limit so the caller can restore it."""
    previous = csv.field_size_limit()
    limit = sys.maxsize
    while True:
        try:
            csv.field_size_limit(limit)
        except OverflowError:  # platforms whose C long is narrower than ssize_t
            limit //= 2
        else:
            return previous


def _load_csv_rows(reader: Any, header: Sequence[str]) -> list[Any]:
    """Entries from the data rows of a Caido CSV export (header consumed)."""
    names = [name.strip() for name in header]
    if len(set(names)) != len(names):
        raise ValueError(
            "Input is not a Caido CSV export: duplicate column name in the header row."
        )
    items: list[Any] = []
    for row in reader:
        if not row:  # blank line
            continue
        if len(row) != len(names):
            # never echo the row: it is captured traffic
            items.append(_RowError(f"CSV row has {len(row)} fields, expected {len(names)}"))
            continue
        items.append(_csv_row_to_item(names, row))
    return items


def _parse_export(text: str, input_path: Path) -> list[Any]:
    """Decode one export into its list of entries.

    The format is detected from the content: text starting with "[" or "{"
    is JSON; otherwise a first row that carries a "raw" column is the header
    of a Caido CSV export. Anything else is reported as invalid CSV when the
    file is named *.csv and as invalid JSON otherwise.
    """
    if text.lstrip()[:1] not in ("[", "{"):
        previous_limit = _raise_csv_field_limit()
        try:
            # strict: malformed quoting is an error, never a silent misparse
            reader = csv.reader(io.StringIO(text, newline=""), strict=True)
            try:
                header = next((row for row in reader if row), None)
            except csv.Error:
                header = None
            is_csv_name = input_path.suffix.lower() == ".csv"
            if header is not None and "raw" in (name.strip() for name in header):
                try:
                    return _load_csv_rows(reader, header)
                except csv.Error as e:
                    # csv's messages describe the syntax problem and never
                    # quote the field content
                    raise ValueError(f"Input is not valid CSV (line {reader.line_num}): {e}") from e
            if is_csv_name:
                raise ValueError(
                    "Input is not a Caido CSV export: the header row has no 'raw' "
                    'column (expected Caido\'s "As CSV" export, header row included).'
                )
        finally:
            csv.field_size_limit(previous_limit)
    try:
        data = _unwrap_export(json.loads(text))
    except json.JSONDecodeError as e:
        raise ValueError(f"Input is not valid JSON: {e}") from e
    if not isinstance(data, list):
        raise ValueError(
            "Input is not a Caido export: expected a JSON array of entries "
            f"(got {type(data).__name__})."
        )
    return data


def _iter_items(inputs: Sequence[Path]) -> Iterator[tuple[int, str, Any]]:
    """Yield (index in its file, origin, entry) for every entry of every
    input, in input order then in-file order. Inputs are loaded one at a
    time. origin is "" for a single input and " of <file>" for several, so
    warnings name the file an entry came from. A file that cannot be read
    or parsed raises ValueError (naming the file when there are several).
    """
    several = len(inputs) > 1
    for input_path in inputs:
        label = _input_label(input_path)
        text = _read_input_text(input_path)
        try:
            items = _parse_export(text, input_path)
        except ValueError as e:
            if several:
                raise ValueError(f"{label}: {e}") from e
            raise
        del text
        origin = f" of {label}" if several else ""
        for idx, item in enumerate(items):
            yield idx, origin, item


def _write_har(har: dict[str, Any], output_path: Path, compact: bool) -> None:
    """Serialize the HAR to stdout ("-") or atomically to a file."""

    def dump(stream: Any) -> None:
        # allow_nan=False: NaN/Infinity are not JSON; never emit them
        if compact:
            json.dump(har, stream, separators=(",", ":"), allow_nan=False)
        else:
            json.dump(har, stream, indent=2, allow_nan=False)

    if _is_stdio(output_path):
        dump(sys.stdout)
        sys.stdout.write("\n")
        sys.stdout.flush()
        return

    if output_path.parent and not output_path.parent.exists():
        output_path.parent.mkdir(parents=True, exist_ok=True)

    # Atomic write: a crash mid-dump cannot leave a partial HAR on disk,
    # and a failed run cannot clobber the previous output. The temp file
    # gets a unique name so it can never collide with the input export or
    # with an unrelated "<output>.tmp" sibling.
    fd, tmp_name = tempfile.mkstemp(
        dir=output_path.parent, prefix=output_path.name + ".", suffix=".tmp"
    )
    tmp_out = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            dump(f)
        # mkstemp creates the file 0600; restore the usual umask-derived
        # mode so the output is created like any other file
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(tmp_out, 0o666 & ~umask)
        os.replace(tmp_out, output_path)
    except BaseException:
        tmp_out.unlink(missing_ok=True)
        raise


def _unanswered_response() -> dict[str, Any]:
    """Placeholder HAR response for a request Caido holds no response for
    (status 0, the same convention browsers use for failed requests)."""
    return {
        "status": 0,
        "statusText": "",
        "httpVersion": "",
        "cookies": [],
        "headers": [],
        "content": {"size": 0, "mimeType": "x-unknown", "text": ""},
        "redirectURL": "",
        "headersSize": -1,
        "bodySize": -1,
    }


def _matches_filters(
    har_req: dict[str, Any],
    har_resp: dict[str, Any],
    hosts: Sequence[str],
    statuses: Sequence[int],
    methods: Sequence[str],
) -> bool:
    """True when the entry passes every active filter (filters AND together;
    several values of one filter OR together)."""
    if methods and har_req["method"].upper() not in {m.upper() for m in methods}:
        return False
    if statuses and har_resp["status"] not in statuses:
        return False
    if hosts:
        try:
            hostname = urlsplit(har_req["url"]).hostname or ""
        except ValueError:
            hostname = ""
        if not any(fnmatchcase(hostname.lower(), pattern.lower()) for pattern in hosts):
            return False
    return True


def caido_to_har(
    input_path: Path | Sequence[Path],
    output_path: Path,
    max_decoded_mb: int | None = None,
    *,
    keep_unanswered: bool = False,
    hosts: Sequence[str] = (),
    statuses: Sequence[int] = (),
    methods: Sequence[str] = (),
    compact: bool = False,
) -> dict[str, int]:
    """Convert one or several Caido exports (JSON or CSV) into one HAR 1.2 file.

    input_path is a single path or a sequence of paths; several inputs are
    merged in the given order, then in-file order, and nothing is
    de-duplicated. The decode budget, the filters, and keep_unanswered apply
    to the merged set as a whole. A path of "-" means stdin (input) or
    stdout (output). With keep_unanswered, requests without a response are
    kept with a status-0 placeholder response instead of being skipped.
    hosts (case-insensitive globs), statuses, and methods subset the written
    entries. An input that cannot be read or parsed raises ValueError and
    nothing is written.
    """
    if max_decoded_mb is None:
        max_decoded_mb = _DEFAULT_MAX_DECODED_MB
    # a lone str is tolerated too: iterating it would yield characters
    inputs = [Path(input_path)] if isinstance(input_path, (str, Path)) else list(input_path)
    if not inputs:
        raise ValueError("No input files given.")
    to_stdout = _is_stdio(output_path)
    seen: set[Path] = set()
    warned: set[Path] = set()
    for candidate in inputs:
        if _is_stdio(candidate):
            continue
        if not to_stdout and _same_source_and_output(candidate, output_path):
            raise ValueError(
                f"Output path ({output_path}) must differ from the input export "
                f"({candidate}) — refusing to overwrite the source export."
            )
        resolved = candidate.resolve()
        if resolved in seen and resolved not in warned:
            warned.add(resolved)
            _warn(
                f"[WARN] Input {candidate} is listed more than once; its entries "
                "are converted once per listing (nothing is de-duplicated)"
            )
        seen.add(resolved)

    entries = []
    skipped_missing = 0
    skipped_error = 0
    unanswered = 0
    filtered = 0
    decode_budget = _DecodeBudget(max_decoded_mb * 1024 * 1024)

    for idx, origin, item in _iter_items(inputs):
        if isinstance(item, _RowError):
            _warn(f"[WARN] Skipping entry {idx}{origin}: {item.reason}")
            skipped_error += 1
            continue
        if not isinstance(item, dict):
            _warn(f"[WARN] Skipping entry {idx}{origin}: not an object")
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
        except (TypeError, ValueError, OverflowError):
            # OverflowError: a non-finite float (JSON Infinity)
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
        if (
            not duration_ms
            and isinstance(req_created_at, (int, float))
            and not isinstance(req_created_at, bool)
        ):
            resp_created_at = resp.get("created_at")
            if isinstance(resp_created_at, (int, float)) and not isinstance(resp_created_at, bool):
                # the coercion drops negative and non-finite deltas
                # (Infinity/NaN timestamps), which are not valid JSON
                duration_ms = _coerce_duration_ms(resp_created_at - req_created_at)

        entry_id = get_entry_id(item, idx)

        is_unanswered = bool(raw_req) and not raw_resp and keep_unanswered
        if not is_unanswered and (not raw_req or not raw_resp):
            _warn(
                f"[WARN] Skipping entry {idx}{origin} (id={entry_id}): "
                f"missing raw request or response "
                f"(raw_req_present={bool(raw_req)}, raw_resp_present={bool(raw_resp)})"
            )
            skipped_missing += 1
            continue

        try:
            har_req = parse_raw_request(raw_req, host, is_tls, port, path, decode_budget)
            if is_unanswered:
                har_resp = _unanswered_response()
            else:
                # Fallback anchor for cookie Max-Age when the response has no
                # Date header: when Caido recorded the response, else the
                # request. Never the startedDateTime placeholder.
                reference_time = _timestamp_to_datetime(
                    resp.get("created_at")
                ) or _timestamp_to_datetime(req_created_at)
                har_resp = parse_raw_response(raw_resp, decode_budget, reference_time)
        except Exception as e:
            # Never echo the raw request/response line here: it can carry
            # secrets (query-string tokens, session ids). idx + id (+ the
            # input file, when there are several) locate the offending entry
            # without logging captured traffic.
            _warn(f"[WARN] Skipping entry {idx}{origin} (id={entry_id}): {e}")
            skipped_error += 1
            continue

        if not _matches_filters(har_req, har_resp, hosts, statuses, methods):
            filtered += 1
            continue
        if is_unanswered:
            unanswered += 1
            duration_ms = 0

        timings = {"send": 0, "wait": duration_ms, "receive": 0}
        entry: dict[str, Any] = {
            "startedDateTime": started or "1970-01-01T00:00:00Z",
            "time": sum(timings.values()),
            "request": har_req,
            "response": har_resp,
            "cache": {},
            "timings": timings,
        }
        # Custom "_"-prefixed fields (allowed by HAR 1.2) tie the entry back
        # to its Caido row. Only real scalar metadata is copied.
        caido_id = next(
            (item[k] for k in ("id", "uuid", "request_id", "hash") if item.get(k)), None
        )
        if isinstance(caido_id, (str, int)) and not isinstance(caido_id, bool):
            entry["_caido_id"] = caido_id
        source = item.get("source")
        if isinstance(source, str) and source:
            entry["_caido_source"] = source
        entries.append(entry)

    if decode_budget.denied:
        _warn(
            f"[WARN] Cumulative decompressed body data exceeded the "
            f"{max_decoded_mb} MiB cap (--max-decoded); "
            f"{decode_budget.denied} compressed body/bodies were kept as "
            f"wire bytes."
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
    summary = {
        "written": len(entries),
        "skipped_missing": skipped_missing,
        "skipped_error": skipped_error,
        "unanswered": unanswered,
        "filtered": filtered,
    }
    if not entries and total_skipped:
        # A total conversion failure must not destroy a previously good
        # HAR: nothing is written and the CLI reports failure.
        return summary

    _write_har(har, output_path, compact)

    # With the HAR on stdout the run summary moves to stderr so the
    # stream stays valid JSON.
    info = sys.stderr if to_stdout else sys.stdout
    destination = "stdout" if to_stdout else str(output_path)
    print(f"Wrote {len(entries)} entries to {destination}", file=info)
    if len(inputs) > 1:
        print(f"Merged {len(inputs)} input files", file=info)
    if unanswered:
        print(f"Kept {unanswered} unanswered requests with a status-0 response", file=info)
    if filtered:
        print(f"Filtered out {filtered} entries (--host/--status/--method)", file=info)
    if total_skipped:
        print(
            f"Skipped {total_skipped} entries "
            f"(missing raw={skipped_missing}, parse errors={skipped_error})",
            file=info,
        )

    return summary
