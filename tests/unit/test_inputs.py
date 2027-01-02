"""Tests for input handling (core): several input files merged into one HAR,
glob expansion, and Caido CSV exports."""

from __future__ import annotations

import base64
import csv
import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from caido2har import caido_to_har
from caido2har.core import expand_inputs

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent.parent / "fixtures"

# Column order of the official Caido CSV export (docs.caido.io, "Exporting
# Request Data" guide).
CSV_COLUMNS = [
    "id",
    "host",
    "method",
    "path",
    "length",
    "port",
    "raw",
    "is_tls",
    "query",
    "file_extension",
    "source",
    "alteration",
    "edited",
    "parent_id",
    "created_at",
    "response_id",
    "response_status_code",
    "response_raw",
    "response_length",
    "response_alteration",
    "response_edited",
    "response_parent_id",
    "response_created_at",
]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def entry(id_: Any = 1, host: str = "a.example", path: str = "/x", **overrides: Any) -> dict:
    e: dict[str, Any] = {
        "id": id_,
        "host": host,
        "port": 443,
        "is_tls": True,
        "source": "intercept",
        "created_at": 1755348935446,
        "raw": b64(f"GET {path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode()),
        "response": {"raw": b64(b"HTTP/1.1 200 OK\r\n\r\nbody"), "created_at": 1755348935578},
    }
    e.update(overrides)
    return e


def write_json(path: Path, entries: Any) -> Path:
    path.write_text(json.dumps(entries))
    return path


def csv_row(**values: Any) -> dict[str, str]:
    row = {
        "id": "1",
        "host": "a.example",
        "method": "GET",
        "path": "/x",
        "length": "10",
        "port": "443",
        "raw": b64(b"GET /x HTTP/1.1\r\nHost: a.example\r\n\r\n"),
        "is_tls": "true",
        "query": "",
        "file_extension": "",
        "source": "intercept",
        "alteration": "none",
        "edited": "false",
        "parent_id": "",
        "created_at": "1755348935446",
        "response_id": "11",
        "response_status_code": "200",
        "response_raw": b64(b"HTTP/1.1 200 OK\r\n\r\nbody"),
        "response_length": "23",
        "response_alteration": "none",
        "response_edited": "false",
        "response_parent_id": "",
        "response_created_at": "1755348935578",
    }
    row.update({k: str(v) for k, v in values.items()})
    return row


def csv_text(rows: list[dict[str, str]], columns: list[str] | None = None) -> str:
    columns = columns or CSV_COLUMNS
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([row.get(c, "") for c in columns])
    return buf.getvalue()


def write_csv(path: Path, rows: list[dict[str, str]], columns: list[str] | None = None) -> Path:
    path.write_text(csv_text(rows, columns), encoding="utf-8", newline="")
    return path


def read_har(path: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = json.loads(path.read_text())["log"]["entries"]
    return entries


def urls(path: Path) -> list[str]:
    return [e["request"]["url"] for e in read_har(path)]


class TestExpandInputs:
    def test_literal_paths_keep_given_order(self, tmp_path: Path) -> None:
        b = write_json(tmp_path / "b.json", [])
        a = write_json(tmp_path / "a.json", [])
        assert expand_inputs([str(b), str(a)]) == [b, a]

    def test_glob_expands_sorted(self, tmp_path: Path) -> None:
        for name in ("c.json", "a.json", "b.json"):
            write_json(tmp_path / name, [])
        (tmp_path / "notes.txt").write_text("x")
        result = expand_inputs([str(tmp_path / "*.json")])
        assert [p.name for p in result] == ["a.json", "b.json", "c.json"]

    def test_glob_skips_directories(self, tmp_path: Path) -> None:
        write_json(tmp_path / "a.json", [])
        (tmp_path / "dir.json").mkdir()
        assert [p.name for p in expand_inputs([str(tmp_path / "*.json")])] == ["a.json"]

    def test_recursive_glob(self, tmp_path: Path) -> None:
        (tmp_path / "sub").mkdir()
        write_json(tmp_path / "sub" / "deep.json", [])
        write_json(tmp_path / "top.json", [])
        result = expand_inputs([str(tmp_path / "**" / "*.json")])
        assert [p.name for p in result] == ["deep.json", "top.json"]

    def test_glob_matching_nothing_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="matches no files"):
            expand_inputs([str(tmp_path / "*.json")])

    def test_glob_matching_only_directories_is_an_error(self, tmp_path: Path) -> None:
        (tmp_path / "d.json").mkdir()
        with pytest.raises(ValueError, match="matches no files"):
            expand_inputs([str(tmp_path / "*.json")])

    def test_existing_literal_path_with_glob_characters_wins(self, tmp_path: Path) -> None:
        literal = write_json(tmp_path / "export[1].json", [])
        write_json(tmp_path / "export1.json", [])  # what the pattern would match
        assert expand_inputs([str(literal)]) == [literal]

    def test_missing_file_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            expand_inputs([str(tmp_path / "nope.json")])

    def test_directory_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="is a directory"):
            expand_inputs([str(tmp_path)])

    @pytest.mark.skipif(
        not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a non-root POSIX user"
    )
    def test_unreadable_file_is_an_error(self, tmp_path: Path) -> None:
        locked = write_json(tmp_path / "locked.json", [])
        locked.chmod(0)
        try:
            with pytest.raises(ValueError, match="is not readable"):
                expand_inputs([str(locked)])
        finally:
            locked.chmod(0o600)

    def test_stdin_dash_passes_through_in_position(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [])
        assert expand_inputs([str(a), "-"]) == [a, Path("-")]

    def test_stdin_twice_is_an_error(self) -> None:
        with pytest.raises(ValueError, match=r"stdin.*only once"):
            expand_inputs(["-", "-"])

    def test_empty_value_is_an_error(self) -> None:
        with pytest.raises(ValueError, match="empty"):
            expand_inputs([""])

    def test_repeated_file_is_kept(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [])
        assert expand_inputs([str(a), str(tmp_path / "*.json")]) == [a, a]


class TestMultipleInputs:
    def test_merged_in_input_then_file_order(self, tmp_path: Path) -> None:
        # the later-captured file is listed first: order follows the command
        # line, never the timestamps
        late = write_json(
            tmp_path / "late.json",
            [entry(1, path="/l1", created_at=2000000000000), entry(2, path="/l2")],
        )
        early = write_json(
            tmp_path / "early.json", [entry(1, path="/e1", created_at=1000000000000)]
        )
        out = tmp_path / "out.har"
        summary = caido_to_har([late, early], out)
        assert urls(out) == [
            "https://a.example/l1",
            "https://a.example/l2",
            "https://a.example/e1",
        ]
        assert summary["written"] == 3

    def test_single_path_in_a_sequence_matches_plain_path(self, tmp_path: Path) -> None:
        inp = write_json(tmp_path / "in.json", [entry()])
        caido_to_har(inp, tmp_path / "one.har")
        caido_to_har([inp], tmp_path / "seq.har")
        assert (tmp_path / "one.har").read_text() == (tmp_path / "seq.har").read_text()

    def test_lone_string_path_is_one_input(self, tmp_path: Path) -> None:
        inp = write_json(tmp_path / "in.json", [entry()])
        assert caido_to_har(str(inp), tmp_path / "out.har")["written"] == 1  # type: ignore[arg-type]

    def test_no_inputs_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="No input"):
            caido_to_har([], tmp_path / "out.har")

    def test_duplicate_entries_across_files_are_kept(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(5)])
        b = write_json(tmp_path / "b.json", [entry(5)])
        out = tmp_path / "out.har"
        caido_to_har([a, b], out)
        assert [e["_caido_id"] for e in read_har(out)] == [5, 5]

    def test_same_file_twice_converts_twice_with_a_warning(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        a = write_json(tmp_path / "a.json", [entry(5)])
        out = tmp_path / "out.har"
        summary = caido_to_har([a, a], out)
        assert summary["written"] == 2
        err = capsys.readouterr().err
        assert "listed more than once" in err
        assert str(a) in err

    def test_warnings_name_the_input_file(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        a = write_json(tmp_path / "a.json", [entry(1)])
        b = write_json(tmp_path / "b.json", [entry(1), entry("bad", raw="!!!"), "junk"])
        c = write_json(tmp_path / "c.json", [entry(9, response=None)])
        summary = caido_to_har([a, b, c], tmp_path / "out.har")
        err = capsys.readouterr().err
        assert f"Skipping entry 1 of {b} (id=bad)" in err
        assert f"Skipping entry 2 of {b}: not an object" in err
        assert f"Skipping entry 0 of {c} (id=9): missing raw request or response" in err
        assert summary["skipped_error"] == 2
        assert summary["skipped_missing"] == 1
        assert summary["written"] == 2

    def test_single_input_warning_format_is_unchanged(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        a = write_json(tmp_path / "a.json", [entry(1), entry("bad", raw="!!!"), "junk"])
        caido_to_har(a, tmp_path / "out.har")
        err = capsys.readouterr().err
        assert "[WARN] Skipping entry 1 (id=bad): " in err
        assert "[WARN] Skipping entry 2: not an object" in err
        assert " of " not in err

    def test_invalid_file_among_several_aborts_and_names_it(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(1)])
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        out = tmp_path / "out.har"
        with pytest.raises(ValueError, match="not valid JSON") as exc:
            caido_to_har([a, bad], out)
        assert str(bad) in str(exc.value)
        assert not out.exists()

    def test_non_array_file_among_several_aborts_and_names_it(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(1)])
        bad = write_json(tmp_path / "bad.json", {"foo": 1})
        with pytest.raises(ValueError, match="expected a JSON array") as exc:
            caido_to_har([bad, a], tmp_path / "out.har")
        assert str(bad) in str(exc.value)

    def test_single_invalid_file_message_is_unchanged(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        with pytest.raises(ValueError) as exc:
            caido_to_har(bad, tmp_path / "out.har")
        assert str(exc.value).startswith("Input is not valid JSON: ")

    def test_vanished_file_is_a_clean_error(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Failed to read input"):
            caido_to_har(tmp_path / "gone.json", tmp_path / "out.har")

    def test_output_must_differ_from_every_input(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(1)])
        b = write_json(tmp_path / "b.json", [entry(2)])
        before = b.read_text()
        with pytest.raises(ValueError, match="refusing to overwrite"):
            caido_to_har([a, b], b)
        assert b.read_text() == before

    def test_filters_apply_across_the_merged_set(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(1, host="a.example"), entry(2, host="b.test")])
        b = write_json(tmp_path / "b.json", [entry(3, host="c.example"), entry(4, host="d.test")])
        out = tmp_path / "out.har"
        summary = caido_to_har([a, b], out, hosts=["*.example"])
        assert urls(out) == ["https://a.example/x", "https://c.example/x"]
        assert summary["filtered"] == 2

    def test_keep_unanswered_applies_to_every_file(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(1, response=None)])
        b = write_json(tmp_path / "b.json", [entry(2, response=None)])
        summary = caido_to_har([a, b], tmp_path / "out.har", keep_unanswered=True)
        assert summary["unanswered"] == 2
        assert summary["written"] == 2

    def test_decode_budget_is_shared_across_files(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import gzip

        body = b"A" * (700 * 1024)  # two of these exceed a 1 MiB run budget
        resp = b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n" + gzip.compress(body)
        a = write_json(tmp_path / "a.json", [entry(1, response={"raw": b64(resp)})])
        b = write_json(tmp_path / "b.json", [entry(2, response={"raw": b64(resp)})])
        out = tmp_path / "out.har"
        caido_to_har([a, b], out, 1)
        first, second = read_har(out)
        assert first["response"]["content"]["size"] == len(body)
        # the second file's body no longer fits the run-wide budget
        assert second["response"]["content"]["size"] < len(body)
        assert "1 compressed body/bodies were kept" in capsys.readouterr().err

    def test_nothing_written_when_every_entry_of_every_file_fails(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(1, raw="!!!")])
        b = write_json(tmp_path / "b.json", [entry(2, raw="!!!")])
        out = tmp_path / "out.har"
        summary = caido_to_har([a, b], out)
        assert summary["written"] == 0
        assert summary["skipped_error"] == 2
        assert not out.exists()

    def test_file_with_only_bad_entries_does_not_fail_the_run(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(1, raw="!!!")])
        b = write_json(tmp_path / "b.json", [entry(2)])
        out = tmp_path / "out.har"
        summary = caido_to_har([a, b], out)
        assert summary["written"] == 1
        assert out.exists()

    def test_empty_file_among_several_contributes_nothing(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [])
        b = write_json(tmp_path / "b.json", [entry(2)])
        assert caido_to_har([a, b], tmp_path / "out.har")["written"] == 1

    def test_summary_reports_input_count_only_for_several(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        a = write_json(tmp_path / "a.json", [entry(1)])
        b = write_json(tmp_path / "b.json", [entry(2)])
        caido_to_har([a, b], tmp_path / "out.har")
        assert "Merged 2 input files" in capsys.readouterr().out
        caido_to_har(a, tmp_path / "one.har")
        assert "Merged" not in capsys.readouterr().out

    def test_stdin_combines_with_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        a = write_json(tmp_path / "a.json", [entry(1, path="/file")])
        stdin = io.TextIOWrapper(
            io.BytesIO(json.dumps([entry(2, path="/stdin"), "junk"]).encode()), encoding="utf-8"
        )
        monkeypatch.setattr("sys.stdin", stdin)
        out = tmp_path / "out.har"
        caido_to_har([Path("-"), a], out)
        assert urls(out) == ["https://a.example/stdin", "https://a.example/file"]
        assert "Skipping entry 1 of <stdin>: not an object" in capsys.readouterr().err

    def test_json_and_csv_inputs_merge(self, tmp_path: Path) -> None:
        a = write_json(tmp_path / "a.json", [entry(1, path="/json")])
        b = write_csv(tmp_path / "b.csv", [csv_row(id=2)])
        out = tmp_path / "out.har"
        caido_to_har([a, b], out)
        assert urls(out) == ["https://a.example/json", "https://a.example/x"]


class TestCsvInput:
    def test_official_csv_sample_matches_official_json_sample(self, tmp_path: Path) -> None:
        caido_to_har(FIXTURES / "caido_official_export.json", tmp_path / "json.har")
        caido_to_har(FIXTURES / "caido_official_export.csv", tmp_path / "csv.har")
        from_json = read_har(tmp_path / "json.har")
        from_csv = read_har(tmp_path / "csv.har")
        assert len(from_csv) == 3
        assert from_csv == from_json

    def test_row_maps_like_the_json_entry(self, tmp_path: Path) -> None:
        inp = write_csv(tmp_path / "in.csv", [csv_row(id=42, source="replay")])
        caido_to_har(inp, tmp_path / "out.har")
        (e,) = read_har(tmp_path / "out.har")
        assert e["_caido_id"] == 42  # a number, as in the JSON export
        assert e["_caido_source"] == "replay"
        assert e["startedDateTime"] == "2025-08-16T12:55:35.446Z"
        assert e["time"] == 132  # response_created_at - created_at
        assert e["request"]["url"] == "https://a.example/x"
        assert e["response"]["status"] == 200
        assert e["response"]["content"]["text"] == "body"

    def test_detected_by_content_not_extension(self, tmp_path: Path) -> None:
        inp = tmp_path / "export.txt"
        inp.write_text(csv_text([csv_row()]), newline="")
        assert caido_to_har(inp, tmp_path / "out.har")["written"] == 1

    def test_json_content_in_a_csv_named_file_is_json(self, tmp_path: Path) -> None:
        inp = write_json(tmp_path / "export.csv", [entry(1)])
        assert caido_to_har(inp, tmp_path / "out.har")["written"] == 1

    def test_csv_from_stdin(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        stdin = io.TextIOWrapper(io.BytesIO(csv_text([csv_row()]).encode()), encoding="utf-8")
        monkeypatch.setattr("sys.stdin", stdin)
        assert caido_to_har(Path("-"), tmp_path / "out.har")["written"] == 1

    def test_bom_and_crlf_line_endings(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.csv"
        inp.write_bytes(b"\xef\xbb\xbf" + csv_text([csv_row()]).replace("\n", "\r\n").encode())
        assert caido_to_har(inp, tmp_path / "out.har")["written"] == 1

    def test_header_only_is_a_valid_empty_export(self, tmp_path: Path) -> None:
        inp = write_csv(tmp_path / "in.csv", [])
        out = tmp_path / "out.har"
        assert caido_to_har(inp, out)["written"] == 0
        assert read_har(out) == []

    def test_blank_lines_are_ignored(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.csv"
        inp.write_text(csv_text([csv_row()]) + "\n\n", newline="")
        summary = caido_to_har(inp, tmp_path / "out.har")
        assert summary["written"] == 1
        assert summary["skipped_error"] == 0

    def test_binary_body_bytes_survive(self, tmp_path: Path) -> None:
        body = bytes(range(256))
        resp = b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n\r\n" + body
        inp = write_csv(tmp_path / "in.csv", [csv_row(response_raw=b64(resp))])
        caido_to_har(inp, tmp_path / "out.har")
        content = read_har(tmp_path / "out.har")[0]["response"]["content"]
        assert content["encoding"] == "base64"
        assert base64.b64decode(content["text"]) == body
        assert content["size"] == 256

    def test_raw_field_beyond_the_default_csv_field_limit(self, tmp_path: Path) -> None:
        # csv's default field cap is 131072 characters; raw blobs are larger
        body = b"x" * 300_000
        inp = write_csv(
            tmp_path / "in.csv",
            [csv_row(response_raw=b64(b"HTTP/1.1 200 OK\r\n\r\n" + body))],
        )
        before = csv.field_size_limit()
        caido_to_har(inp, tmp_path / "out.har")
        assert read_har(tmp_path / "out.har")[0]["response"]["content"]["size"] == len(body)
        assert csv.field_size_limit() == before  # the global limit is restored

    def test_quoted_fields_with_commas_quotes_and_newlines(self, tmp_path: Path) -> None:
        inp = write_csv(
            tmp_path / "in.csv",
            [csv_row(path='/a,b"c', query="x=1,2\ny", source="intercept")],
        )
        assert '"' in inp.read_text()  # the writer really had to quote
        caido_to_har(inp, tmp_path / "out.har")
        (e,) = read_har(tmp_path / "out.har")
        # the URL comes from the raw request line, as for JSON
        assert e["request"]["url"] == "https://a.example/x"

    def test_is_tls_false_and_port(self, tmp_path: Path) -> None:
        inp = write_csv(tmp_path / "in.csv", [csv_row(is_tls="false", port="8080")])
        caido_to_har(inp, tmp_path / "out.har")
        assert urls(tmp_path / "out.har") == ["http://a.example:8080/x"]

    def test_empty_is_tls_and_port_use_the_tls_default(self, tmp_path: Path) -> None:
        inp = write_csv(tmp_path / "in.csv", [csv_row(is_tls="", port="")])
        caido_to_har(inp, tmp_path / "out.har")
        assert urls(tmp_path / "out.har") == ["https://a.example/x"]

    def test_non_numeric_id_stays_text(self, tmp_path: Path) -> None:
        inp = write_csv(tmp_path / "in.csv", [csv_row(id="abc-1")])
        caido_to_har(inp, tmp_path / "out.har")
        assert read_har(tmp_path / "out.har")[0]["_caido_id"] == "abc-1"

    def test_unanswered_row_is_skipped_by_default(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        unanswered = {k: v for k, v in csv_row(id=2).items() if not k.startswith("response_")}
        inp = write_csv(tmp_path / "in.csv", [csv_row(), unanswered])
        summary = caido_to_har(inp, tmp_path / "out.har")
        assert summary["written"] == 1
        assert summary["skipped_missing"] == 1
        assert "Skipping entry 1 (id=2): missing raw request or response" in capsys.readouterr().err

    def test_unanswered_row_kept_with_keep_unanswered(self, tmp_path: Path) -> None:
        unanswered = {k: v for k, v in csv_row(id=2).items() if not k.startswith("response_")}
        inp = write_csv(tmp_path / "in.csv", [unanswered])
        summary = caido_to_har(inp, tmp_path / "out.har", keep_unanswered=True)
        assert summary["unanswered"] == 1
        assert read_har(tmp_path / "out.har")[0]["response"]["status"] == 0

    def test_corrupt_raw_is_a_soft_failure(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        inp = write_csv(tmp_path / "in.csv", [csv_row(), csv_row(id=2, raw="!!!not-base64!!!")])
        summary = caido_to_har(inp, tmp_path / "out.har")
        assert summary["written"] == 1
        assert summary["skipped_error"] == 1
        err = capsys.readouterr().err
        assert "Skipping entry 1 (id=2)" in err
        assert "not-base64" not in err  # captured data is never echoed

    def test_row_with_wrong_field_count_is_a_soft_failure(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        text = csv_text([csv_row()]) + "9,short.example,SECRETTOKEN\n" + csv_text([csv_row()])
        # drop the second header the helper emitted
        lines = text.split("\n")
        del lines[3]
        inp = tmp_path / "in.csv"
        inp.write_text("\n".join(lines), newline="")
        summary = caido_to_har(inp, tmp_path / "out.har")
        assert summary["written"] == 2
        assert summary["skipped_error"] == 1
        err = capsys.readouterr().err
        assert "Skipping entry 1: CSV row has 3 fields, expected 23" in err
        assert "SECRETTOKEN" not in err

    def test_all_rows_bad_writes_nothing(self, tmp_path: Path) -> None:
        inp = write_csv(tmp_path / "in.csv", [csv_row(raw="!!!")])
        out = tmp_path / "out.har"
        summary = caido_to_har(inp, out)
        assert summary["written"] == 0
        assert not out.exists()

    def test_csv_without_raw_column_is_rejected(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.csv"
        inp.write_text("id,host,method\n1,a.example,GET\n")
        with pytest.raises(ValueError, match="no 'raw' column"):
            caido_to_har(inp, tmp_path / "out.har")

    def test_unrecognized_text_without_csv_extension_reports_json_error(
        self, tmp_path: Path
    ) -> None:
        inp = tmp_path / "in.json"
        inp.write_text("id,host,method\n1,a.example,GET\n")
        with pytest.raises(ValueError, match="not valid JSON"):
            caido_to_har(inp, tmp_path / "out.har")

    def test_malformed_csv_is_a_clean_error_without_content(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.csv"
        inp.write_text(csv_text([csv_row()]) + '2,host,"SECRETTOKEN unterminated\n', newline="")
        with pytest.raises(ValueError, match="not valid CSV") as exc:
            caido_to_har(inp, tmp_path / "out.har")
        assert "SECRETTOKEN" not in str(exc.value)

    def test_unparseable_first_row_is_not_taken_for_csv(self, tmp_path: Path) -> None:
        text = '"SECRETTOKEN never closed\n1,2\n'
        named_csv = tmp_path / "in.csv"
        named_csv.write_text(text)
        with pytest.raises(ValueError, match="not a Caido CSV export") as exc:
            caido_to_har(named_csv, tmp_path / "out.har")
        assert "SECRETTOKEN" not in str(exc.value)
        other = tmp_path / "in.txt"
        other.write_text(text)
        with pytest.raises(ValueError, match="not valid JSON"):
            caido_to_har(other, tmp_path / "out.har")

    def test_invalid_utf8_csv_is_a_clean_error(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.csv"
        inp.write_bytes(csv_text([csv_row()]).encode() + b"\xff\xfe\n")
        with pytest.raises(ValueError, match="not valid UTF-8"):
            caido_to_har(inp, tmp_path / "out.har")

    def test_duplicate_header_column_is_rejected(self, tmp_path: Path) -> None:
        inp = tmp_path / "in.csv"
        inp.write_text("id,raw,raw\n1,a,b\n")
        with pytest.raises(ValueError, match="duplicate column"):
            caido_to_har(inp, tmp_path / "out.har")

    def test_header_names_are_trimmed(self, tmp_path: Path) -> None:
        columns_text = ", ".join(CSV_COLUMNS)
        body = csv_text([csv_row()]).split("\n", 1)[1]
        inp = tmp_path / "in.csv"
        inp.write_text(columns_text + "\n" + body, newline="")
        assert caido_to_har(inp, tmp_path / "out.har")["written"] == 1
