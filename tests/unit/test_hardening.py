"""Regression tests for the 0.11 hardening pass (core)."""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

import pytest

from caido2har import caido_to_har, parse_raw_request, parse_raw_response
from caido2har.core import _dechunk_body

pytestmark = pytest.mark.unit


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


REQ = b64(b"GET /a HTTP/1.1\r\nHost: h.example\r\n\r\n")
RESP = b64(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\nhi")


def entry(**overrides: object) -> dict[str, object]:
    e: dict[str, object] = {
        "id": 1,
        "host": "h.example",
        "port": 443,
        "is_tls": True,
        "created_at": 1755348935446,
        "raw": REQ,
        "response": {"raw": RESP, "created_at": 1755348935578},
    }
    e.update(overrides)
    return e


def _strict_loads(text: str) -> dict:
    """json.loads that rejects the non-standard NaN/Infinity literals."""

    def _reject(name: str) -> float:
        raise AssertionError(f"non-standard JSON constant in output: {name}")

    return json.loads(text, parse_constant=_reject)


class TestAtomicWriteTempFile:
    # `-i x.har.tmp -o x.har` used to write the temp file over the input
    # export and then rename it away, destroying the source.
    def test_input_named_like_old_temp_file_survives(self, tmp_path: Path) -> None:
        src = tmp_path / "x.har.tmp"
        src.write_text(json.dumps([entry()]))
        before = src.read_text()
        caido_to_har(src, tmp_path / "x.har")
        assert src.read_text() == before
        assert len(_strict_loads((tmp_path / "x.har").read_text())["log"]["entries"]) == 1

    def test_unrelated_dot_tmp_sibling_untouched(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.json"
        inp.write_text(json.dumps([entry()]))
        bystander = tmp_path / "out.har.tmp"
        bystander.write_text("mine")
        caido_to_har(inp, tmp_path / "out.har")
        assert bystander.read_text() == "mine"

    def test_no_temp_file_left_behind(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.json"
        inp.write_text(json.dumps([entry()]))
        caido_to_har(inp, tmp_path / "out.har")
        assert sorted(p.name for p in tmp_path.iterdir()) == ["in.json", "out.har"]

    @pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
    def test_output_mode_follows_umask(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.json"
        inp.write_text(json.dumps([entry()]))
        old = os.umask(0o027)
        try:
            caido_to_har(inp, tmp_path / "out.har")
        finally:
            os.umask(old)
        assert (tmp_path / "out.har").stat().st_mode & 0o777 == 0o640


class TestMalformedNumbers:
    def _run_raw(self, tmp_path: Path, text: str) -> dict:
        inp = tmp_path / "in.json"
        inp.write_text(text)
        caido_to_har(inp, tmp_path / "out.har")
        return _strict_loads((tmp_path / "out.har").read_text())

    def test_infinite_port_falls_back_to_default(self, tmp_path: Path) -> None:
        text = json.dumps([entry()]).replace('"port": 443', '"port": Infinity')
        har = self._run_raw(tmp_path, text)
        assert har["log"]["entries"][0]["request"]["url"] == "https://h.example/a"

    def test_huge_digit_string_created_at_does_not_abort_run(self, tmp_path: Path) -> None:
        har = self._run_raw(tmp_path, json.dumps([entry(created_at="1" * 5000), entry()]))
        entries = har["log"]["entries"]
        assert len(entries) == 2
        assert entries[0]["startedDateTime"] == "1970-01-01T00:00:00Z"

    def test_infinite_response_created_at_yields_valid_json(self, tmp_path: Path) -> None:
        text = json.dumps([entry(response={"raw": RESP, "created_at": "INF"})]).replace(
            '"INF"', "Infinity"
        )
        har = self._run_raw(tmp_path, text)
        assert har["log"]["entries"][0]["time"] == 0

    def test_huge_int_duration_ignored(self, tmp_path: Path) -> None:
        har = self._run_raw(
            tmp_path, json.dumps([entry(response={"raw": RESP, "duration": 10**400})])
        )
        assert har["log"]["entries"][0]["time"] == 0


class TestDechunkPerformance:
    def test_many_chunks_decode_in_linear_time(self) -> None:
        payload = b"A" * 4096
        body = (b"1000\r\n" + payload + b"\r\n") * (32 * 256) + b"0\r\n\r\n"
        start = time.perf_counter()
        out = _dechunk_body(body)
        elapsed = time.perf_counter() - start
        assert out == payload * (32 * 256)
        # quadratic re-slicing took ~10s here; linear decoding is ~50ms
        assert elapsed < 3


class TestCookieExpires:
    def _cookies(self, set_cookie: bytes) -> list[dict]:
        raw = b64(b"HTTP/1.1 200 OK\r\nSet-Cookie: " + set_cookie + b"\r\n\r\n")
        return parse_raw_response(raw)["cookies"]

    def test_expires_converted_to_iso_8601(self) -> None:
        c = self._cookies(b"a=b; Expires=Wed, 21 Oct 2015 07:28:00 GMT")[0]
        assert c["expires"] == "2015-10-21T07:28:00.000Z"

    def test_legacy_dash_date_converted(self) -> None:
        c = self._cookies(b"a=b; expires=Wed, 21-Oct-2015 07:28:00 GMT")[0]
        assert c["expires"] == "2015-10-21T07:28:00.000Z"

    def test_unparseable_expires_dropped(self) -> None:
        c = self._cookies(b"a=b; Expires=whenever; Path=/")[0]
        assert "expires" not in c
        assert c["path"] == "/"

    def test_samesite_captured(self) -> None:
        c = self._cookies(b"a=b; SameSite=Lax")[0]
        assert c["sameSite"] == "Lax"


class TestNonUtf8HeaderBytes:
    def test_latin1_response_header_value_is_reversible(self) -> None:
        raw = b64(b"HTTP/1.1 200 OK\r\nX-Name: caf\xe9\r\n\r\n")
        value = next(h["value"] for h in parse_raw_response(raw)["headers"])
        assert value == "caf\u00e9"
        assert value.encode("latin-1") == b"caf\xe9"

    def test_utf8_header_value_still_decoded_as_utf8(self) -> None:
        raw = b64("HTTP/1.1 200 OK\r\nX-Name: zażółć\r\n\r\n".encode())
        assert parse_raw_response(raw)["headers"][0]["value"] == "zażółć"

    def test_latin1_reason_phrase(self) -> None:
        raw = b64(b"HTTP/1.1 404 Introuvable \xe9\r\n\r\n")
        assert parse_raw_response(raw)["statusText"] == "Introuvable \u00e9"

    def test_raw_bytes_in_request_target_percent_encoded(self) -> None:
        raw = b64(b"GET /p\xff?q=\xfe HTTP/1.1\r\nHost: h.example\r\n\r\n")
        req = parse_raw_request(raw, "h.example", True, 443, "/")
        assert req["url"] == "https://h.example/p%FF?q=%FE"

    def test_utf8_request_target_unchanged(self) -> None:
        raw = b64("GET /zażółć HTTP/1.1\r\nHost: h.example\r\n\r\n".encode())
        req = parse_raw_request(raw, "h.example", True, 443, "/")
        assert req["url"] == "https://h.example/zażółć"

    def test_non_numeric_status_not_echoed(self) -> None:
        raw = b64(b"HTTP/1.1 SECRETTOKEN OK\r\n\r\n")
        with pytest.raises(ValueError) as exc:
            parse_raw_response(raw)
        assert "SECRETTOKEN" not in str(exc.value)
