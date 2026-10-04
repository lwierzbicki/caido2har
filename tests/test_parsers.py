import base64
import gzip
import json
import os
import sys
import zlib
from datetime import datetime
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from caido2har import (
    __version__,
    decode_caido_raw,
    parse_raw_request,
    parse_raw_response,
    caido_to_har,
    cli,
    _split_head_body,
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

    def test_corrupted_char_rejected_not_silently_decoded(self):
        # Lenient b64decode would silently drop the '!' and decode wrong bytes
        with pytest.raises(ValueError):
            decode_caido_raw("R0VUIC8gSFRUUC8xLjE!NCkhvc3Q6IHgNCg0K")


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

    # urlencoded bodies are parsed into postData.params
    def test_urlencoded_post_params_parsed(self):
        req = parse_raw_request(b64(POST_REQ_BYTES), "api.example.com", True, 443, "/")
        assert req["postData"]["params"] == [
            {"name": "user", "value": "alice"},
            {"name": "pass", "value": "secret"},
        ]

    def test_urlencoded_post_params_blank_value_kept(self):
        raw = (
            b"POST / HTTP/1.1\r\nHost: x\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n\r\n"
            b"flag&a=1"
        )
        req = parse_raw_request(b64(raw), "x", True, 443, "/")
        assert req["postData"]["params"] == [
            {"name": "flag", "value": ""},
            {"name": "a", "value": "1"},
        ]

    def test_non_urlencoded_body_params_empty(self):
        raw = b"POST / HTTP/1.1\r\nHost: x\r\nContent-Type: text/plain\r\n\r\njust text"
        req = parse_raw_request(b64(raw), "x", True, 443, "/")
        assert req["postData"]["params"] == []

    # Bodies with unsupported codings stay wire bytes — no params, no decode
    def test_urlencoded_params_not_parsed_from_unsupported_coding_body(self):
        blob = b"\x2b\x00br-compressed-ish\x00\x01"
        raw = (
            b"POST /api/login HTTP/1.1\r\nHost: x.com\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Content-Encoding: br\r\n\r\n" + blob
        )
        req = parse_raw_request(b64(raw), "x.com", True, 443, "/api/login")
        assert req["postData"]["params"] == []
        assert req["bodySize"] == len(blob)

    # Compressed request bodies decode like responses: params come from
    # the decoded form data, bodySize stays the wire size
    def test_gzip_urlencoded_request_body_decoded_and_params_parsed(self):
        gz = gzip.compress(b"user=alice&pass=secret")
        raw = (
            b"POST /api/login HTTP/1.1\r\nHost: x.com\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Content-Encoding: gzip\r\n\r\n" + gz
        )
        req = parse_raw_request(b64(raw), "x.com", True, 443, "/api/login")
        assert req["postData"]["text"] == "user=alice&pass=secret"
        assert req["postData"]["params"] == [
            {"name": "user", "value": "alice"},
            {"name": "pass", "value": "secret"},
        ]
        assert req["bodySize"] == len(gz)

    def test_urlencoded_params_parsed_with_identity_encoding(self):
        raw = (
            b"POST /api/login HTTP/1.1\r\nHost: x.com\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Content-Encoding: identity\r\n\r\nuser=alice&pass=secret"
        )
        req = parse_raw_request(b64(raw), "x.com", True, 443, "/api/login")
        assert req["postData"]["params"] == [
            {"name": "user", "value": "alice"},
            {"name": "pass", "value": "secret"},
        ]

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

    # Garbage host metadata (numbers, containers) is not str()-ed into
    # the URL — it falls back to the Host header like a missing host
    def test_host_garbage_falls_back_to_host_header(self):
        for bad in (12345, {"evil": True}, ["h"], True):
            req = parse_raw_request(b64(REQ_BYTES), bad, True, 443, "/")
            assert req["url"].startswith("https://example.com/")

    # Error cases
    def test_malformed_base64_raises(self):
        with pytest.raises(ValueError):
            parse_raw_request("!!!bad!!!", "example.com", True, 443, "/")

    def test_method_and_version(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 443, "/")
        assert req["method"] == "GET"
        assert req["httpVersion"] == "HTTP/1.1"

    # Absolute-form / authority-form request lines
    def test_absolute_form_request_line_used_as_is(self):
        raw = b"GET http://example.com/x?a=1 HTTP/1.1\r\nHost: example.com\r\n\r\n"
        req = parse_raw_request(b64(raw), "example.com", True, 443, "/x")
        assert req["url"] == "http://example.com/x?a=1"
        assert {d["name"]: d["value"] for d in req["queryString"]} == {"a": "1"}

    def test_connect_authority_form(self):
        raw = b"CONNECT example.com:8443 HTTP/1.1\r\nHost: example.com:8443\r\n\r\n"
        req = parse_raw_request(b64(raw), "example.com", True, 8443, "/")
        assert req["url"] == "https://example.com:8443/"

    # Authority-form carries the tunnel target host:port — the port in the
    # request line wins over the entry's port metadata
    def test_connect_port_from_request_line_wins(self):
        raw = b"CONNECT internal.host:8443 HTTP/1.1\r\nHost: internal.host:8443\r\n\r\n"
        req = parse_raw_request(b64(raw), "proxy.example.com", False, 8080, "/")
        assert req["url"] == "http://internal.host:8443/"

    def test_connect_without_port_uses_entry_port(self):
        raw = b"CONNECT internal.host HTTP/1.1\r\nHost: internal.host\r\n\r\n"
        req = parse_raw_request(b64(raw), "proxy.example.com", False, 8080, "/")
        assert req["url"] == "http://internal.host:8080/"

    def test_connect_ipv6_authority_port(self):
        raw = b"CONNECT [::1]:8443 HTTP/1.1\r\nHost: [::1]:8443\r\n\r\n"
        req = parse_raw_request(b64(raw), "proxy.example.com", False, 8080, "/")
        assert req["url"] == "http://[::1]:8443/"

    # Host-header port must not produce a double :port in the URL
    def test_host_header_with_port_no_double_port(self):
        raw = b"GET / HTTP/1.1\r\nHost: example.com:8080\r\n\r\n"
        req = parse_raw_request(b64(raw), None, False, 8080, "/")
        assert req["url"] == "http://example.com:8080/"

    def test_host_header_ipv6_brackets_normalized(self):
        raw = b"GET / HTTP/1.1\r\nHost: [::1]:8080\r\n\r\n"
        req = parse_raw_request(b64(raw), None, False, 8080, "/")
        assert req["url"] == "http://[::1]:8080/"

    # IPv6 host field gets bracketed in the URL
    def test_ipv6_host_bracketed_with_port(self):
        req = parse_raw_request(b64(REQ_BYTES), "::1", True, 8443, "/")
        assert req["url"].startswith("https://[::1]:8443/")

    def test_ipv6_host_default_port_no_suffix(self):
        req = parse_raw_request(b64(REQ_BYTES), "::1", False, 80, "/")
        assert req["url"].startswith("http://[::1]/")
        assert "[::1]:" not in req["url"]

    # Defensive port shapes
    def test_port_string_coerced(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, "443", "/")
        assert req["url"].startswith("https://example.com/")
        assert ":443" not in req["url"]

    def test_port_none_gets_scheme_default(self):
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, None, "/")
        assert ":None" not in req["url"]
        assert req["url"].startswith("https://example.com/")

    # Blank query params are kept in queryString
    def test_blank_query_params_kept(self):
        raw = b"GET /x?flag&a=1 HTTP/1.1\r\nHost: x.com\r\n\r\n"
        req = parse_raw_request(b64(raw), "x.com", True, 443, "/x")
        qs = [(d["name"], d["value"]) for d in req["queryString"]]
        assert qs == [("flag", ""), ("a", "1")]

    # obs-fold header continuation joined, not dropped (RFC 7230 §3.2.4)
    def test_obs_fold_header_continuation_joined(self):
        raw = b"GET / HTTP/1.1\r\nHost: x\r\nX-Long: part1\r\n part2\r\n\r\n"
        req = parse_raw_request(b64(raw), "x", True, 443, "/")
        assert {"name": "X-Long", "value": "part1 part2"} in req["headers"]

    # Chunked request bodies are de-chunked
    def test_chunked_request_body_dechunked(self):
        raw = (
            b"POST / HTTP/1.1\r\nHost: x\r\n"
            b"Content-Type: text/plain\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"5\r\nhello\r\n0\r\n\r\n"
        )
        req = parse_raw_request(b64(raw), "x", True, 443, "/")
        assert req["postData"]["text"] == "hello"
        assert req["bodySize"] == 5

    # Body that is not valid chunked framing must stay untouched
    def test_chunked_header_plain_body_untouched(self):
        raw = (
            b"POST / HTTP/1.1\r\nHost: x\r\n"
            b"Content-Type: text/plain\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"hello plain world"
        )
        req = parse_raw_request(b64(raw), "x", True, 443, "/")
        assert req["postData"]["text"] == "hello plain world"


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

    def test_non_utf8_body_base64_encoded(self):
        # HAR 1.2: binary payloads are stored base64 with content.encoding
        body = b"\xff\xfe\x00binary\x01\x02"
        raw = b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n\r\n" + body
        resp = parse_raw_response(b64(raw))
        assert resp["content"]["encoding"] == "base64"
        assert base64.b64decode(resp["content"]["text"]) == body
        assert resp["bodySize"] == len(body)
        assert resp["content"]["size"] == len(body)
        assert resp["content"]["mimeType"] == "application/octet-stream"

    def test_utf8_body_has_no_encoding_field(self):
        resp = parse_raw_response(b64(RESP_BYTES))
        assert "encoding" not in resp["content"]
        assert resp["content"]["text"] == "<html>hello</html>"

    def test_redirect_url_from_location_header(self):
        raw = b"HTTP/1.1 302 Found\r\nLocation: /next\r\nContent-Length: 0\r\n\r\n"
        resp = parse_raw_response(b64(raw))
        assert resp["redirectURL"] == "/next"

    def test_redirect_url_empty_without_location(self):
        resp = parse_raw_response(b64(RESP_BYTES))
        assert resp["redirectURL"] == ""

    def test_chunked_response_body_dechunked(self):
        body = b"Wikipedia in\r\n\r\nchunks."
        raw = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
            b"4\r\nWiki\r\n5\r\npedia\r\nE\r\n in\r\n\r\nchunks.\r\n0\r\n\r\n"
        )
        resp = parse_raw_response(b64(raw))
        assert resp["content"]["text"] == body.decode("utf-8")
        assert resp["bodySize"] == len(body)
        assert resp["content"]["size"] == len(body)

    def test_chunked_trailers_accepted(self):
        raw = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"3\r\nabc\r\n0\r\nX-Trailer: v\r\n\r\n"
        )
        resp = parse_raw_response(b64(raw))
        assert resp["content"]["text"] == "abc"

    # LF-only framing de-chunks like CRLF framing (matches the tool's
    # LF-only message support)
    def test_lf_only_chunked_response_dechunked(self):
        raw = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
            b"5\nhello\n0\n\n"
        )
        resp = parse_raw_response(b64(raw))
        assert resp["content"]["text"] == "hello"
        assert resp["bodySize"] == 5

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
# Response Content-Encoding — gzip / deflate decompression
# ---------------------------------------------------------------------------

class TestResponseDecompression:
    def _resp(self, content_encoding: bytes, body: bytes, headers_extra: bytes = b""):
        raw = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/plain\r\n"
            + headers_extra
            + b"Content-Encoding: " + content_encoding + b"\r\n\r\n"
            + body
        )
        return parse_raw_response(b64(raw))

    def test_gzip_body_decompressed(self):
        body = b"hello compressed world " * 5
        gz = gzip.compress(body)
        resp = self._resp(b"gzip", gz)
        assert resp["content"]["text"] == body.decode("utf-8")
        assert resp["content"]["size"] == len(body)
        assert resp["content"]["compression"] == len(body) - len(gz)
        assert "encoding" not in resp["content"]
        # bodySize stays the wire (compressed) entity size
        assert resp["bodySize"] == len(gz)

    def test_x_gzip_alias_decompressed(self):
        body = b"x-gzip alias body"
        resp = self._resp(b"x-gzip", gzip.compress(body))
        assert resp["content"]["text"] == body.decode("utf-8")

    def test_chunked_then_gzip(self):
        # The combination that breaks naive converters: de-chunk first,
        # then gunzip.
        body = b"hello gzip world " * 10
        gz = gzip.compress(body)
        chunked = b""
        for i in range(0, len(gz), 7):
            piece = gz[i:i + 7]
            chunked += f"{len(piece):x}\r\n".encode() + piece + b"\r\n"
        chunked += b"0\r\n\r\n"
        raw = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
            b"Transfer-Encoding: chunked\r\nContent-Encoding: gzip\r\n\r\n"
            + chunked
        )
        resp = parse_raw_response(b64(raw))
        assert resp["content"]["text"] == body.decode("utf-8")
        assert resp["bodySize"] == len(gz)
        assert resp["content"]["size"] == len(body)

    def test_deflate_zlib_stream(self):
        body = b"zlib wrapped deflate body"
        resp = self._resp(b"deflate", zlib.compress(body))
        assert resp["content"]["text"] == body.decode("utf-8")
        assert resp["content"]["size"] == len(body)

    def test_deflate_raw_stream(self):
        # Servers commonly send raw deflate (no zlib wrapper) despite the spec
        body = b"raw deflate body " * 3
        co = zlib.compressobj(wbits=-15)
        raw_deflate = co.compress(body) + co.flush()
        resp = self._resp(b"deflate", raw_deflate)
        assert resp["content"]["text"] == body.decode("utf-8")

    def test_double_gzip_chain(self):
        body = b"nested gzip payload"
        twice = gzip.compress(gzip.compress(body))
        resp = self._resp(b"gzip, gzip", twice)
        assert resp["content"]["text"] == body.decode("utf-8")

    def test_invalid_gzip_bytes_kept_untouched(self):
        bogus = b"\x1f\x8bNOTREALLYGZIP" + b"x" * 40
        resp = self._resp(b"gzip", bogus)
        assert resp["content"]["encoding"] == "base64"
        assert base64.b64decode(resp["content"]["text"]) == bogus
        assert "compression" not in resp["content"]
        assert resp["bodySize"] == len(bogus)

    def test_unsupported_coding_brotli_untouched(self):
        blob = b"\xff\xff\xffbrbinaryish\x00\x01"
        resp = self._resp(b"br", blob)
        assert resp["content"]["encoding"] == "base64"
        assert base64.b64decode(resp["content"]["text"]) == blob
        assert "compression" not in resp["content"]

    def test_header_present_but_plain_body_kept(self):
        # If Caido stored decoded bodies while keeping the header, the plain
        # bytes must pass through un-mangled.
        plain = b"plain body, not gzip"
        resp = self._resp(b"gzip", plain)
        assert resp["content"]["text"] == plain.decode("utf-8")
        assert "compression" not in resp["content"]

    def test_gzip_binary_payload_base64_after_decompression(self):
        payload = b"\xff\xfe\x00binary\x01" * 4
        resp = self._resp(b"gzip", gzip.compress(payload))
        assert resp["content"]["encoding"] == "base64"
        assert base64.b64decode(resp["content"]["text"]) == payload
        assert resp["content"]["size"] == len(payload)

    # Decompression-bomb guard: decoding beyond the cap keeps the wire bytes
    def test_gzip_bomb_over_cap_kept_untouched(self, monkeypatch):
        monkeypatch.setattr("caido2har._MAX_DECODED_SIZE", 1024)
        bomb = gzip.compress(b"\x00" * 100 * 1024)
        resp = self._resp(b"gzip", bomb)
        assert resp["content"]["encoding"] == "base64"
        assert base64.b64decode(resp["content"]["text"]) == bomb
        assert "compression" not in resp["content"]
        assert resp["content"]["size"] == len(bomb)
        assert resp["bodySize"] == len(bomb)

    def test_deflate_bomb_over_cap_kept_untouched(self, monkeypatch):
        monkeypatch.setattr("caido2har._MAX_DECODED_SIZE", 1024)
        bomb = zlib.compress(b"\x00" * 100 * 1024)
        resp = self._resp(b"deflate", bomb)
        assert base64.b64decode(resp["content"]["text"]) == bomb
        assert "compression" not in resp["content"]
        assert resp["content"]["size"] == len(bomb)

    def test_body_under_cap_still_decompresses(self, monkeypatch):
        monkeypatch.setattr("caido2har._MAX_DECODED_SIZE", 1024)
        body = b"y" * 512
        resp = self._resp(b"gzip", gzip.compress(body))
        assert resp["content"]["text"] == body.decode("utf-8")
        assert resp["content"]["size"] == 512

    # Pin: the cap refactor must not make truncated streams partially decode
    def test_truncated_gzip_still_kept_untouched(self):
        truncated = gzip.compress(b"full payload here")[:-4]
        resp = self._resp(b"gzip", truncated)
        assert base64.b64decode(resp["content"]["text"]) == truncated
        assert "compression" not in resp["content"]

    def test_truncated_deflate_still_kept_untouched(self):
        truncated = zlib.compress(b"full payload here")[:-4]
        resp = self._resp(b"deflate", truncated)
        assert base64.b64decode(resp["content"]["text"]) == truncated
        assert "compression" not in resp["content"]

    # A gzip stream that decodes to fewer bytes than its wire size (tiny
    # incompressible payloads) must not report negative "bytes saved"
    def test_incompressible_gzip_no_negative_compression(self):
        body = b"ab"
        gz = gzip.compress(body)
        resp = self._resp(b"gzip", gz)
        assert "compression" not in resp["content"]
        assert resp["content"]["size"] == len(body)
        assert resp["content"]["text"] == "ab"
        assert resp["bodySize"] == len(gz)

    # Streams with trailing garbage are kept as wire bytes, never
    # silently truncated to a clean prefix
    def test_gzip_trailing_garbage_kept_untouched(self):
        blob = gzip.compress(b"real payload") + b"TRAILING"
        resp = self._resp(b"gzip", blob)
        assert base64.b64decode(resp["content"]["text"]) == blob
        assert "compression" not in resp["content"]

    def test_deflate_trailing_garbage_kept_untouched(self):
        blob = zlib.compress(b"real payload") + b"TRAILING"
        resp = self._resp(b"deflate", blob)
        assert base64.b64decode(resp["content"]["text"]) == blob
        assert "compression" not in resp["content"]

    # Concatenated gzip members (a multi-member gzip file) decode in
    # sequence
    def test_gzip_multi_member_decompressed(self):
        blob = gzip.compress(b"member-one ") + gzip.compress(b"member-two")
        resp = self._resp(b"gzip", blob)
        assert resp["content"]["text"] == "member-one member-two"


# ---------------------------------------------------------------------------
# headersSize — computed from raw message bytes (head section + boundary)
# ---------------------------------------------------------------------------

class TestHeadersSize:
    def test_request_headers_size(self):
        # head section (request line + headers, no trailing CRLF) + CRLFCRLF
        head = REQ_BYTES.split(b"\r\n\r\n", 1)[0]
        req = parse_raw_request(b64(REQ_BYTES), "example.com", True, 443, "/")
        assert req["headersSize"] == len(head) + 4

    def test_response_headers_size(self):
        head = RESP_BYTES.split(b"\r\n\r\n", 1)[0]
        resp = parse_raw_response(b64(RESP_BYTES))
        assert resp["headersSize"] == len(head) + 4

    def test_no_boundary_all_head(self):
        raw = b"GET / HTTP/1.1\r\nHost: x"
        req = parse_raw_request(b64(raw), "x", True, 443, "/")
        assert req["headersSize"] == len(raw)
        assert req["bodySize"] == 0

    def test_lf_boundary_shorter(self):
        raw = b"GET / HTTP/1.1\nHost: x\n\nbody"
        req = parse_raw_request(b64(raw), "x", True, 443, "/")
        assert req["headersSize"] == len(b"GET / HTTP/1.1\nHost: x") + 2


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

    def _run(self, tmp_path, entries, **kwargs):
        inp = tmp_path / "in.json"
        out = tmp_path / "out.har"
        inp.write_text(json.dumps(entries))
        caido_to_har(inp, out, **kwargs)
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
        inp = tmp_path / "in.json"
        out = tmp_path / "out.har"
        inp.write_text(json.dumps([self._entry(raw="")]))
        summary = caido_to_har(inp, out)
        assert summary == {"written": 0, "skipped_missing": 1, "skipped_error": 0}
        # nothing converted -> nothing written (no empty HAR on disk)
        assert not out.exists()
        assert "WARN" in capsys.readouterr().err

    def test_missing_response_raw_skipped(self, tmp_path, capsys):
        inp = tmp_path / "in.json"
        out = tmp_path / "out.har"
        inp.write_text(json.dumps([self._entry(response={})]))
        summary = caido_to_har(inp, out)
        assert summary["written"] == 0
        assert not out.exists()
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

    # --- one malformed entry must never crash the whole conversion ---

    def test_non_dict_response_skipped_not_crash(self, tmp_path):
        # truthy garbage in `response` used to raise AttributeError mid-run
        for bad in ("not a dict", 123, [{"raw": "x"}], True):
            inp = tmp_path / "in.json"
            out = tmp_path / "out.har"
            inp.write_text(json.dumps([self._entry(response=bad)]))
            summary = caido_to_har(inp, out)
            assert summary["written"] == 0
            assert not out.exists()

    def test_out_of_range_created_at_falls_back_to_epoch(self, tmp_path):
        # microseconds / year > 9999 / huge ints used to raise ValueError
        for bad in (1755348935446123, 99999999999999999999, -99999999999999999999):
            har = self._run(tmp_path, [self._entry(created_at=bad)])
            entry = har["log"]["entries"][0]
            assert entry["startedDateTime"] == "1970-01-01T00:00:00Z"
            assert entry["response"]["status"] == 200

    def test_non_finite_created_at_falls_back_to_epoch(self, tmp_path):
        # json.load() accepts NaN/Infinity literals in exports
        for bad in (float("nan"), float("inf"), float("-inf")):
            har = self._run(tmp_path, [self._entry(created_at=bad)])
            assert har["log"]["entries"][0]["startedDateTime"] == "1970-01-01T00:00:00Z"

    def test_non_numeric_duration_ignored_not_crash(self, tmp_path):
        # "fast" etc. used to raise TypeError in sum(timings.values())
        for bad in ("fast", float("nan"), float("inf"), True, [50], {"ms": 50}):
            e = self._entry()
            e["response"]["duration"] = bad
            har = self._run(tmp_path, [e])
            entry = har["log"]["entries"][0]
            assert entry["timings"]["wait"] == 0
            assert entry["time"] == 0

    def test_non_numeric_time_fields_ignored(self, tmp_path):
        e = self._entry()
        e["response"]["time"] = "yesterday"
        har = self._run(tmp_path, [e])
        assert har["log"]["entries"][0]["timings"]["wait"] == 0

    def test_numeric_string_duration_coerced(self, tmp_path):
        e = self._entry()
        e["response"]["duration"] = "123"
        har = self._run(tmp_path, [e])
        assert har["log"]["entries"][0]["timings"]["wait"] == 123

    def test_negative_duration_falls_back_to_created_at_delta(self, tmp_path):
        e = self._entry()
        e["created_at"] = 1755348935446
        e["response"]["created_at"] = 1755348935578
        e["response"]["duration"] = -999
        har = self._run(tmp_path, [e])
        assert har["log"]["entries"][0]["timings"]["wait"] == 132

    # startedDateTime is a required HAR field: garbage strings, bools, and
    # non-scalars must fall back to the epoch default, never leak through
    def test_garbage_string_created_at_falls_back_to_epoch(self, tmp_path):
        for bad in ("yesterday", "0", "not a date", "  "):
            har = self._run(tmp_path, [self._entry(created_at=bad)])
            assert har["log"]["entries"][0]["startedDateTime"] == "1970-01-01T00:00:00Z"

    def test_bool_created_at_falls_back_to_epoch(self, tmp_path):
        # bool is an int subclass; True used to become 1970-01-01T00:00:01.000Z
        for bad in (True, False):
            har = self._run(tmp_path, [self._entry(created_at=bad)])
            assert har["log"]["entries"][0]["startedDateTime"] == "1970-01-01T00:00:00Z"

    def test_non_scalar_created_at_falls_back_to_epoch(self, tmp_path):
        for bad in ({"epoch": 123}, [1755348935446]):
            har = self._run(tmp_path, [self._entry(created_at=bad)])
            assert har["log"]["entries"][0]["startedDateTime"] == "1970-01-01T00:00:00Z"

    # Valid ISO 8601 strings pass through verbatim (offsets included)
    def test_iso_string_created_at_with_offset_preserved(self, tmp_path):
        har = self._run(tmp_path, [self._entry(created_at="2024-06-01T12:00:00+05:00")])
        assert har["log"]["entries"][0]["startedDateTime"] == "2024-06-01T12:00:00+05:00"

    def test_iso_date_only_string_preserved(self, tmp_path):
        har = self._run(tmp_path, [self._entry(created_at="2024-06-01")])
        assert har["log"]["entries"][0]["startedDateTime"] == "2024-06-01"

    # RFC 3339 requires an uppercase Z; lowercase 'z' is normalized
    def test_lowercase_z_suffix_normalized(self, tmp_path):
        har = self._run(tmp_path, [self._entry(created_at="2024-06-01T12:00:00z")])
        assert har["log"]["entries"][0]["startedDateTime"] == "2024-06-01T12:00:00Z"

    # Epoch seconds/milliseconds serialized as strings are coerced,
    # not silently dropped to the epoch default
    def test_numeric_string_created_at_ms_coerced(self, tmp_path):
        har = self._run(tmp_path, [self._entry(created_at="1755348935446")])
        assert har["log"]["entries"][0]["startedDateTime"] == "2025-08-16T12:55:35.446Z"

    def test_numeric_string_created_at_seconds_coerced(self, tmp_path):
        har = self._run(tmp_path, [self._entry(created_at="1755348935")])
        assert har["log"]["entries"][0]["startedDateTime"] == "2025-08-16T12:55:35.000Z"

    def test_short_numeric_string_created_at_still_epoch(self, tmp_path):
        # "0"/"123" are not epoch-shaped timestamps — they stay garbage
        for bad in ("0", "123", "2026"):
            har = self._run(tmp_path, [self._entry(created_at=bad)])
            assert har["log"]["entries"][0]["startedDateTime"] == "1970-01-01T00:00:00Z"

    # is_tls string forms coerce like booleans, not like bare truthiness
    def test_is_tls_false_string_coerced_to_http(self, tmp_path):
        e = self._entry(is_tls="false", port=80)
        har = self._run(tmp_path, [e])
        assert har["log"]["entries"][0]["request"]["url"].startswith("http://example.com/")

    def test_is_tls_true_string_still_https(self, tmp_path):
        har = self._run(tmp_path, [self._entry(is_tls="true")])
        assert har["log"]["entries"][0]["request"]["url"].startswith("https://example.com/")

    def test_is_tls_empty_string_coerced_to_http(self, tmp_path):
        e = self._entry(is_tls="", port=80)
        har = self._run(tmp_path, [e])
        assert har["log"]["entries"][0]["request"]["url"].startswith("http://")

    # Non-bool is_tls garbage must not flip the scheme via bare
    # truthiness — it defaults to TLS so scheme/port stay consistent
    def test_is_tls_garbage_defaults_to_tls(self, tmp_path):
        for bad in (None, [], {}, {"x": 1}):
            e = self._entry(is_tls=bad)
            har = self._run(tmp_path, [e])
            assert har["log"]["entries"][0]["request"]["url"].startswith("https://example.com/")

    def test_is_tls_zero_int_is_http(self, tmp_path):
        e = self._entry(is_tls=0, port=80)
        har = self._run(tmp_path, [e])
        assert har["log"]["entries"][0]["request"]["url"].startswith("http://example.com/")

    def test_connect_port_from_request_line_wins_end_to_end(self, tmp_path):
        raw = b"CONNECT internal.host:8443 HTTP/1.1\r\nHost: internal.host:8443\r\n\r\n"
        e = self._entry(raw=b64(raw), host="proxy.example.com", port=8080, is_tls=False)
        har = self._run(tmp_path, [e])
        assert har["log"]["entries"][0]["request"]["url"] == "http://internal.host:8443/"

    # Cumulative decode budget: per-body caps alone let many small bombs
    # accumulate in memory; a run-total cap keeps later bodies as wire bytes
    def _gzip_response_entry(self, idx, body_len=600 * 1024):
        gz = gzip.compress(b"A" * body_len)
        e = self._entry(id=f"gz-{idx}")
        e["response"]["raw"] = b64(b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n" + gz)
        return e

    def test_cumulative_decode_budget_leaves_later_bodies_untouched(self, tmp_path, capsys):
        entries = [self._gzip_response_entry(i) for i in range(3)]
        har = self._run(tmp_path, entries, max_decoded_mb=1)
        contents = [e["response"]["content"] for e in har["log"]["entries"]]
        # first body decompresses within the 1 MiB run budget
        assert contents[0]["text"] == "A" * (600 * 1024)
        assert contents[0]["compression"] > 0
        assert "encoding" not in contents[0]
        # bodies beyond the budget keep their wire bytes
        wire = gzip.compress(b"A" * (600 * 1024))
        for c in contents[1:]:
            assert "compression" not in c
            assert c["encoding"] == "base64"
            assert base64.b64decode(c["text"]) == wire
            assert c["size"] == len(wire)
        err = capsys.readouterr().err
        assert "WARN" in err and "--max-decoded" in err

    # Refuse to write the HAR over the input export — the source is evidence
    def test_same_input_output_path_rejected(self, tmp_path):
        inp = tmp_path / "in.json"
        inp.write_text(json.dumps([self._entry()]))
        with pytest.raises(ValueError, match="must differ"):
            caido_to_har(inp, inp)
        # the source export is left untouched
        assert "raw" in json.loads(inp.read_text())[0]

    # A hardlinked output names the same inode as the source export —
    # writing through it would destroy the source
    def test_hardlink_output_rejected(self, tmp_path):
        inp = tmp_path / "in.json"
        inp.write_text(json.dumps([self._entry()]))
        linked = tmp_path / "out.har"
        os.link(inp, linked)
        with pytest.raises(ValueError, match="must differ"):
            caido_to_har(inp, linked)
        # the source export (and its hardlink) are left untouched
        assert "raw" in json.loads(inp.read_text())[0]
        assert "raw" in json.loads(linked.read_text())[0]

    # A run that converts nothing must leave any previous HAR alone
    def test_all_skipped_leaves_existing_output_intact(self, tmp_path):
        inp = tmp_path / "in.json"
        out = tmp_path / "out.har"
        out.write_text('{"previous": true}')
        inp.write_text(json.dumps([self._entry(raw="")]))
        summary = caido_to_har(inp, out)
        assert summary["written"] == 0
        assert out.read_text() == '{"previous": true}'

    # The write is atomic: no .tmp sibling survives a successful run
    def test_no_temp_file_left_behind(self, tmp_path):
        self._run(tmp_path, [self._entry()])
        assert (tmp_path / "out.har").exists()
        assert not (tmp_path / "out.har.tmp").exists()

    # UTF-8 BOM prefixed exports convert instead of failing JSON parse
    def test_bom_input_converted(self, tmp_path):
        inp = tmp_path / "in.json"
        inp.write_bytes(b"\xef\xbb\xbf" + json.dumps([self._entry()]).encode())
        out = tmp_path / "out.har"
        caido_to_har(inp, out)
        har = json.loads(out.read_text())
        assert len(har["log"]["entries"]) == 1

    # Fixture-based round-trip
    def test_fixture_round_trip(self, tmp_path):
        inp = FIXTURES / "sample_caido_export.json"
        expected = json.loads((FIXTURES / "sample.har").read_text())
        out = tmp_path / "out.har"
        caido_to_har(inp, out)
        actual = json.loads(out.read_text())
        assert actual == expected


# ---------------------------------------------------------------------------
# Official Caido export fixture (downloaded from Caido documentation:
# https://docs.caido.io/guides/exports_requests)
#
# Real exports differ from the synthetic fixture: created_at is epoch-ms int,
# id is int, and response carries status_code/created_at instead of duration.
# ---------------------------------------------------------------------------

REQUIRED_ENTRY_KEYS = {"startedDateTime", "time", "request", "response", "cache", "timings"}
REQUIRED_REQUEST_KEYS = {"method", "url", "httpVersion", "cookies", "headers", "queryString", "headersSize", "bodySize"}
REQUIRED_RESPONSE_KEYS = {"status", "statusText", "httpVersion", "cookies", "headers", "content", "redirectURL", "headersSize", "bodySize"}


class TestOfficialCaidoExport:
    def _convert(self, tmp_path):
        inp = FIXTURES / "caido_official_export.json"
        out = tmp_path / "out.har"
        caido_to_har(inp, out)
        return json.loads(out.read_text())

    def test_all_entries_converted(self, tmp_path):
        har = self._convert(tmp_path)
        assert len(har["log"]["entries"]) == 3

    def test_started_datetime_iso8601_from_epoch_ms(self, tmp_path):
        # created_at 1755348935446 is epoch milliseconds; HAR requires ISO 8601
        har = self._convert(tmp_path)
        assert har["log"]["entries"][0]["startedDateTime"] == "2025-08-16T12:55:35.446Z"

    def test_all_started_datetimes_iso_strings(self, tmp_path):
        har = self._convert(tmp_path)
        for entry in har["log"]["entries"]:
            assert isinstance(entry["startedDateTime"], str)
            datetime.fromisoformat(entry["startedDateTime"].replace("Z", "+00:00"))

    def test_timings_wait_from_created_at_delta(self, tmp_path):
        # Real exports have no response.duration; wait should come from
        # response.created_at - request created_at (epoch ms delta).
        har = self._convert(tmp_path)
        waits = [e["timings"]["wait"] for e in har["log"]["entries"]]
        assert waits == [132, 138, 305]
        assert all(e["time"] == e["timings"]["wait"] for e in har["log"]["entries"])

    def test_entry_struct_har_12_required_fields(self, tmp_path):
        har = self._convert(tmp_path)
        for entry in har["log"]["entries"]:
            assert REQUIRED_ENTRY_KEYS <= set(entry)
            assert REQUIRED_REQUEST_KEYS <= set(entry["request"])
            assert REQUIRED_RESPONSE_KEYS <= set(entry["response"])
            assert {"size", "mimeType", "text"} <= set(entry["response"]["content"])

    def test_urls_methods_statuses(self, tmp_path):
        har = self._convert(tmp_path)
        entries = har["log"]["entries"]
        assert entries[0]["request"]["url"] == "https://www.example.com/"
        assert entries[1]["request"]["url"] == "https://www.example.com/favicon.ico"
        assert entries[2]["request"]["url"] == "https://www.example.com/path"
        assert [e["request"]["method"] for e in entries] == ["GET", "GET", "GET"]
        assert [e["response"]["status"] for e in entries] == [200, 404, 404]
        assert entries[0]["response"]["statusText"] == "OK"
        assert entries[1]["response"]["statusText"] == "Not Found"

    def test_header_parsing_from_real_raw(self, tmp_path):
        har = self._convert(tmp_path)
        req_headers = {h["name"].lower(): h["value"] for h in har["log"]["entries"][0]["request"]["headers"]}
        assert req_headers["host"] == "www.example.com"
        assert "user-agent" in req_headers
        resp_headers = {h["name"].lower(): h["value"] for h in har["log"]["entries"][0]["response"]["headers"]}
        assert resp_headers["content-type"] == "text/html"
        assert har["log"]["entries"][0]["response"]["content"]["mimeType"] == "text/html"


# ---------------------------------------------------------------------------
# _split_head_body — first boundary wins regardless of separator form
# ---------------------------------------------------------------------------

class TestSplitHeadBody:
    def test_lf_headers_crlf_in_body_first_boundary_wins(self):
        data = b"GET / HTTP/1.1\nHost: x\n\nBODY\r\n\r\nMORE"
        head, body, sep_len = _split_head_body(data)
        assert head == b"GET / HTTP/1.1\nHost: x"
        assert body == b"BODY\r\n\r\nMORE"
        assert sep_len == 2

    def test_crlf_headers_still_split_at_crlf_crlf(self):
        data = b"GET / HTTP/1.1\r\nHost: x\r\n\r\nBODY\n\nMORE"
        head, body, sep_len = _split_head_body(data)
        assert head == b"GET / HTTP/1.1\r\nHost: x"
        assert body == b"BODY\n\nMORE"
        assert sep_len == 4

    def test_no_boundary_all_head(self):
        assert _split_head_body(b"GET / HTTP/1.1\r\nHost: x") == (
            b"GET / HTTP/1.1\r\nHost: x",
            b"",
            0,
        )


# ---------------------------------------------------------------------------
# Input robustness — wrapped roots, malformed input, non-object entries
# ---------------------------------------------------------------------------

class TestInputRobustness:
    def _entry(self):
        return {
            "id": "r1",
            "host": "example.com",
            "path": "/",
            "port": 443,
            "is_tls": True,
            "created_at": "2024-01-01T00:00:00Z",
            "raw": b64(REQ_BYTES),
            "response": {"raw": b64(RESP_BYTES)},
        }

    def _run(self, tmp_path, payload):
        inp = tmp_path / "in.json"
        out = tmp_path / "out.har"
        inp.write_text(payload if isinstance(payload, str) else json.dumps(payload))
        caido_to_har(inp, out)
        return json.loads(out.read_text())

    def test_graphql_style_root_unwrapped(self, tmp_path):
        har = self._run(tmp_path, {"data": {"requests": {"nodes": [self._entry()]}}})
        assert len(har["log"]["entries"]) == 1

    def test_data_wrapper_root_unwrapped(self, tmp_path):
        har = self._run(tmp_path, {"data": [self._entry()]})
        assert len(har["log"]["entries"]) == 1

    def test_non_list_root_raises_clean_error(self, tmp_path):
        with pytest.raises(ValueError, match="not a Caido export"):
            self._run(tmp_path, {"foo": "bar"})

    def test_scalar_root_raises_clean_error(self, tmp_path):
        with pytest.raises(ValueError, match="not a Caido export"):
            self._run(tmp_path, '"just a string"')

    def test_invalid_json_raises_clean_error(self, tmp_path):
        with pytest.raises(ValueError, match="not valid JSON"):
            self._run(tmp_path, "this is not json")

    def test_non_object_entries_skipped(self, tmp_path, capsys):
        har = self._run(tmp_path, [self._entry(), "garbage", 42])
        assert len(har["log"]["entries"]) == 1
        assert "WARN" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# CLI — exit codes (--strict) and clean error surface
# ---------------------------------------------------------------------------

class TestCli:
    def test_version_flag(self):
        result = CliRunner().invoke(cli, ["--version"])
        assert result.exit_code == 0
        assert __version__ in result.output

    def _write_input(self, tmp_path, entries):
        inp = tmp_path / "in.json"
        inp.write_text(json.dumps(entries))
        return inp

    def _entries_with_one_bad(self):
        good = {
            "id": "g1",
            "host": "example.com",
            "path": "/",
            "port": 443,
            "is_tls": True,
            "created_at": "2024-01-01T00:00:00Z",
            "raw": b64(REQ_BYTES),
            "response": {"raw": b64(RESP_BYTES)},
        }
        bad = dict(good, id="b1", raw="!!!not-base64!!!")
        return [good, bad]

    def test_strict_flag_exit_three_when_skipped(self, tmp_path):
        inp = self._write_input(tmp_path, self._entries_with_one_bad())
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(tmp_path / "out.har"), "--strict"]
        )
        # exit 3, distinct from click's usage-error exit 2
        assert result.exit_code == 3

    def test_default_exit_zero_when_skipped(self, tmp_path):
        inp = self._write_input(tmp_path, self._entries_with_one_bad())
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")]
        )
        assert result.exit_code == 0
        assert "Skipped 1" in result.output

    def test_strict_flag_zero_exit_when_all_converted(self, tmp_path):
        entries = self._entries_with_one_bad()[:1]
        inp = self._write_input(tmp_path, entries)
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(tmp_path / "out.har"), "--strict"]
        )
        assert result.exit_code == 0

    def test_non_array_input_clean_cli_error(self, tmp_path):
        inp = tmp_path / "in.json"
        inp.write_text('{"foo": "bar"}')
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")]
        )
        assert result.exit_code == 1
        assert "Error" in result.output
        assert "not a Caido export" in result.output

    def test_invalid_json_input_clean_cli_error(self, tmp_path):
        inp = tmp_path / "in.json"
        inp.write_text("not json")
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")]
        )
        assert result.exit_code == 1
        assert "not valid JSON" in result.output

    def _all_bad_entries(self):
        good = self._entries_with_one_bad()[0]
        return [dict(good, id="b1", raw="!!!not-base64!!!")]

    # A run that converted nothing is a failure, not a silent success
    def test_all_entries_skipped_exits_nonzero(self, tmp_path):
        inp = self._write_input(tmp_path, self._all_bad_entries())
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")]
        )
        assert result.exit_code == 1
        assert "No entries" in result.output

    def test_all_entries_skipped_strict_exits_three(self, tmp_path):
        # --strict keeps its exit-3 contract even on total failure
        inp = self._write_input(tmp_path, self._all_bad_entries())
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(tmp_path / "out.har"), "--strict"]
        )
        assert result.exit_code == 3

    # Pin the exit-code contract: click usage errors exit 2 (its own
    # convention), distinct from --strict's 3 and invalid input's 1
    def test_usage_error_exits_two(self, tmp_path):
        result = CliRunner().invoke(cli, ["-o", str(tmp_path / "out.har")])
        assert result.exit_code == 2
        assert "Missing option" in result.output

    def test_empty_export_exits_zero(self, tmp_path):
        # an empty array is a valid (empty) export, not an error
        inp = self._write_input(tmp_path, [])
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")]
        )
        assert result.exit_code == 0
        assert "Wrote 0 entries" in result.output

    def test_same_input_output_path_cli_error(self, tmp_path):
        inp = self._write_input(tmp_path, self._entries_with_one_bad()[:1])
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(inp)])
        assert result.exit_code == 1
        assert "must differ" in result.output
        # source export untouched
        assert "raw" in json.loads(inp.read_text())[0]

    # A hardlinked output is the same file as the input (same inode,
    # different path) — the CLI must refuse it too
    def test_hardlink_output_cli_error(self, tmp_path):
        inp = self._write_input(tmp_path, self._entries_with_one_bad()[:1])
        linked = tmp_path / "out.har"
        os.link(inp, linked)
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(linked)])
        assert result.exit_code == 1
        assert "must differ" in result.output
        assert "raw" in json.loads(inp.read_text())[0]

    # A zero-convert run exits 1 and leaves any existing HAR untouched
    def test_all_entries_skipped_leaves_existing_output_intact(self, tmp_path):
        inp = self._write_input(tmp_path, self._all_bad_entries())
        out = tmp_path / "out.har"
        out.write_text('{"previous": true}')
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(out)])
        assert result.exit_code == 1
        assert "No entries" in result.output
        assert "no HAR written" in result.output
        assert out.read_text() == '{"previous": true}'

    def test_max_decoded_zero_keeps_compressed_wire_bytes(self, tmp_path):
        gz = gzip.compress(b"hello compressed world")
        e = self._entries_with_one_bad()[0]
        e["response"]["raw"] = b64(
            b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n" + gz
        )
        inp = self._write_input(tmp_path, [e])
        result = CliRunner().invoke(
            cli,
            ["-i", str(inp), "-o", str(tmp_path / "out.har"), "--max-decoded", "0"],
        )
        assert result.exit_code == 0
        har = json.loads((tmp_path / "out.har").read_text())
        c = har["log"]["entries"][0]["response"]["content"]
        assert c["encoding"] == "base64"
        assert base64.b64decode(c["text"]) == gz
        assert "compression" not in c
