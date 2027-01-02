"""Integration tests: exercise the caido2har CLI end to end via CliRunner."""

from __future__ import annotations

import base64
import gzip
import json
import os

import pytest
from click.testing import CliRunner

from caido2har import __version__, cli

pytestmark = pytest.mark.integration


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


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
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")])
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
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")])
        assert result.exit_code == 1
        assert "Error" in result.output
        assert "not a Caido export" in result.output

    def test_invalid_json_input_clean_cli_error(self, tmp_path):
        inp = tmp_path / "in.json"
        inp.write_text("not json")
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")])
        assert result.exit_code == 1
        assert "not valid JSON" in result.output

    def _all_bad_entries(self):
        good = self._entries_with_one_bad()[0]
        return [dict(good, id="b1", raw="!!!not-base64!!!")]

    # A run that converted nothing is a failure, not a silent success
    def test_all_entries_skipped_exits_nonzero(self, tmp_path):
        inp = self._write_input(tmp_path, self._all_bad_entries())
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")])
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
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")])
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
        e["response"]["raw"] = b64(b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n" + gz)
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

    def test_parse_error_warning_does_not_leak_request_line(self, tmp_path):
        # A malformed request line (single token) carrying a query-string
        # secret. The skip warning must not echo it — AGENTS.md forbids
        # logging captured traffic, and secrets live in query strings.
        req = b"GET/callback?access_token=SUPERSECRET123\r\nHost: x.com\r\n\r\n"
        resp = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
        entry = {
            "id": 1,
            "host": "x.com",
            "path": "/callback",
            "port": 443,
            "is_tls": True,
            "created_at": 1,
            "raw": b64(req),
            "response": {"status_code": 200, "raw": b64(resp), "created_at": 2},
        }
        inp = self._write_input(tmp_path, [entry])
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")])
        assert "Skipping entry 0" in result.stderr
        assert "SUPERSECRET123" not in result.stderr
        assert "access_token" not in result.stderr

    def test_unwritable_output_reports_clean_error(self, tmp_path):
        # Output parent is a regular file, so the atomic write raises an
        # OSError (NotADirectoryError). The CLI must surface a clean error,
        # not a raw traceback. Using a file (not chmod) keeps this
        # deterministic regardless of the running uid.
        inp = self._write_input(tmp_path, self._entries_with_one_bad()[:1])
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory")
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(blocker / "out.har")])
        assert result.exit_code == 1
        # clean exit via ClickException, not an uncaught OSError traceback
        assert isinstance(result.exception, SystemExit)
        assert "Failed to write output HAR" in result.stderr

    def test_total_failure_error_goes_to_stderr(self, tmp_path):
        inp = self._write_input(tmp_path, self._all_bad_entries())
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")])
        assert result.exit_code == 1
        assert "No entries" in result.stderr
        assert "No entries" not in result.stdout

    def test_stdin_to_stdout(self):
        entries = self._entries_with_one_bad()
        result = CliRunner().invoke(cli, ["-i", "-", "-o", "-"], input=json.dumps(entries))
        assert result.exit_code == 0
        # stdout carries nothing but the HAR; status lines move to stderr
        har = json.loads(result.stdout)
        assert len(har["log"]["entries"]) == 1
        assert "Wrote 1 entries" in result.stderr
        assert "Skipped 1" in result.stderr

    def test_stdout_total_failure_writes_nothing(self, tmp_path):
        inp = self._write_input(tmp_path, self._all_bad_entries())
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", "-"])
        assert result.exit_code == 1
        assert result.stdout == ""

    def test_filter_flags(self, tmp_path):
        good = self._entries_with_one_bad()[0]
        other = dict(good, id="g2", host="other.test")
        inp = self._write_input(tmp_path, [good, other])
        out = tmp_path / "out.har"
        method = ["--method", "get"]
        result = CliRunner().invoke(
            cli,
            [
                "-i",
                str(inp),
                "-o",
                str(out),
                "--host",
                "*.com",
                "--status",
                "200",
                "--strict",
                *method,
            ],
        )
        # filtered entries are not "skipped": --strict stays exit 0
        assert result.exit_code == 0
        urls = [e["request"]["url"] for e in json.loads(out.read_text())["log"]["entries"]]
        assert urls == ["https://example.com/search?q=hello&page=2"]
        assert "Filtered out 1" in result.output

    def test_compact_flag(self, tmp_path):
        inp = self._write_input(tmp_path, self._entries_with_one_bad()[:1])
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(out), "--compact"])
        assert result.exit_code == 0
        assert "\n" not in out.read_text()

    def test_keep_unanswered_flag(self, tmp_path):
        good = self._entries_with_one_bad()[0]
        pending = dict(good, id="p1", response=None)
        inp = self._write_input(tmp_path, [good, pending])
        out = tmp_path / "out.har"
        result = CliRunner().invoke(
            cli, ["-i", str(inp), "-o", str(out), "--keep-unanswered", "--strict"]
        )
        assert result.exit_code == 0
        statuses = [e["response"]["status"] for e in json.loads(out.read_text())["log"]["entries"]]
        assert statuses == [200, 0]

    def test_help_lists_new_options(self):
        result = CliRunner().invoke(cli, ["--help"])
        for flag in ("--host", "--status", "--method", "--compact", "--keep-unanswered"):
            assert flag in result.output


class TestCliInputs:
    """Repeated -i, glob expansion, and CSV exports, end to end."""

    CSV_HEADER = (
        "id,host,method,path,length,port,raw,is_tls,query,file_extension,source,"
        "alteration,edited,parent_id,created_at,response_id,response_status_code,"
        "response_raw,response_length,response_alteration,response_edited,"
        "response_parent_id,response_created_at"
    )

    def _entry(self, id_, path="/"):
        req = f"GET {path} HTTP/1.1\r\nHost: example.com\r\n\r\n".encode()
        return {
            "id": id_,
            "host": "example.com",
            "port": 443,
            "is_tls": True,
            "created_at": 1755348935446,
            "raw": b64(req),
            "response": {"raw": b64(RESP_BYTES), "created_at": 1755348935578},
        }

    def _json(self, path, entries):
        path.write_text(json.dumps(entries))
        return path

    def _csv(self, path, id_, url_path="/csv"):
        req = f"GET {url_path} HTTP/1.1\r\nHost: example.com\r\n\r\n".encode()
        row = (
            f"{id_},example.com,GET,{url_path},40,443,{b64(req)},true,,,intercept,none,false,,"
            f"1755348935446,9,200,{b64(RESP_BYTES)},90,none,false,,1755348935578"
        )
        path.write_text(self.CSV_HEADER + "\n" + row + "\n")
        return path

    def _urls(self, out):
        return [e["request"]["url"] for e in json.loads(out.read_text())["log"]["entries"]]

    def test_repeated_input_merges_in_order(self, tmp_path):
        b = self._json(tmp_path / "b.json", [self._entry(1, "/b1"), self._entry(2, "/b2")])
        a = self._json(tmp_path / "a.json", [self._entry(1, "/a1")])
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(b), "-i", str(a), "-o", str(out)])
        assert result.exit_code == 0, result.output
        assert self._urls(out) == [
            "https://example.com/b1",
            "https://example.com/b2",
            "https://example.com/a1",
        ]
        assert "Wrote 3 entries" in result.output
        assert "Merged 2 input files" in result.output

    def test_quoted_glob_is_expanded_sorted(self, tmp_path):
        self._json(tmp_path / "part2.json", [self._entry(2, "/two")])
        self._json(tmp_path / "part1.json", [self._entry(1, "/one")])
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(tmp_path / "part*.json"), "-o", str(out)])
        assert result.exit_code == 0, result.output
        assert self._urls(out) == ["https://example.com/one", "https://example.com/two"]

    def test_glob_matching_nothing_is_a_usage_error(self, tmp_path):
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(tmp_path / "*.json"), "-o", str(out)])
        assert result.exit_code == 2
        assert "matches no files" in result.output
        assert not out.exists()

    def test_missing_input_file_is_still_a_usage_error(self, tmp_path):
        result = CliRunner().invoke(
            cli, ["-i", str(tmp_path / "nope.json"), "-o", str(tmp_path / "out.har")]
        )
        assert result.exit_code == 2
        assert "Invalid value for '-i' / '--input'" in result.output
        assert "does not exist" in result.output

    def test_directory_input_is_still_a_usage_error(self, tmp_path):
        result = CliRunner().invoke(cli, ["-i", str(tmp_path), "-o", str(tmp_path / "out.har")])
        assert result.exit_code == 2
        assert "is a directory" in result.output

    def test_literal_path_with_glob_characters(self, tmp_path):
        inp = self._json(tmp_path / "export[1].json", [self._entry(1, "/literal")])
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(out)])
        assert result.exit_code == 0, result.output
        assert self._urls(out) == ["https://example.com/literal"]

    def test_invalid_file_among_several_exits_one_and_names_it(self, tmp_path):
        good = self._json(tmp_path / "good.json", [self._entry(1)])
        bad = tmp_path / "bad.json"
        bad.write_text("{oops")
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(good), "-i", str(bad), "-o", str(out)])
        assert result.exit_code == 1
        assert str(bad) in result.output
        assert "not valid JSON" in result.output
        assert not out.exists()

    def test_skip_warning_names_the_file_and_strict_exits_three(self, tmp_path):
        good = self._json(tmp_path / "good.json", [self._entry(1)])
        mixed = self._json(
            tmp_path / "mixed.json", [self._entry(2), dict(self._entry("b1"), raw="!!!")]
        )
        out = tmp_path / "out.har"
        args = ["-i", str(good), "-i", str(mixed), "-o", str(out)]
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == 0
        assert f"Skipping entry 1 of {mixed} (id=b1)" in result.output
        assert "Skipped 1 entries" in result.output
        assert CliRunner().invoke(cli, [*args, "--strict"]).exit_code == 3

    def test_all_entries_of_all_files_bad_exits_one(self, tmp_path):
        a = self._json(tmp_path / "a.json", [dict(self._entry(1), raw="!!!")])
        b = self._json(tmp_path / "b.json", [dict(self._entry(2), raw="!!!")])
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(a), "-i", str(b), "-o", str(out)])
        assert result.exit_code == 1
        assert "No entries could be converted" in result.output
        assert not out.exists()

    def test_stdin_combined_with_a_file(self, tmp_path):
        a = self._json(tmp_path / "a.json", [self._entry(1, "/file")])
        out = tmp_path / "out.har"
        result = CliRunner().invoke(
            cli,
            ["-i", str(a), "-i", "-", "-o", str(out)],
            input=json.dumps([self._entry(2, "/stdin")]),
        )
        assert result.exit_code == 0, result.output
        assert self._urls(out) == ["https://example.com/file", "https://example.com/stdin"]

    def test_stdin_twice_is_a_usage_error(self, tmp_path):
        result = CliRunner().invoke(
            cli, ["-i", "-", "-i", "-", "-o", str(tmp_path / "out.har")], input="[]"
        )
        assert result.exit_code == 2
        assert "only once" in result.output

    def test_filters_apply_to_the_merged_set(self, tmp_path):
        a = self._json(tmp_path / "a.json", [self._entry(1, "/a")])
        b = self._json(tmp_path / "b.json", [dict(self._entry(2, "/b"), host="other.test")])
        b_entry = json.loads(b.read_text())[0]
        b_entry["raw"] = b64(b"POST /b HTTP/1.1\r\nHost: other.test\r\n\r\n")
        self._json(b, [b_entry])
        out = tmp_path / "out.har"
        result = CliRunner().invoke(
            cli, ["-i", str(a), "-i", str(b), "-o", str(out), "--method", "post"]
        )
        assert result.exit_code == 0, result.output
        assert self._urls(out) == ["https://other.test/b"]
        assert "Filtered out 1" in result.output

    def test_csv_input(self, tmp_path):
        inp = self._csv(tmp_path / "export.csv", 7)
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(out)])
        assert result.exit_code == 0, result.output
        (e,) = json.loads(out.read_text())["log"]["entries"]
        assert e["request"]["url"] == "https://example.com/csv"
        assert e["_caido_id"] == 7
        assert e["response"]["content"]["text"] == "<html>hello</html>"
        assert e["time"] == 132

    def test_csv_from_stdin_to_stdout(self, tmp_path):
        inp = self._csv(tmp_path / "export.csv", 7)
        result = CliRunner().invoke(cli, ["-i", "-", "-o", "-"], input=inp.read_text())
        assert result.exit_code == 0
        assert '"url": "https://example.com/csv"' in result.output

    def test_csv_and_json_merge(self, tmp_path):
        j = self._json(tmp_path / "a.json", [self._entry(1, "/json")])
        c = self._csv(tmp_path / "b.csv", 2)
        out = tmp_path / "out.har"
        result = CliRunner().invoke(cli, ["-i", str(tmp_path / "*.*"), "-o", str(out)])
        assert result.exit_code == 0, result.output
        assert j.exists() and c.exists()
        assert self._urls(out) == ["https://example.com/json", "https://example.com/csv"]

    def test_official_csv_fixture_converts(self, tmp_path):
        fixture = os.path.join(os.path.dirname(__file__), "..", "fixtures")
        out = tmp_path / "out.har"
        result = CliRunner().invoke(
            cli, ["-i", os.path.join(fixture, "caido_official_export.csv"), "-o", str(out)]
        )
        assert result.exit_code == 0, result.output
        assert "Wrote 3 entries" in result.output

    def test_bad_csv_exits_one(self, tmp_path):
        inp = tmp_path / "export.csv"
        inp.write_text("id,host\n1,example.com\n")
        result = CliRunner().invoke(cli, ["-i", str(inp), "-o", str(tmp_path / "out.har")])
        assert result.exit_code == 1
        assert "no 'raw' column" in result.output

    def test_help_documents_multiple_inputs_and_csv(self):
        result = CliRunner().invoke(cli, ["--help"])
        text = " ".join(result.output.split())
        assert "Repeatable" in text
        assert "CSV" in text
        assert "glob" in text
