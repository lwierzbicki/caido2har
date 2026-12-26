"""Tests for the 0.11 conversion options (core): unanswered requests,
Caido traceability fields, filters, compact output."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from caido2har import caido_to_har

pytestmark = pytest.mark.unit


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def entry(
    host: str = "a.example", method: str = "GET", status: int = 200, **overrides: Any
) -> dict[str, Any]:
    e: dict[str, Any] = {
        "id": 7,
        "host": host,
        "port": 443,
        "is_tls": True,
        "source": "intercept",
        "created_at": 1755348935446,
        "raw": b64(f"{method} /x HTTP/1.1\r\nHost: {host}\r\n\r\n".encode()),
        "response": {"raw": b64(f"HTTP/1.1 {status} X\r\n\r\nbody".encode())},
    }
    e.update(overrides)
    return e


def run(tmp_path: Path, entries: list[Any], **kwargs: Any) -> tuple[dict[str, Any], dict[str, int]]:
    inp = tmp_path / "in.json"
    out = tmp_path / "out.har"
    inp.write_text(json.dumps(entries))
    summary = caido_to_har(inp, out, **kwargs)
    return json.loads(out.read_text()), summary


class TestKeepUnanswered:
    def test_default_still_skips_unanswered(self, tmp_path: Path) -> None:
        har, summary = run(tmp_path, [entry(), entry(response=None)])
        assert len(har["log"]["entries"]) == 1
        assert summary["skipped_missing"] == 1

    def test_kept_with_status_zero_response(self, tmp_path: Path) -> None:
        har, summary = run(tmp_path, [entry(response=None)], keep_unanswered=True)
        e = har["log"]["entries"][0]
        assert e["request"]["url"] == "https://a.example/x"
        assert e["response"]["status"] == 0
        assert e["response"]["headers"] == []
        assert e["response"]["content"]["size"] == 0
        assert e["response"]["bodySize"] == -1
        assert summary == {
            "written": 1,
            "skipped_missing": 0,
            "skipped_error": 0,
            "unanswered": 1,
            "filtered": 0,
        }

    def test_missing_request_still_skipped(self, tmp_path: Path) -> None:
        _, summary = run(tmp_path, [entry(), entry(raw="")], keep_unanswered=True)
        assert summary["skipped_missing"] == 1


class TestCaidoTraceability:
    def test_id_and_source_emitted(self, tmp_path: Path) -> None:
        har, _ = run(tmp_path, [entry()])
        e = har["log"]["entries"][0]
        assert e["_caido_id"] == 7
        assert e["_caido_source"] == "intercept"

    def test_absent_or_garbage_metadata_not_emitted(self, tmp_path: Path) -> None:
        e = entry(source=["x"])
        del e["id"]
        har, _ = run(tmp_path, [e, entry(id={"a": 1}, source=None)])
        for out in har["log"]["entries"]:
            assert "_caido_id" not in out
            assert "_caido_source" not in out


class TestFilters:
    def _entries(self) -> list[dict[str, Any]]:
        return [
            entry("api.example.com", "GET", 200),
            entry("www.example.com", "POST", 404),
            entry("other.test", "GET", 500),
        ]

    def test_host_glob_case_insensitive(self, tmp_path: Path) -> None:
        har, summary = run(tmp_path, self._entries(), hosts=("*.EXAMPLE.com",))
        urls = [e["request"]["url"] for e in har["log"]["entries"]]
        assert urls == ["https://api.example.com/x", "https://www.example.com/x"]
        assert summary["filtered"] == 1
        assert summary["skipped_missing"] == summary["skipped_error"] == 0

    def test_status(self, tmp_path: Path) -> None:
        har, _ = run(tmp_path, self._entries(), statuses=(404, 500))
        assert [e["response"]["status"] for e in har["log"]["entries"]] == [404, 500]

    def test_method_case_insensitive(self, tmp_path: Path) -> None:
        har, _ = run(tmp_path, self._entries(), methods=("post",))
        assert [e["request"]["method"] for e in har["log"]["entries"]] == ["POST"]

    def test_filters_combine_with_and(self, tmp_path: Path) -> None:
        har, _ = run(tmp_path, self._entries(), hosts=("*.example.com",), methods=("GET",))
        assert len(har["log"]["entries"]) == 1

    def test_everything_filtered_writes_empty_har(self, tmp_path: Path) -> None:
        har, summary = run(tmp_path, self._entries(), hosts=("nope",))
        assert har["log"]["entries"] == []
        assert summary["written"] == 0 and summary["filtered"] == 3


class TestCompact:
    def test_compact_output_is_single_line_and_equivalent(self, tmp_path: Path) -> None:
        pretty, _ = run(tmp_path, [entry()])
        pretty_text = (tmp_path / "out.har").read_text()
        compact, _ = run(tmp_path, [entry()], compact=True)
        compact_text = (tmp_path / "out.har").read_text()
        assert compact == pretty
        assert "\n" not in compact_text
        assert len(compact_text) < len(pretty_text)
