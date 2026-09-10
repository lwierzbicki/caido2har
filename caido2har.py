#!/usr/bin/env python3
import json
import base64
import binascii
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl

import click

__version__ = "0.3"


def decode_caido_raw(raw: str) -> bytes:
    """Base64-decode a Caido raw HTTP payload into bytes."""
    if not raw:
        raise ValueError("Empty raw data")
    compact = "".join(raw.split())
    try:
        data = base64.b64decode(compact)
    except binascii.Error as e:
        raise ValueError(f"Failed to base64-decode raw data: {e}")
    if not data.strip():
        raise ValueError("Decoded raw data is empty")
    return data


def _split_head_body(data: bytes):
    """Split raw HTTP bytes into (header_section_bytes, body_bytes)."""
    for sep in (b"\r\n\r\n", b"\n\n"):
        idx = data.find(sep)
        if idx != -1:
            return data[:idx], data[idx + len(sep):]
    return data, b""


def _first_line(header_section: bytes) -> str:
    sep = b"\r\n" if b"\r\n" in header_section else b"\n"
    return header_section.split(sep, 1)[0].decode("utf-8", errors="replace").strip()


def _parse_header_lines(header_section: bytes) -> list:
    """Return list of {name, value} dicts from the header section (skips the first line)."""
    sep = b"\r\n" if b"\r\n" in header_section else b"\n"
    headers = []
    for line in header_section.split(sep)[1:]:
        line_str = line.decode("utf-8", errors="replace")
        if ":" not in line_str:
            continue
        k, v = line_str.split(":", 1)
        headers.append({"name": k.strip(), "value": v.strip()})
    return headers


def _get_mime_type(headers: list) -> str:
    for h in headers:
        if h["name"].lower() == "content-type":
            return h["value"].split(";")[0].strip()
    return ""


def _parse_request_cookies(headers: list) -> list:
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


def _parse_response_cookies(headers: list) -> list:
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


def parse_raw_request(raw, host, is_tls, port, path):
    data = decode_caido_raw(raw)
    head_bytes, body_bytes = _split_head_body(data)

    fl = _first_line(head_bytes)
    parts = fl.split()
    if len(parts) < 2:
        raise ValueError(f"Unexpected request line format: {fl!r}")

    method = parts[0]
    _path = parts[1]  # includes query string as sent
    http_version = parts[2] if len(parts) >= 3 else "HTTP/1.1"

    headers = _parse_header_lines(head_bytes)

    if not host:
        host = next(
            (h["value"] for h in headers if h["name"].lower() == "host"),
            "localhost",
        )

    scheme = "https" if is_tls else "http"
    # Prefer _path from the request line (carries query string); fall back to
    # Caido's path field or "/" only for wildcard requests (OPTIONS *).
    url_path = _path if _path and _path != "*" else (path or "/")

    if (is_tls and port == 443) or (not is_tls and port == 80):
        url = f"{scheme}://{host}{url_path}"
    else:
        url = f"{scheme}://{host}:{port}{url_path}"

    query = [{"name": k, "value": v} for k, v in parse_qsl(urlsplit(url).query)]
    body_size = len(body_bytes)
    body_text = body_bytes.decode("utf-8", errors="replace") if body_bytes else ""
    mime_type = _get_mime_type(headers)
    cookies = _parse_request_cookies(headers)

    req = {
        "method": method,
        "url": url,
        "httpVersion": http_version,
        "cookies": cookies,
        "headers": headers,
        "queryString": query,
        "headersSize": -1,
        "bodySize": body_size,
    }

    if body_bytes:
        req["postData"] = {
            "mimeType": mime_type,
            "text": body_text,
            "params": [],
        }

    return req


def parse_raw_response(raw):
    data = decode_caido_raw(raw)
    head_bytes, body_bytes = _split_head_body(data)

    fl = _first_line(head_bytes)
    parts = fl.split(" ", 2)
    if len(parts) < 2:
        raise ValueError(f"Unexpected status line format: {fl!r}")

    http_version = parts[0]
    status = int(parts[1])
    status_text = parts[2] if len(parts) > 2 else ""

    headers = _parse_header_lines(head_bytes)
    cookies = _parse_response_cookies(headers)
    mime_type = _get_mime_type(headers)
    body_size = len(body_bytes)
    body_text = body_bytes.decode("utf-8", errors="replace") if body_bytes else ""

    return {
        "status": status,
        "statusText": status_text,
        "httpVersion": http_version,
        "cookies": cookies,
        "headers": headers,
        "content": {
            "size": body_size,
            "mimeType": mime_type,
            "text": body_text,
        },
        "redirectURL": "",
        "headersSize": -1,
        "bodySize": body_size,
    }


def get_entry_id(item, idx):
    return (
        item.get("id")
        or item.get("uuid")
        or item.get("request_id")
        or item.get("hash")
        or f"index-{idx}"
    )


def caido_to_har(input_path: Path, output_path: Path):
    with input_path.open("r", encoding="utf-8") as f:
        caido_data = json.load(f)

    entries = []
    skipped_missing = 0
    skipped_error = 0

    for idx, item in enumerate(caido_data):
        host = item.get("host")
        path = item.get("path") or "/"
        is_tls = item.get("is_tls", True)
        port = item.get("port", 443 if is_tls else 80)
        started = item.get("created_at")

        raw_req = item.get("raw", "")
        resp = item.get("response", {}) or {}
        raw_resp = resp.get("raw") or item.get("response_raw", "")

        # Caido may expose response duration under various field names
        duration_ms = (
            resp.get("duration")
            or resp.get("time")
            or resp.get("time_ms")
            or 0
        )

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
            har_req = parse_raw_request(raw_req, host, is_tls, port, path)
            har_resp = parse_raw_response(raw_resp)
        except Exception as e:
            try:
                raw_bytes = decode_caido_raw(raw_req)
                first_line = raw_bytes.split(b"\n", 1)[0].decode("utf-8", errors="replace")[:120]
            except Exception:
                first_line = "<unavailable>"
            click.echo(
                f"[WARN] Skipping entry {idx} (id={entry_id}): {e} "
                f"| first request line: {first_line!r}",
                err=True,
            )
            skipped_error += 1
            continue

        timings = {"send": 0, "wait": duration_ms, "receive": 0}

        entries.append({
            "startedDateTime": started or "1970-01-01T00:00:00Z",
            "time": sum(timings.values()),
            "request": har_req,
            "response": har_resp,
            "cache": {},
            "timings": timings,
        })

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

    if output_path.parent and not output_path.parent.exists():
        output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as f:
        json.dump(har, f, indent=2)

    click.echo(f"Wrote {len(entries)} entries to {output_path}")
    total_skipped = skipped_missing + skipped_error
    if total_skipped:
        click.echo(
            f"Skipped {total_skipped} entries "
            f"(missing raw={skipped_missing}, parse errors={skipped_error})"
        )


@click.command()
@click.option(
    "-i",
    "--input",
    "input_path",
    type=click.Path(exists=True, dir_okay=False, readable=True, path_type=Path),
    required=True,
    help="Path to Caido JSON export (input).",
)
@click.option(
    "-o",
    "--output",
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    required=True,
    help="Path to HAR file to write (output).",
)
def cli(input_path: Path, output_path: Path):
    """Convert Caido JSON export to HAR file."""
    caido_to_har(input_path, output_path)


if __name__ == "__main__":
    cli()
