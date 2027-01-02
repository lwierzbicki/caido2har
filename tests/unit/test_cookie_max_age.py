"""Set-Cookie Max-Age folded into the HAR cookie `expires` (#5)."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from caido2har import caido_to_har, parse_raw_response

pytestmark = pytest.mark.unit

DATE = b"Date: Wed, 21 Oct 2015 07:28:00 GMT\r\n"
REQ_MS = 1755348935446  # 2025-08-16T12:55:35.446Z
RESP_MS = 1755348937578  # 2025-08-16T12:55:37.578Z
FAR_FUTURE = "9999-12-31T23:59:59.000Z"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def raw_response(set_cookie: bytes, date: bytes = DATE) -> str:
    return b64(b"HTTP/1.1 200 OK\r\n" + date + b"Set-Cookie: " + set_cookie + b"\r\n\r\n")


def cookie(set_cookie: bytes, date: bytes = DATE, **kwargs: object) -> dict:
    return parse_raw_response(raw_response(set_cookie, date), **kwargs)["cookies"][0]  # type: ignore[arg-type]


def converted_cookie(tmp_path: Path, set_cookie: bytes, **overrides: object) -> dict:
    """Run one entry without a Date header through the full conversion."""
    item: dict[str, object] = {
        "id": 1,
        "host": "h.example",
        "port": 443,
        "is_tls": True,
        "created_at": REQ_MS,
        "raw": b64(b"GET /a HTTP/1.1\r\nHost: h.example\r\n\r\n"),
        "response": {"raw": raw_response(set_cookie, b""), "created_at": RESP_MS},
    }
    item.update(overrides)
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps([item]))
    out = tmp_path / "out.har"
    caido_to_har(inp, out)
    return json.loads(out.read_text())["log"]["entries"][0]["response"]["cookies"][0]


class TestMaxAgeRelativeToDate:
    def test_date_plus_max_age(self) -> None:
        assert cookie(b"a=b; Max-Age=3600")["expires"] == "2015-10-21T08:28:00.000Z"

    def test_date_with_numeric_offset_is_normalised_to_utc(self) -> None:
        c = cookie(b"a=b; Max-Age=60", b"Date: Wed, 21 Oct 2015 09:28:00 +0200\r\n")
        assert c["expires"] == "2015-10-21T07:29:00.000Z"

    def test_date_header_name_is_case_insensitive(self) -> None:
        c = cookie(b"a=b; Max-Age=60", b"date: Wed, 21 Oct 2015 07:28:00 GMT\r\n")
        assert c["expires"] == "2015-10-21T07:29:00.000Z"

    def test_date_without_zone_information_is_taken_as_utc(self) -> None:
        c = cookie(b"a=b; Max-Age=60", b"Date: Wed, 21 Oct 2015 07:28:00 -0000\r\n")
        assert c["expires"] == "2015-10-21T07:29:00.000Z"

    def test_date_outside_the_representable_range_is_unusable(self) -> None:
        # normalising to UTC would pass year 9999: treated as no Date at all
        c = cookie(b"a=b; Max-Age=60", b"Date: Fri, 31 Dec 9999 23:59:59 -0200\r\n")
        assert "expires" not in c

    def test_other_attributes_still_parsed(self) -> None:
        c = cookie(b"a=b; Path=/x; Max-Age=60; HttpOnly; SameSite=Lax")
        assert c == {
            "name": "a",
            "value": "b",
            "path": "/x",
            "expires": "2015-10-21T07:29:00.000Z",
            "httpOnly": True,
            "sameSite": "Lax",
        }

    def test_each_cookie_gets_its_own_max_age(self) -> None:
        raw = b64(
            b"HTTP/1.1 200 OK\r\n" + DATE + b"Set-Cookie: a=1; Max-Age=60\r\n"
            b"Set-Cookie: b=2\r\n"
            b"Set-Cookie: c=3; Max-Age=120\r\n\r\n"
        )
        cookies = parse_raw_response(raw)["cookies"]
        assert cookies[0]["expires"] == "2015-10-21T07:29:00.000Z"
        assert "expires" not in cookies[1]
        assert cookies[2]["expires"] == "2015-10-21T07:30:00.000Z"

    def test_last_max_age_wins(self) -> None:
        # RFC 6265 5.3: the last attribute of a given name is the one used
        c = cookie(b"a=b; Max-Age=60; Max-Age=120")
        assert c["expires"] == "2015-10-21T07:30:00.000Z"


class TestMaxAgePrecedence:
    EXPIRES = b"Expires=Fri, 01 Jan 2021 00:00:00 GMT"

    def test_max_age_wins_when_it_comes_after_expires(self) -> None:
        c = cookie(b"a=b; " + self.EXPIRES + b"; Max-Age=60")
        assert c["expires"] == "2015-10-21T07:29:00.000Z"

    def test_max_age_wins_when_it_comes_before_expires(self) -> None:
        c = cookie(b"a=b; Max-Age=60; " + self.EXPIRES)
        assert c["expires"] == "2015-10-21T07:29:00.000Z"

    def test_max_age_wins_over_unparseable_expires(self) -> None:
        c = cookie(b"a=b; Expires=whenever; Max-Age=60")
        assert c["expires"] == "2015-10-21T07:29:00.000Z"


class TestAttributeNameCase:
    @pytest.mark.parametrize("name", [b"Max-Age", b"max-age", b"MAX-AGE", b"mAx-aGe"])
    def test_case_insensitive(self, name: bytes) -> None:
        assert cookie(b"a=b; " + name + b"=60")["expires"] == "2015-10-21T07:29:00.000Z"

    def test_whitespace_around_name_and_value(self) -> None:
        assert cookie(b"a=b;  Max-Age = 60 ")["expires"] == "2015-10-21T07:29:00.000Z"


class TestInvalidMaxAge:
    @pytest.mark.parametrize(
        "value",
        [b"", b"abc", b"1.5", b"+60", b"60s", b"1e3", b"-", b"--5", b"6 0", b"0x10", "٦٠".encode()],
    )
    def test_ignored_without_expires(self, value: bytes) -> None:
        c = cookie(b"a=b; Max-Age=" + value + b"; Path=/")
        assert "expires" not in c
        assert c["path"] == "/"

    @pytest.mark.parametrize("value", [b"abc", b"1.5", b"+60", b""])
    def test_falls_back_to_expires(self, value: bytes) -> None:
        c = cookie(b"a=b; Max-Age=" + value + b"; Expires=Fri, 01 Jan 2021 00:00:00 GMT")
        assert c["expires"] == "2021-01-01T00:00:00.000Z"

    def test_bare_max_age_flag_ignored(self) -> None:
        c = cookie(b"a=b; Max-Age; Expires=Fri, 01 Jan 2021 00:00:00 GMT")
        assert c["expires"] == "2021-01-01T00:00:00.000Z"

    def test_invalid_last_max_age_does_not_discard_earlier_valid_one(self) -> None:
        # an invalid attribute is ignored as if absent (RFC 6265 5.2.2)
        assert cookie(b"a=b; Max-Age=60; Max-Age=abc")["expires"] == "2015-10-21T07:29:00.000Z"


class TestExpiredMaxAge:
    """Zero or negative Max-Age: already expired, pinned to the reference time."""

    @pytest.mark.parametrize("value", [b"0", b"-0", b"-1", b"-3600", b"-" + b"9" * 5000])
    def test_expires_is_the_reference_time(self, value: bytes) -> None:
        assert cookie(b"a=b; Max-Age=" + value)["expires"] == "2015-10-21T07:28:00.000Z"

    def test_expired_max_age_still_beats_expires(self) -> None:
        c = cookie(b"a=b; Max-Age=0; Expires=Fri, 01 Jan 2100 00:00:00 GMT")
        assert c["expires"] == "2015-10-21T07:28:00.000Z"


class TestHugeMaxAge:
    @pytest.mark.parametrize(
        "value",
        [
            b"251979206400",  # one second past year 9999 from the Date above
            b"999999999999",
            b"9" * 20,  # beyond a C long
            b"9" * 400,  # beyond timedelta
            b"9" * 5000,  # beyond Python's int-string conversion limit
        ],
    )
    def test_clamped_to_the_last_representable_second(self, value: bytes) -> None:
        assert cookie(b"a=b; Max-Age=" + value)["expires"] == FAR_FUTURE

    def test_largest_value_that_still_fits_is_exact(self) -> None:
        ref = datetime(2015, 10, 21, 7, 28, tzinfo=UTC)
        last = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
        seconds = int((last - ref).total_seconds())
        assert cookie(f"a=b; Max-Age={seconds}".encode())["expires"] == FAR_FUTURE
        assert (
            cookie(f"a=b; Max-Age={seconds - 1}".encode())["expires"] == "9999-12-31T23:59:58.000Z"
        )

    def test_leading_zeros(self) -> None:
        assert cookie(b"a=b; Max-Age=" + b"0" * 5000 + b"60")["expires"] == (
            "2015-10-21T07:29:00.000Z"
        )


class TestNoUsableDateHeader:
    EXPIRES = b"; Expires=Fri, 01 Jan 2021 00:00:00 GMT"

    @pytest.mark.parametrize("date", [b"", b"Date: whenever\r\n", b"Date: \r\n"])
    def test_no_reference_time_leaves_existing_behaviour(self, date: bytes) -> None:
        assert "expires" not in cookie(b"a=b; Max-Age=60", date)
        c = cookie(b"a=b; Max-Age=60" + self.EXPIRES, date)
        assert c["expires"] == "2021-01-01T00:00:00.000Z"

    def test_explicit_reference_time_is_used(self) -> None:
        ref = datetime(2020, 2, 29, 23, 59, 30, tzinfo=UTC)
        c = cookie(b"a=b; Max-Age=60", b"", reference_time=ref)
        assert c["expires"] == "2020-03-01T00:00:30.000Z"

    def test_reference_time_in_another_zone_is_normalised_to_utc(self) -> None:
        ref = datetime(2020, 3, 1, 1, 59, 30, tzinfo=timezone(timedelta(hours=2)))
        c = cookie(b"a=b; Max-Age=60", b"", reference_time=ref)
        assert c["expires"] == "2020-03-01T00:00:30.000Z"

    def test_naive_reference_time_is_taken_as_utc(self) -> None:
        c = cookie(b"a=b; Max-Age=60", b"", reference_time=datetime(2020, 2, 29, 23, 59, 30))
        assert c["expires"] == "2020-03-01T00:00:30.000Z"

    def test_reference_time_outside_the_representable_range_is_unusable(self) -> None:
        ref = datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=2)))
        assert "expires" not in cookie(b"a=b; Max-Age=60", b"", reference_time=ref)

    def test_date_header_beats_reference_time(self) -> None:
        ref = datetime(2020, 2, 29, 23, 59, 30, tzinfo=UTC)
        assert cookie(b"a=b; Max-Age=60", reference_time=ref)["expires"] == (
            "2015-10-21T07:29:00.000Z"
        )

    def test_unparseable_date_falls_back_to_reference_time(self) -> None:
        ref = datetime(2020, 2, 29, 23, 59, 30, tzinfo=UTC)
        c = cookie(b"a=b; Max-Age=60", b"Date: whenever\r\n", reference_time=ref)
        assert c["expires"] == "2020-03-01T00:00:30.000Z"

    def test_conversion_uses_response_created_at(self, tmp_path: Path) -> None:
        c = converted_cookie(tmp_path, b"a=b; Max-Age=60")
        assert c["expires"] == "2025-08-16T12:56:37.000Z"

    def test_conversion_falls_back_to_request_created_at(self, tmp_path: Path) -> None:
        resp = {"raw": raw_response(b"a=b; Max-Age=60", b"")}
        c = converted_cookie(tmp_path, b"a=b; Max-Age=60", response=resp)
        assert c["expires"] == "2025-08-16T12:56:35.000Z"

    @pytest.mark.parametrize(
        ("created_at", "expected"),
        [
            (1755348937, "2025-08-16T12:56:37.000Z"),  # epoch seconds
            ("1755348937578", "2025-08-16T12:56:37.000Z"),  # digit string
            ("2025-08-16T12:55:37.578Z", "2025-08-16T12:56:37.000Z"),
            ("2025-08-16T14:55:37+02:00", "2025-08-16T12:56:37.000Z"),
            ("2025-08-16T12:55:37", "2025-08-16T12:56:37.000Z"),  # naive: taken as UTC
        ],
    )
    def test_conversion_accepts_every_timestamp_shape(
        self, tmp_path: Path, created_at: object, expected: str
    ) -> None:
        resp = {"raw": raw_response(b"a=b; Max-Age=60", b""), "created_at": created_at}
        c = converted_cookie(tmp_path, b"a=b; Max-Age=60", response=resp, created_at=None)
        assert c["expires"] == expected

    @pytest.mark.parametrize(
        "created_at",
        [None, "garbage", True, [1], float("inf"), float("nan"), 1e30, "9" * 5000, ""],
    )
    def test_conversion_never_invents_a_reference_time(
        self, tmp_path: Path, created_at: object
    ) -> None:
        # no Date header and no usable timestamp: neither the wall clock nor
        # the 1970 startedDateTime placeholder may leak into the cookie
        resp = {"raw": raw_response(b"a=b; Max-Age=60", b""), "created_at": created_at}
        c = converted_cookie(tmp_path, b"a=b; Max-Age=60", response=resp, created_at=created_at)
        assert "expires" not in c

    def test_conversion_prefers_date_header_over_created_at(self, tmp_path: Path) -> None:
        resp = {"raw": raw_response(b"a=b; Max-Age=60"), "created_at": RESP_MS}
        c = converted_cookie(tmp_path, b"a=b; Max-Age=60", response=resp)
        assert c["expires"] == "2015-10-21T07:29:00.000Z"


class TestCookiesWithoutMaxAgeUnchanged:
    def test_expires_only(self) -> None:
        c = cookie(b"a=b; Expires=Fri, 01 Jan 2021 00:00:00 GMT")
        assert c == {"name": "a", "value": "b", "expires": "2021-01-01T00:00:00.000Z"}

    def test_session_cookie_has_no_expires(self) -> None:
        assert cookie(b"a=b; Path=/") == {"name": "a", "value": "b", "path": "/"}

    def test_similarly_named_attribute_is_not_max_age(self) -> None:
        assert "expires" not in cookie(b"a=b; Max-Ages=60; X-Max-Age=60")
