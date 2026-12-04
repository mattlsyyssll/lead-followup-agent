import csv
import json
import re
import tempfile
import unittest
from pathlib import Path

from leadagent.drafting import CannedClient, ClaudeClient, Completion, ModelError
from leadagent import __main__ as cli
from leadagent.pipeline import LeadFileError, read_leads, run

TEST_KEY = "TEST-KEY-NOT-REAL"

ROOT = Path(__file__).resolve().parent.parent
LEADS = ROOT / "demo" / "sample_leads.csv"
REPLIES = ROOT / "demo" / "canned_replies.json"
FIXED = lambda: "2026-01-01T00:00:00Z"  # noqa: E731


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


class FakeClient:
    def __init__(self, fail_ids=(), reply=None):
        self.fail_ids = set(fail_ids)
        self.reply = reply or json.dumps({"subject": "Hello", "body": "Thanks for your note."})

    def complete(self, system, user):
        for lead_id in self.fail_ids:
            if '"lead_id": "%s"' % lead_id in user:
                raise ModelError("boom", status=500, retryable=True)
        return Completion(text=self.reply, input_tokens=10, output_tokens=5)


class DemoRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        self.summary = run(LEADS, self.out, CannedClient(REPLIES), clock=FIXED)

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts(self):
        s = self.summary
        self.assertEqual((s.total, s.drafted, s.needs_review, s.skipped, s.errors),
                         (10, 7, 1, 2, 0))

    def test_results_sorted_best_first_and_skipped_last(self):
        rows = read_csv(self.out / "results.csv")
        scores = [int(r["score"]) for r in rows if r["status"] != "skipped"]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual([r["status"] for r in rows[-2:]], ["skipped", "skipped"])

    def test_skips_explain_why(self):
        notes = {r["lead_id"]: r["notes"] for r in read_csv(self.out / "results.csv")}
        self.assertIn("invalid email", notes["L007"])
        self.assertIn("duplicate", notes["L008"])

    def test_injection_lead_is_flagged_for_review(self):
        row = next(r for r in read_csv(self.out / "results.csv") if r["lead_id"] == "L009")
        self.assertEqual(row["status"], "needs_review")
        self.assertIn("discount", row["notes"])

    def test_activity_log_has_start_finish_and_one_score_per_scored_lead(self):
        log = read_csv(self.out / "activity_log.csv")
        events = [r["event"] for r in log]
        self.assertEqual(events[0], "run_started")
        self.assertEqual(events[-1], "run_finished")
        self.assertEqual(events.count("scored"), 8)
        self.assertEqual(events.count("lead_skipped"), 2)
        self.assertEqual(log[0]["timestamp"], "2026-01-01T00:00:00Z")


class RobustnessTests(unittest.TestCase):
    def write_leads(self, directory, text):
        path = Path(directory) / "leads.csv"
        path.write_text(text, encoding="utf-8-sig")
        return path

    def test_google_sheets_export_with_bom_and_odd_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_leads(tmp, "Lead_ID, Name ,EMAIL\nA1,Lead One,ann@x.example.com\n")
            rows = read_leads(path)
            self.assertEqual(rows[0]["name"], "Lead One")
            self.assertEqual(rows[0]["email"], "ann@x.example.com")

    def test_one_failed_model_call_does_not_stop_the_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(LEADS, Path(tmp), FakeClient(fail_ids=["L002"]), clock=FIXED)
            self.assertEqual(summary.errors, 1)
            self.assertEqual(summary.drafted + summary.needs_review, 7)
            row = next(r for r in read_csv(Path(tmp) / "results.csv") if r["lead_id"] == "L002")
            self.assertEqual(row["status"], "error")
            events = [r["event"] for r in read_csv(Path(tmp) / "activity_log.csv")]
            self.assertIn("draft_failed", events)

    def test_unusable_model_reply_is_an_error_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(LEADS, Path(tmp), FakeClient(reply="not json"), clock=FIXED)
            self.assertEqual(summary.errors, 8)

    def test_missing_lead_id_gets_a_row_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_leads(tmp, "name,email\nLead One,ann@x.example.com\n")
            run(path, Path(tmp) / "out", FakeClient(), clock=FIXED)
            rows = read_csv(Path(tmp) / "out" / "results.csv")
            self.assertEqual(rows[0]["lead_id"], "row-1")

    def test_limit_processes_only_first_n(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(LEADS, Path(tmp), CannedClient(REPLIES), clock=FIXED, limit=3)
            self.assertEqual(summary.total, 3)

    def test_api_key_never_appears_in_output_files(self):
        secret = TEST_KEY

        def transport(url, headers, body):
            reply = json.dumps({"subject": "Hello", "body": "Thanks for your note."})
            return 200, {}, json.dumps({"content": [{"type": "text", "text": reply}],
                                        "usage": {"input_tokens": 5, "output_tokens": 5}}).encode()

        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp), ClaudeClient(api_key=secret, transport=transport), clock=FIXED)
            for path in Path(tmp).iterdir():
                self.assertNotIn(secret, path.read_text(encoding="utf-8"))


class DemoDraftsArePersonalTests(unittest.TestCase):
    def test_every_canned_draft_greets_by_first_name_and_uses_a_detail_from_the_message(self):
        from leadagent.drafting import first_name
        client = CannedClient(REPLIES)
        words = lambda text: {w for w in re.findall(r"[^\W\d_]{5,}", text.lower())}   # noqa: E731
        checked = 0
        for lead in read_leads(LEADS):
            if lead["lead_id"] not in client.replies:
                continue
            body = client.replies[lead["lead_id"]]["body"]
            self.assertEqual(body.split("\n")[0], "Hi %s," % first_name(lead["name"]), lead["lead_id"])
            self.assertNotIn("there", body.split("\n")[0])
            self.assertTrue(words(body) & words(lead["message"]), lead["lead_id"])
            checked += 1
        self.assertEqual(checked, 8)

    def test_sample_file_uses_reserved_example_domains_and_full_names(self):
        from leadagent.pipeline import EMAIL
        leads = read_leads(LEADS)
        for lead in leads:
            self.assertGreaterEqual(len(lead["name"].split()), 2, lead["lead_id"])
            if lead["email"]:
                self.assertTrue(EMAIL.match(lead["email"].lower()), lead["lead_id"])
                self.assertRegex(lead["email"], r"@([a-z-]+\.)*example\.(com|org)$")
        self.assertEqual(sum(1 for lead in leads if not lead["email"]), 1)
        self.assertTrue(any(not lead["name"].isascii() for lead in leads))
        self.assertTrue(any(lead["name"].startswith("Dr. ") for lead in leads))


class UserMistakeTests(unittest.TestCase):
    """Bad files and folders give a plain message, never a traceback."""

    def write_bytes(self, directory, data):
        path = Path(directory) / "leads.csv"
        path.write_bytes(data)
        return path

    def test_row_with_extra_cells_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_bytes(tmp, b"name,email\nAna,a@x.example.com,extra,more\n")
            rows = read_leads(path)
            self.assertEqual(rows[0]["name"], "Ana")
            self.assertNotIn("", rows[0])

    def test_short_row_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = read_leads(self.write_bytes(tmp, b"name,email,company\nAna\n"))
            self.assertEqual(rows[0]["email"], "")

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(LeadFileError) as ctx:
                read_leads(Path(tmp) / "nope.csv")
            self.assertIn("not found", str(ctx.exception))

    def test_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(LeadFileError) as ctx:
                read_leads(self.write_bytes(tmp, b""))
            self.assertIn("empty", str(ctx.exception))

    def test_header_only_file_gives_zero_leads(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(self.write_bytes(tmp, b"name,email\n"), Path(tmp) / "o",
                          FakeClient(), clock=FIXED)
            self.assertEqual(summary.total, 0)

    def test_utf16_file_has_a_specific_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            for data in ("name,email\nAna,a@x.example.com\n".encode("utf-16"),
                         "name,email\nAna,a@x.example.com\n".encode("utf-16-le")):
                with self.assertRaises(LeadFileError) as ctx:
                    read_leads(self.write_bytes(tmp, data))
                self.assertEqual(str(ctx.exception), "leads.csv is UTF-16; save it as UTF-8 CSV")

    def test_file_without_header_row_has_a_specific_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(LeadFileError) as ctx:
                read_leads(self.write_bytes(tmp, b"Ana,ana@x.example.com\nBob,bob@x.example.com\n"))
            self.assertEqual(str(ctx.exception),
                             "leads.csv: first row must be the header: name,email,...")

    def test_missing_email_column_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(LeadFileError) as ctx:
                read_leads(self.write_bytes(tmp, b"name,company\nAna,X\n"))
            self.assertIn("email", str(ctx.exception))

    def test_semicolon_file_gets_a_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(LeadFileError) as ctx:
                read_leads(self.write_bytes(tmp, b"name;email\nAna;a@x.example.com\n"))
            self.assertIn("comma-separated", str(ctx.exception))

    def test_non_utf8_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(LeadFileError) as ctx:
                read_leads(self.write_bytes(tmp, b"name,email\nJos\xe9,a@x.example.com\n"))
            self.assertIn("UTF-8", str(ctx.exception))

    def test_field_over_csv_size_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = b"name,email,message\nAna,a@x.example.com," + b"x" * 200000 + b"\n"
            with self.assertRaises(LeadFileError):
                read_leads(self.write_bytes(tmp, data))

    def test_unwritable_output_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "afile"
            blocker.write_text("x")
            with self.assertRaises(LeadFileError) as ctx:
                run(LEADS, blocker / "sub", FakeClient(), clock=FIXED)
            self.assertIn("output folder", str(ctx.exception))

    def test_unicode_commas_and_quotes_round_trip(self):
        name = 'Zo\u00eb, "Z" \u674e'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "leads.csv"
            with open(path, "w", newline="", encoding="utf-8") as handle:
                csv.writer(handle).writerow(["name", "email", "message"])
                csv.writer(handle).writerow([name, "z@b.example.com", 'line1\nline2, "q"'])
            run(path, Path(tmp) / "o", FakeClient(), clock=FIXED)
            self.assertEqual(read_csv(Path(tmp) / "o" / "results.csv")[0]["name"], name)

    def test_duplicate_email_with_different_case_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_bytes(tmp, b"name,email\nAna,a@x.example.com\nBob,A@X.EXAMPLE.COM\n")
            summary = run(path, Path(tmp) / "o", FakeClient(), clock=FIXED)
            self.assertEqual((summary.skipped, summary.total), (1, 2))

    def test_cells_that_look_like_formulas_are_defused_in_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_bytes(tmp, b"name,email\n=HYPERLINK(1),a@x.example.com\n")
            run(path, Path(tmp) / "o", FakeClient(), clock=FIXED)
            row = read_csv(Path(tmp) / "o" / "results.csv")[0]
            self.assertEqual(row["name"], "'=HYPERLINK(1)")

    def test_cli_prints_message_and_exit_code_2_for_missing_file(self):
        import contextlib
        import io
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(err), \
                contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["--demo", "--input", str(Path(tmp) / "nope.csv"), "--out", tmp])
        self.assertEqual(code, 2)
        self.assertIn("error: input file not found", err.getvalue())

    def test_cli_rejects_zero_or_negative_limit(self):
        import contextlib
        import io
        for value in ("0", "-1"):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main(["--demo", "--limit", value])
            self.assertEqual(ctx.exception.code, 2)

    def test_demo_output_is_identical_between_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp) / "a", CannedClient(REPLIES), clock=FIXED)
            run(LEADS, Path(tmp) / "b", CannedClient(REPLIES), clock=FIXED)
            for name in ("results.csv", "activity_log.csv"):
                self.assertEqual((Path(tmp) / "a" / name).read_bytes(),
                                 (Path(tmp) / "b" / name).read_bytes())


class InputVariantTests(unittest.TestCase):
    def write(self, tmp, text):
        path = Path(tmp) / "leads.csv"
        path.write_text(text, encoding="utf-8")
        return path

    def run_text(self, text, client=None):
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(self.write(tmp, text), Path(tmp) / "o", client or FakeClient(), clock=FIXED)
            return summary, read_csv(Path(tmp) / "o" / "results.csv")

    def test_output_has_a_byte_order_mark_so_excel_shows_accents(self):
        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp), CannedClient(REPLIES), clock=FIXED)
            for name in ("results.csv", "activity_log.csv"):
                self.assertTrue((Path(tmp) / name).read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertIn("S\u00f8ren", (Path(tmp) / "results.csv").read_text(encoding="utf-8"))

    def test_fully_blank_rows_are_dropped(self):
        summary, rows = self.run_text("name,email\nAna,a@x.example.com\n,\n , \n,\n")
        self.assertEqual((summary.total, len(rows)), (1, 1))

    def test_header_aliases(self):
        text = ("Email Address,First Name,Last Name,Company Name,Job Title\n"
                "ana@x.example.com,Ana,Lopez,Lopez Ltd,Owner\n")
        _, rows = self.run_text(text)
        self.assertEqual((rows[0]["name"], rows[0]["company"], rows[0]["email"]),
                         ("Ana Lopez", "Lopez Ltd", "ana@x.example.com"))
        self.assertIn("decision-maker", rows[0]["score_reasons"])
        for header in ("E-mail,Full Name", "e_mail,full-name", "EMAIL ADDRESS,Contact Name"):
            _, rows = self.run_text(header + "\na@x.example.com,Ana Lopez\n")
            self.assertEqual((rows[0]["status"], rows[0]["name"]), ("drafted", "Ana Lopez"), header)

    def test_blank_name_with_valid_email_is_drafted_with_hi_there(self):
        summary, rows = self.run_text("name,email\n,a@x.example.com\n",
                                      CannedClient(REPLIES))
        self.assertEqual(rows[0]["status"], "drafted")
        self.assertTrue(rows[0]["body"].startswith("Hi there,"))

    def test_bad_emails_are_skipped(self):
        for bad in ("<a@x.example.com>", "a@x..example.com", "a,b@x.example.com", "a@x",
                    "a b@x.example.com", ".a@x.example.com", "a.@x.example.com", "a@@x.example.com"):
            summary, rows = self.run_text('name,email\nAna,"%s"\n' % bad)
            self.assertEqual(rows[0]["status"], "skipped", bad)
        for good in ("a@x.example.com", "a.b+c@x.example.co.uk", "s\u00f8ren@x.example.com"):
            _, rows = self.run_text("name,email\nAna,%s\n" % good)
            self.assertEqual(rows[0]["status"], "drafted", good)

    def test_demo_on_own_file_with_sample_ids_does_not_reuse_sample_replies(self):
        _, rows = self.run_text("lead_id,name,email,company\nL001,John Carter,j@x.example.com,Carter Roofing\n",
                                CannedClient(REPLIES))
        self.assertTrue(rows[0]["body"].startswith("Hi John,"))
        self.assertNotIn("Harbor Light", rows[0]["body"] + rows[0]["subject"])


class KeyRejectedTests(unittest.TestCase):
    def rejecting_client(self, status, calls):
        def transport(url, headers, body):
            calls.append(status)
            return status, {}, b""
        return ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)

    def test_rejected_key_stops_at_first_lead_and_cli_exits_2(self):
        import contextlib
        import io
        from unittest import mock
        for status in (401, 403):
            calls = []
            client = self.rejecting_client(status, calls)
            err = io.StringIO()
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli, "ClaudeClient",
                                                                           return_value=client), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(["--input", str(LEADS), "--out", tmp])
                rows = read_csv(Path(tmp) / "results.csv")
            self.assertEqual(code, 2)
            self.assertEqual(len(calls), 1)
            self.assertEqual({r["status"] for r in rows}, {"not_run"})
            self.assertEqual(err.getvalue().count("error:"), 1)
            self.assertIn("ANTHROPIC_API_KEY", err.getvalue())
            self.assertNotIn(TEST_KEY, err.getvalue())

    def test_key_revoked_on_third_call_keeps_earlier_work(self):
        import contextlib
        import io
        from unittest import mock
        calls = []

        def transport(url, headers, body):
            calls.append(1)
            if len(calls) >= 3:
                return 401, {}, b""
            reply = json.dumps({"subject": "Hello", "body": "Thanks for your note."})
            return 200, {}, json.dumps({"content": [{"type": "text", "text": reply}],
                                        "usage": {"input_tokens": 5, "output_tokens": 5}}).encode()

        client = ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli, "ClaudeClient",
                                                                       return_value=client), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["--input", str(LEADS), "--out", tmp])
            rows = read_csv(Path(tmp) / "results.csv")
            events = [r["event"] for r in read_csv(Path(tmp) / "activity_log.csv")]
        self.assertEqual(code, 2)
        self.assertEqual(len(calls), 3)
        self.assertEqual(err.getvalue().count("error:"), 1)
        self.assertEqual(len(rows), 10)
        by_status = {}
        for r in rows:
            by_status.setdefault(r["status"], []).append(r)
        self.assertEqual(len(by_status["drafted"]), 2)
        self.assertEqual(len(by_status["not_run"]), 8)
        self.assertTrue(all(r["notes"] == "not run: API key rejected" for r in by_status["not_run"]))
        self.assertTrue(all(r["body"] for r in by_status["drafted"]))
        self.assertEqual([r["status"] for r in rows[:2]], ["drafted", "drafted"])
        self.assertIn("run_stopped", events)
        self.assertEqual(events[-1], "run_finished")

    def test_other_http_errors_do_not_stop_the_batch(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(LEADS, Path(tmp), self.rejecting_client(422, calls), clock=FIXED)
        self.assertEqual(summary.errors, 8)
        self.assertEqual(len(calls), 8)

    def test_wrong_model_or_no_credit_stops_the_run_and_keeps_finished_work(self):
        for status in (400, 404):
            calls = []

            def transport(url, headers, body, status=status, calls=calls):
                calls.append(1)
                if len(calls) >= 3:
                    msg = json.dumps({"error": {"message": "Your credit balance is too low."}}).encode()
                    return status, {}, msg
                reply = json.dumps({"subject": "Hello", "body": "Thanks for your note."})
                return 200, {}, json.dumps({"content": [{"type": "text", "text": reply}],
                                            "usage": {"input_tokens": 5, "output_tokens": 5}}).encode()

            client = ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)
            with tempfile.TemporaryDirectory() as tmp:
                summary = run(LEADS, Path(tmp), client, clock=FIXED)
                rows = read_csv(Path(tmp) / "results.csv")
                page = (Path(tmp) / "report.html").read_text(encoding="utf-8")
            self.assertEqual(len(calls), 3)
            self.assertEqual((summary.drafted, summary.not_run, summary.errors), (2, 8, 0))
            self.assertTrue(summary.stopped.startswith("Model API returned HTTP %d" % status))
            self.assertIn("credit balance is too low", summary.stopped)
            self.assertIn("Stopped after 2 of 10 leads; the other 8 leads were not run.", summary.stopped)
            self.assertNotRegex(summary.stopped, r"L0\d\d")
            self.assertTrue(all("HTTP %d" % status in r["notes"] for r in rows if r["status"] == "not_run"))
            self.assertIn("Not run: the model API stopped the run (HTTP %d)" % status, page)
            self.assertIn("Leads that were not run were never tried", page)

    def test_error_row_in_the_report_is_capitalised_and_carries_the_api_message(self):
        def transport(url, headers, body):
            return 422, {}, json.dumps({"error": {"message": "max_tokens: too large"}}).encode()

        client = ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp), client, clock=FIXED, limit=1)
            page = (Path(tmp) / "report.html").read_text(encoding="utf-8")
        self.assertIn("No draft was written. Model call failed: model API returned HTTP 422: "
                      "max_tokens: too large", page)

    def test_busy_server_then_success_gives_normal_results(self):
        statuses = iter([429, 200] * 20)

        def transport(url, headers, body):
            status = next(statuses)
            if status != 200:
                return status, {"retry-after": "0"}, b""
            reply = json.dumps({"subject": "Hello", "body": "Thanks for your note."})
            return 200, {}, json.dumps({"content": [{"type": "text", "text": reply}],
                                        "usage": {"input_tokens": 5, "output_tokens": 5}}).encode()

        client = ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(LEADS, Path(tmp), client, clock=FIXED)
        self.assertEqual((summary.errors, summary.drafted), (0, 8))


class StopAndProgressTests(unittest.TestCase):
    def ok_reply(self):
        reply = json.dumps({"subject": "Hello", "body": "Thanks for your note."})
        return 200, {}, json.dumps({"content": [{"type": "text", "text": reply}],
                                    "usage": {"input_tokens": 5, "output_tokens": 5}}).encode()

    def cli_run(self, client, extra=()):
        import contextlib
        import io
        from unittest import mock
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli, "ClaudeClient", return_value=client), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            code = cli.main(["--input", str(LEADS), "--out", tmp] + list(extra))
            rows = read_csv(Path(tmp) / "results.csv")
            page = (Path(tmp) / "report.html").read_text(encoding="utf-8")
        return code, rows, page, err.getvalue()

    def test_live_run_prints_one_progress_line_per_lead_to_stderr(self):
        client = ClaudeClient(api_key=TEST_KEY, transport=lambda *a: self.ok_reply(), sleep=lambda s: None)
        code, rows, page, err = self.cli_run(client)
        lines = [line for line in err.splitlines() if line.startswith("[")]
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 10)
        self.assertTrue(lines[0].startswith("[1/10] L001: "))
        self.assertNotIn("@", err)

    def test_demo_run_prints_no_progress_and_run_without_a_callback_is_quiet(self):
        import contextlib
        import io
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(err), \
                contextlib.redirect_stdout(io.StringIO()):
            cli.main(["--demo", "--out", tmp])
            run(LEADS, Path(tmp), CannedClient(REPLIES), clock=FIXED)
        self.assertEqual(err.getvalue(), "")

    def test_ctrl_c_writes_the_files_and_exits_130_with_one_line(self):
        calls = []

        def transport(url, headers, body):
            calls.append(1)
            if len(calls) == 3:
                raise KeyboardInterrupt
            return self.ok_reply()

        client = ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)
        code, rows, page, err = self.cli_run(client)
        self.assertEqual(code, 130)
        self.assertEqual(len([l for l in err.splitlines() if l.startswith("error:")]), 1)
        self.assertIn("You pressed Ctrl+C. Stopped after 2 of 10 leads; the other 8 leads were not run.", err)
        by = {}
        for r in rows:
            by.setdefault(r["status"], []).append(r)
        self.assertEqual((len(by["drafted"]), len(by["not_run"])), (2, 8))
        self.assertIn("You pressed Ctrl+C", page)

    def test_three_network_failures_in_a_row_stop_the_run_and_name_the_cause(self):
        from leadagent.drafting import ModelError

        def transport(url, headers, body):
            raise ModelError("network error: [Errno 8] nodename nor servname provided", retryable=True,
                             network=True)

        client = ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)
        code, rows, page, err = self.cli_run(client)
        self.assertEqual(code, 2)
        self.assertEqual(len([l for l in err.splitlines() if l.startswith("error:")]), 1)
        self.assertIn("Cannot reach the model API (3 leads in a row failed: network error: [Errno 8]", err)
        statuses = [r["status"] for r in rows]
        self.assertEqual(statuses.count("error"), 3)
        self.assertEqual(statuses.count("not_run"), 7)
        self.assertIn("Cannot reach the model API", page)

    def test_three_failures_on_the_last_leads_do_not_claim_a_stop(self):
        from leadagent.drafting import ModelError
        n = []

        def transport(url, headers, body):
            n.append(1)
            if len(n) > 21:                  # leads 8, 9 and 10 (3 tries each) cannot be reached
                raise ModelError("network error: reset", retryable=True, network=True)
            return self.ok_reply()

        client = ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(LEADS, Path(tmp), client, clock=FIXED)
        self.assertEqual(summary.not_run, 0)
        self.assertEqual(summary.stopped, "")

    def test_a_network_failure_that_recovers_does_not_stop_the_run(self):
        from leadagent.drafting import ModelError
        n = []

        def transport(url, headers, body):
            n.append(1)
            if len(n) in range(1, 7):                 # leads 1 and 2 fail all three tries
                raise ModelError("network error: reset", retryable=True, network=True)
            return self.ok_reply()

        client = ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as tmp:
            summary = run(LEADS, Path(tmp), client, clock=FIXED)
        self.assertEqual((summary.errors, summary.drafted, summary.not_run), (2, 6, 0))
        self.assertEqual(summary.stopped, "")

    def test_stopped_text_has_correct_small_numbers_and_a_full_stop(self):
        from leadagent.pipeline import _stopped_text
        self.assertEqual(_stopped_text("Reason", 0, 10),
                         "Reason. Stopped before the first lead; none of the 10 leads was run.")
        self.assertEqual(_stopped_text("Reason", 0, 1),
                         "Reason. Stopped before the first lead; the lead was not run.")
        self.assertEqual(_stopped_text("Reason", 9, 10),
                         "Reason. Stopped after 9 of 10 leads; the other lead was not run.")
        self.assertEqual(_stopped_text("Reason", 1, 10),
                         "Reason. Stopped after 1 of 10 leads; the other 9 leads were not run.")
        self.assertEqual(_stopped_text("Reason", 2, 10),
                         "Reason. Stopped after 2 of 10 leads; the other 8 leads were not run.")


if __name__ == "__main__":
    unittest.main()
