import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from caido2har import (
    decode_caido_raw,
    parse_raw_request,
    parse_raw_response,
    caido_to_har,
)

FIXTURES = Path(__file__).parent / "fixtures"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# ---------------------------------------------------------------------------
# Shared raw HTTP messages used across tests
# ---------------------------------------------------------------------------

REQ_BYTES = (
    b"GET /search?q=hello&page=2 HTTP/1.1\r\n"
    b"Host: example.com\r\n"
    b"Cookie: session=abc123; theme=dark\r\n"
    b"Accept: text/html\r\n"
    b"\r\n"
)

RESP_BYTES = (
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: text/html; charset=utf-8\r\n"
    b"Set-Cookie: track=xyz; Path=/; HttpOnly; Secure\r\n"
    b"\r\n"
    b"<html>hello</html>"
)

POST_REQ_BYTES = (
    b"POST /api/login HTTP/1.1\r\n"
    b"Host: api.example.com\r\n"
    b"Content-Type: application/x-www-form-urlencoded\r\n"
    b"\r\n"
    b"user=alice&pass=secret"
)


# ---------------------------------------------------------------------------
# decode_caido_raw
# ---------------------------------------------------------------------------

class TestDecodeCaidoRaw:
    def test_returns_bytes(self):
        result = decode_caido_raw(b64(b"GET / HTTP/1.1\r\nHost: x.com\r\n\r\n"))
        assert isinstance(result, bytes)

    def test_round_trip(self):
        payload = b"GET / HTTP/1.1\r\nHost: x.com\r\n\r\n"
        assert decode_caido_raw(b64(payload)) == payload

    def test_empty_raises(self):
        with pytest.raises(ValueError, match="Empty raw data"):
            decode_caido_raw("")

    def test_malformed_base64_raises(self):
        with pytest.raises(ValueError, match="Failed to base64-decode"):
            decode_caido_raw("!!!not-valid-base64!!!")

    def test_whitespace_in_export_stripped(self):
        raw = b64(b"GET / HTTP/1.1\r\nHost: x.com\r\n\r\n")
        spaced = " ".join(raw[i:i + 4] for i in range(0, len(raw), 4))
        assert decode_caido_raw(spaced) == b"GET / HTTP/1.1\r\nHost: x.com\r\n\r\n"


# ---------------------------------------------------------------------------
# parse_raw_request
# ---------------------------------------------------------------------------

class TestParseRawRequest:
    # URL construction — port/TLS combinations
    def test_tls_default_port_no_port_in_url(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 443, "/")
        assert req["url"].startswith("https://example.com/")
        assert ":443" not in req["url"]

    def test_non_tls_default_port_no_port_in_url(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", False, 80, "/")
        assert req["url"].startswith("http://example.com/")
        assert ":80" not in req["url"]

    def test_tls_non_default_port_in_url(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 8443, "/")
        assert "https://example.com:8443/" in req["url"]

    def test_non_tls_non_default_port_in_url(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", False, 8080, "/")
        assert "http://example.com:8080/" in req["url"]

    # Query string comes from request line _path, not caido path field
    def test_query_string_from_request_line(self):
        # caido path=/search has no query; _path from request line has it
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 443, "/search")
        assert "q=hello" in req["url"]
        assert "page=2" in req["url"]
        qs = {d["name"]: d["value"] for d in req["queryString"]}
        assert qs == {"q": "hello", "page": "2"}

    def test_no_query_string_duplication(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 443, "/search?q=hello&page=2")
        # queryString entries should not be doubled
        names = [d["name"] for d in req["queryString"]]
        assert names.count("q") == 1
        assert names.count("page") == 1

    # Cookies
    def test_request_cookies_parsed(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 443, "/")
        cookies = {c["name"]: c["value"] for c in req["cookies"]}
        assert cookies == {"session": "abc123", "theme": "dark"}

    def test_no_cookies_when_no_cookie_header(self):
        raw = b"GET / HTTP/1.1\r\nHost: x.com\r\n\r\n"
        req = parse_raw_request(b64(raw), "x.com", True, 443, "/")
        assert req["cookies"] == []

    # Body / postData
    def test_get_no_body_no_postdata(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 443, "/")
        assert "postData" not in req
        assert req["bodySize"] == 0

    def test_post_body_present(self):
        req = parse_raw_request(b64(POST_REQ_BYTES), "api.example.com", True, 443, "/")
        assert "postData" in req
        assert req["postData"]["text"] == "user=alice&pass=secret"

    def test_post_mime_type_from_content_type_header(self):
        req = parse_raw_request(b64(POST_REQ_BYTES), "api.example.com", True, 443, "/")
        assert req["postData"]["mimeType"] == "application/x-www-form-urlencoded"

    def test_body_size_is_byte_count_not_char_count(self):
        # "café" is 4 chars but 5 bytes in UTF-8
        body = "café".encode("utf-8")
        assert len(body) == 5
        raw = b"POST / HTTP/1.1\r\nHost: x.com\r\nContent-Type: text/plain\r\n\r\n" + body
        req = parse_raw_request(b64(raw), "x.com", False, 80, "/")
        assert req["bodySize"] == 5

    # Host fallback
    def test_host_from_host_header_when_caido_host_missing(self):
        req = parse_raw_request(b64(REQ_BYTES), None, True, 443, "/")
        assert "example.com" in req["url"]

    # Error cases
    def test_malformed_base64_raises(self):
        with pytest.raises(ValueError):
            parse_raw_request("!!!bad!!!", "example.com", True, 443, "/")

    def test_method_and_version(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 443, "/")
        assert req["method"] == "GET"
        assert req["httpVersion"] == "HTTP/1.1"


# ---------------------------------------------------------------------------
# parse_raw_response
# ---------------------------------------------------------------------------

class TestParseRawResponse:
    def test_status_and_text(self):
        resp = parse_raw_response(b64(RESP_BYTES))
        assert resp["status"] == 200
        assert resp["statusText"] == "OK"
        assert resp["httpVersion"] == "HTTP/1.1"

    def test_mime_type_stripped_of_params(self):
        resp = parse_raw_response(b64(RESP_BYTES))
        # Content-Type is "text/html; charset=utf-8" → mimeType should drop ;charset=
        assert resp["content"]["mimeType"] == "text/html"

    def test_body_text(self):
        resp = parse_raw_response(b64(RESP_BYTES))
        assert resp["content"]["text"] == "<html>hello</html>"

    def test_body_size_is_byte_count(self):
        resp = parse_raw_response(b64(RESP_BYTES))
        assert resp["bodySize"] == len(b"<html>hello</html>")
        assert resp["content"]["size"] == resp["bodySize"]

    def test_set_cookie_name_value(self):
        resp = parse_raw_response(b64(RESP_BYTES))
        c = resp["cookies"][0]
        assert c["name"] == "track"
        assert c["value"] == "xyz"

    def test_set_cookie_attributes(self):
        resp = parse_raw_response(b64(RESP_BYTES))
        c = resp["cookies"][0]
        assert c.get("path") == "/"
        assert c.get("httpOnly") is True
        assert c.get("secure") is True

    def test_no_cookies_when_no_set_cookie(self):
        raw = b"HTTP/1.1 204 No Content\r\n\r\n"
        resp = parse_raw_response(b64(raw))
        assert resp["cookies"] == []

    def test_no_body_response(self):
        raw = b"HTTP/1.1 204 No Content\r\nContent-Type: text/plain\r\n\r\n"
        resp = parse_raw_response(b64(raw))
        assert resp["status"] == 204
        assert resp["bodySize"] == 0
        assert resp["content"]["text"] == ""

    def test_non_utf8_body_replace_path(self):
        # Binary body must not crash; replacement chars are used instead
        body = b"\xff\xfe\x00binary\x01\x02"
        raw = b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n\r\n" + body
        resp = parse_raw_response(b64(raw))
        assert resp["content"]["mimeType"] == "application/octet-stream"
        assert resp["bodySize"] == len(body)
        assert isinstance(resp["content"]["text"], str)

    def test_crlf_body_preserved_as_bytes(self):
        # Body containing \r\n must not lose bytes due to line-joining
        body = b"line1\r\nline2\r\nline3"
        raw = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n" + body
        resp = parse_raw_response(b64(raw))
        assert resp["bodySize"] == len(body)

    def test_malformed_base64_raises(self):
        with pytest.raises(ValueError):
            parse_raw_response("!!!bad!!!")


# ---------------------------------------------------------------------------
# caido_to_har (integration)
# ---------------------------------------------------------------------------

class TestCaidoToHar:
    def _entry(self, **overrides):
        e = {
            "id": "t1",
            "host": "example.com",
            "path": "/search",
            "port": 443,
            "is_tls": True,
            "created_at": "2024-01-01T00:00:00Z",
            "raw": b64(REQ_BYTES),
            "response": {"raw": b64(RESP_BYTES)},
        }
        e.update(overrides)
        return e

    def _run(self, tmp_path, entries):
        inp = tmp_path / "in.json"
        out = tmp_path / "out.har"
        inp.write_text(json.dumps(entries))
        caido_to_har(inp, out)
        return json.loads(out.read_text())

    def test_round_trip_structure(self, tmp_path):
        har = self._run(tmp_path, [self._entry()])
        assert har["log"]["version"] == "1.2"
        assert len(har["log"]["entries"]) == 1

    def test_round_trip_request_fields(self, tmp_path):
        har = self._run(tmp_path, [self._entry()])
        req = har["log"]["entries"][0]["request"]
        assert req["method"] == "GET"
        assert req["url"].startswith("https://example.com")
        assert any(c["name"] == "session" for c in req["cookies"])

    def test_round_trip_response_fields(self, tmp_path):
        har = self._run(tmp_path, [self._entry()])
        resp = har["log"]["entries"][0]["response"]
        assert resp["status"] == 200
        assert resp["content"]["mimeType"] == "text/html"
        assert any(c["name"] == "track" for c in resp["cookies"])

    def test_started_datetime_preserved(self, tmp_path):
        har = self._run(tmp_path, [self._entry()])
        assert har["log"]["entries"][0]["startedDateTime"] == "2024-01-01T00:00:00Z"

    def test_missing_created_at_defaults_to_epoch(self, tmp_path):
        e = self._entry()
        del e["created_at"]
        har = self._run(tmp_path, [e])
        assert har["log"]["entries"][0]["startedDateTime"] == "1970-01-01T00:00:00Z"

    def test_missing_raw_skipped_not_crash(self, tmp_path, capsys):
        har = self._run(tmp_path, [self._entry(raw="")])
        assert har["log"]["entries"] == []
        assert "WARN" in capsys.readouterr().err

    def test_missing_response_raw_skipped(self, tmp_path, capsys):
        har = self._run(tmp_path, [self._entry(response={})])
        assert har["log"]["entries"] == []
        assert "WARN" in capsys.readouterr().err

    def test_malformed_base64_skipped_others_kept(self, tmp_path):
        entries = [
            self._entry(id="good-1"),
            self._entry(id="bad", raw="!!!bad!!!"),
            self._entry(id="good-2"),
        ]
        har = self._run(tmp_path, entries)
        assert len(har["log"]["entries"]) == 2

    def test_fallback_response_raw_key(self, tmp_path):
        e = self._entry()
        e["response_raw"] = e["response"]["raw"]
        e["response"] = {}
        har = self._run(tmp_path, [e])
        assert len(har["log"]["entries"]) == 1

    def test_timing_wait_from_response_duration(self, tmp_path):
        e = self._entry()
        e["response"]["duration"] = 123
        har = self._run(tmp_path, [e])
        entry = har["log"]["entries"][0]
        assert entry["timings"]["wait"] == 123
        assert entry["time"] == 123

    def test_entry_time_is_sum_of_timings(self, tmp_path):
        e = self._entry()
        e["response"]["duration"] = 50
        har = self._run(tmp_path, [e])
        entry = har["log"]["entries"][0]
        assert entry["time"] == sum(entry["timings"].values())

    # Fixture-based round-trip
    def test_fixture_round_trip(self, tmp_path):
        inp = FIXTURES / "sample_caido_export.json"
        expected = json.loads((FIXTURES / "sample.har").read_text())
        out = tmp_path / "out.har"
        caido_to_har(inp, out)
        actual = json.loads(out.read_text())
        assert actual == expected
