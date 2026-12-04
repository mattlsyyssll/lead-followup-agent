import csv
import json
import re
import tempfile
import unittest
from pathlib import Path

import contextlib
import io

from leadagent.drafting import CannedClient
from leadagent import __main__ as cli
from leadagent.pipeline import RESULT_FIELDS, run
from leadagent.report import _when, plain_reason, render_report

ROOT = Path(__file__).resolve().parent.parent
LEADS = ROOT / "demo" / "sample_leads.csv"
REPLIES = ROOT / "demo" / "canned_replies.json"
FIXED = lambda: "2026-01-01T00:00:00Z"  # noqa: E731


def row(**kw):
    base = {f: "" for f in RESULT_FIELDS}
    base.update(kw)
    return base


class FakeClient:
    def __init__(self, reply):
        self.reply = reply

    def complete(self, system, user):
        from leadagent.drafting import Completion
        return Completion(self.reply, 5, 5)


def csv_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


class ReportIsWrittenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        run(LEADS, self.out, CannedClient(REPLIES), clock=FIXED)
        self.page = (self.out / "report.html").read_text(encoding="utf-8")

    def test_report_is_written_next_to_the_csv_files(self):
        self.assertTrue((self.out / "report.html").exists())
        self.assertTrue((self.out / "results.csv").exists())
        self.assertTrue(self.page.startswith("<!doctype html>"))

    def test_every_lead_in_results_csv_is_on_the_page(self):
        rows = csv_rows(self.out / "results.csv")
        self.assertEqual(len(rows), 10)
        for r in rows:
            self.assertIn('id="lead-%s"' % r["lead_id"], self.page, r["lead_id"])
            if r["email"]:
                self.assertIn(r["email"], self.page)

    def test_run_totals_match_the_demo_counts(self):
        for label, count in (("Leads read", 10), ("Drafted", 7), ("Held for review", 1),
                             ("Skipped", 2), ("Errors", 0)):
            self.assertRegex(self.page, r"<dt>%s</dt><dd>%d</dd>" % (label, count))
        self.assertIn(">7</span>", self.page)
        self.assertIn("of 10 leads have a", self.page)

    def test_held_draft_is_flagged_with_its_reason(self):
        held = [r for r in csv_rows(self.out / "results.csv") if r["status"] == "needs_review"]
        self.assertEqual(len(held), 1)
        article = re.search(r'<article class="lead" id="lead-%s"[^>]*>.*?</article>' % held[0]["lead_id"],
                            self.page, re.S).group(0)
        self.assertIn("Held for review", article)
        self.assertIn("Mentions a discount", article)
        self.assertIn("<mark>", article)
        self.assertEqual(self.page.count('class="flag"'), 1)

    def test_skipped_leads_show_their_reasons(self):
        self.assertIn("Skipped: missing or invalid email", self.page)
        self.assertIn("Skipped: duplicate email, already handled above", self.page)

    def test_page_is_one_self_contained_file(self):
        self.assertNotRegex(self.page, r"<script|<link |@import|https?://|<img|url\(")
        self.assertIn("prefers-color-scheme: dark", self.page)
        self.assertIn("@media print", self.page)
        self.assertIn('name="viewport"', self.page)

    def test_page_holds_no_absolute_local_path(self):
        self.assertNotIn(str(ROOT), self.page)
        self.assertNotIn("/Users/", self.page)
        self.assertIn("Demo run · 10 sample leads · ", self.page)

    def test_report_is_written_on_every_run_including_a_stopped_run(self):
        def transport(url, headers, body):
            return 401, {}, b'{"error": {"message": "bad key"}}'
        from leadagent.drafting import ClaudeClient
        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp), ClaudeClient(api_key="TEST-KEY-NOT-REAL", transport=transport), clock=FIXED)
            page = (Path(tmp) / "report.html").read_text(encoding="utf-8")
            self.assertIn("The run stopped early", page)
            self.assertIn("Live run", page)
            self.assertNotIn("TEST-KEY-NOT-REAL", page)


class ReportEscapingTests(unittest.TestCase):
    def test_html_in_lead_text_is_escaped(self):
        evil = '<script>alert(1)</script>'
        rows = [row(lead_id='L1"><b>', name=evil, email="a@example.com", company="<img src=x onerror=1>",
                    score="50", tier="warm", status="drafted", subject="<i>Hi</i>",
                    body="<script>alert(2)</script>\n\nSecond & last", score_reasons="<u>x</u>: +5"),
                row(lead_id="L2", name="x", email="<bad>", status="skipped", notes="<script>no</script>")]
        page = render_report(rows, source="<leads>.csv", generated="<now>", tokens="<t>", stopped="<stop>")
        self.assertNotRegex(page, r"<script(?! )|<img|<b>|<i>|<u>|<bad>|<leads>|<now>|<stop>")
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn("Second &amp; last", page)
        self.assertEqual(page.count("<script"), 0)

    def test_marked_words_in_a_held_draft_are_escaped_too(self):
        rows = [row(lead_id="L1", name="n", email="a@example.com", score="90", tier="hot",
                    status="needs_review", notes="mentions a discount", subject="A discount <b>",
                    body="Take a 90% discount <script>")]
        page = render_report(rows)
        self.assertIn("<mark>discount</mark>", page)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)


class PlainWordsTests(unittest.TestCase):
    def test_scoring_labels_become_plain_words(self):
        cases = {"budget >= 10000": "Budget $10,000 or more", "budget >= 3000": "Budget $3,000 or more",
                 "source 'referral'": "Came by referral", "source 'webinar'": "Joined a webinar",
                 "company size 11-200 (target range)": "Company size in the 11-200 target range",
                 "source 'Trade show'": "Came from: Trade show",
                 "message asks for price, demo or call": "Asked for a price, demo or call",
                 "decision-maker role": "Decision-maker", "urgent timeline": "Wants it soon",
                 "no usable budget": "No budget given", "something new": "something new"}
        for label, plain in cases.items():
            self.assertEqual(plain_reason(label), plain)

    def test_report_shows_plain_reasons_while_the_csv_keeps_the_original_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp), CannedClient(REPLIES), clock=FIXED)
            page = (Path(tmp) / "report.html").read_text(encoding="utf-8")
            csv_text = (Path(tmp) / "results.csv").read_text(encoding="utf-8")
        self.assertIn("Budget $10,000 or more", page)
        self.assertIn("Came by referral", page)
        self.assertNotIn("budget &gt;= 10000", page)
        self.assertNotIn("source &#x27;referral&#x27;", page)
        self.assertIn("budget >= 10000: +30", csv_text)

    def test_date_and_header_line_are_readable(self):
        self.assertEqual(_when("2026-12-03T22:16:24Z"), "3 Dec 2026, 22:16 UTC")
        self.assertEqual(_when("not a date"), "not a date")
        page = render_report([row(lead_id="L1", name="n", email="a@example.com", status="drafted",
                                  score="10", tier="cool", subject="s", body="b")],
                             mode="demo", source="sample_leads.csv", generated="2026-12-03T22:16:24Z")
        self.assertIn("Demo run · 1 sample lead · 3 Dec 2026, 22:16 UTC", page)
        self.assertNotIn("2026-12-03T22", page)

    def test_lead_ids_are_not_visible_text_but_stay_in_a_data_attribute(self):
        page = render_report([row(lead_id="L777", name="n", email="a@example.com", status="drafted",
                                  score="10", tier="cool", subject="s", body="b"),
                              row(lead_id="L778", name="m", status="skipped", notes="missing or invalid email")])
        self.assertEqual(len(re.findall(r">[^<]*L77[78][^<]*<", page)), 0)
        self.assertIn('data-lead="L777"', page)
        self.assertIn('data-lead="L778"', page)
        self.assertNotIn('title="Lead', page)

    def test_each_tier_gets_one_heading(self):
        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp), CannedClient(REPLIES), clock=FIXED)
            page = (Path(tmp) / "report.html").read_text(encoding="utf-8")
        heads = re.findall(r'class="tier-break"><span>(\w+)</span><span class="tier-count">([^<]+)<', page)
        self.assertEqual(heads, [("HOT", "4 leads"), ("WARM", "3 leads"), ("COOL", "1 lead")])
        self.assertIn("Why this score", page)


class MarkingTests(unittest.TestCase):
    def test_the_whole_matched_phrase_is_marked_once(self):
        rows = [row(lead_id="L1", name="n", email="a@example.com", score="90", tier="hot",
                    status="needs_review", notes="mentions a discount",
                    subject="Your quote and a 90% discount", body="I can offer you a 90% discount today.")]
        page = render_report(rows)
        self.assertEqual(page.count("<mark>90% discount</mark>"), 2)
        self.assertNotIn("<mark>%</mark>", page)


class MarkCoverageTests(unittest.TestCase):
    def _marks(self, body):
        rows = [row(lead_id="L1", name="n", email="a@example.com", score="90", tier="hot", status="needs_review",
                    notes="flagged", subject="Hello", body=body)]
        page = render_report(rows)
        return re.findall(r"<mark>(.*?)</mark>", page)

    def test_capitals_and_inflections_are_marked_like_the_check_sees_them(self):
        self.assertEqual(self._marks("Guaranteed results"), ["Guaranteed"])
        self.assertEqual(self._marks("A FREE trial today"), ["FREE trial"])
        self.assertEqual(self._marks("A DISCOUNT for you"), ["DISCOUNT"])
        self.assertEqual(self._marks("See Acme.COM now"), ["Acme.COM"])

    def test_a_price_is_marked_with_its_whole_number(self):
        marks = self._marks("The setup is simple. Price is $500 today.")
        self.assertIn("Price is $500", marks)
        self.assertNotIn("$5", marks)

    def test_every_held_draft_in_the_risky_list_has_a_mark(self):
        for text in ("half price", "at no cost", "It costs 500 a month", "Price: 500", "We waive the setup fee",
                     "first month is on us"):
            self.assertTrue(self._marks(text), text)


class StoppedRunPageTests(unittest.TestCase):
    ROWS = [row(lead_id="L1", name="A", email="a@example.com", score="80", tier="hot", status="drafted",
                subject="s", body="b"),
            row(lead_id="L2", name="B", email="b@example.com", status="not_run",
                notes="not run: API key rejected")]

    def test_not_run_only_page_does_not_blame_the_csv_and_the_legend_has_not_run(self):
        page = render_report(self.ROWS, stopped="Model API returned HTTP 401. Stopped after 1 of 2 leads; "
                                                "the other 1 were not run")
        self.assertIn("Not run: API key rejected", page)
        self.assertIn("Leads that were not run were never tried. Run again once the stop reason is fixed.", page)
        self.assertRegex(page, r'class="s-not_run"></i><span>Not run</span>')

    def test_skipped_page_still_points_at_the_csv(self):
        page = render_report([row(lead_id="L1", name="A", status="skipped", notes="missing or invalid email")])
        self.assertIn("Skipped leads have a problem in your CSV", page)
        self.assertNotIn("were never tried", page)

    def test_lede_only_tells_you_to_read_drafts_when_there_are_drafts(self):
        none = render_report([row(lead_id="L1", name="A", status="skipped", notes="x")])
        some = render_report(self.ROWS)
        self.assertNotIn("Read each draft", none)
        self.assertIn("Read each draft", some)


class BarAndIdsTests(unittest.TestCase):
    def test_bar_has_one_segment_per_status_however_many_leads(self):
        rows = [row(lead_id="L%d" % i, name="n", email="n%d@example.com" % i, score="10", tier="cool",
                    status="drafted", subject="s", body="b") for i in range(1000)]
        rows += [row(lead_id="S%d" % i, status="skipped", notes="x") for i in range(300)]
        page = render_report(rows)
        bar = re.search(r'<ul class="bar".*?</ul>', page, re.S).group(0)
        self.assertEqual(len(re.findall("<li ", bar)), 2)
        self.assertIn('style="flex-grow:1000"', bar)
        self.assertIn('style="flex-grow:300"', bar)

    def test_ids_stay_unique_when_lead_ids_collide_after_cleaning(self):
        rows = [row(lead_id="A B", name="n", email="a@example.com", score="10", tier="cool", status="drafted",
                    subject="s", body="b"),
                row(lead_id="A-B", name="m", email="b@example.com", score="9", tier="cool", status="drafted",
                    subject="s", body="b"),
                row(lead_id="A-B", name="k", status="skipped", notes="x")]
        page = render_report(rows)
        ids = re.findall(r'<(?:article|li)[^>]* id="([^"]+)"', page)
        ids += re.findall(r'<p class="why-label" id="([^"]+)"', page)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(re.findall(r'<article class="lead" id="', page)), 2)


class PrintTests(unittest.TestCase):
    def test_print_keeps_the_two_column_lead_layout(self):
        page = render_report([])
        printed = page[page.index("@media print"):]
        self.assertIn('grid-template-areas: "side main" "reasons main"', printed)


class SenderTests(unittest.TestCase):
    def _page(self, **kw):
        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp), CannedClient(REPLIES), clock=FIXED, **kw)
            return ((Path(tmp) / "report.html").read_text(encoding="utf-8"),
                    (Path(tmp) / "results.csv").read_text(encoding="utf-8-sig"))

    def test_demo_default_sender_replaces_the_placeholder_in_the_report_only(self):
        page, csv_text = self._page()
        self.assertIn("Alex from Your Company", page)
        self.assertNotIn("[Your name]", page)
        self.assertIn("[Your name]", csv_text)

    def test_sender_option_is_used_and_escaped(self):
        page, _ = self._page(sender="Sam <b>& Co")
        self.assertIn("Sam &lt;b&gt;&amp; Co", page)
        self.assertNotIn("Alex from Your Company", page)

    def test_command_line_option_reaches_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["--demo", "--out", tmp, "--sender", "Dana from Northwind"])
            page = (Path(tmp) / "report.html").read_text(encoding="utf-8")
        self.assertIn("Dana from Northwind", page)

    def test_live_run_without_sender_keeps_the_placeholder(self):
        reply = json.dumps({"subject": "Hi", "body": "Thanks.\n\n[Your name]"})
        with tempfile.TemporaryDirectory() as tmp:
            run(LEADS, Path(tmp), FakeClient(reply), clock=FIXED, limit=1)
            page = (Path(tmp) / "report.html").read_text(encoding="utf-8")
        self.assertIn("[Your name]", page)


class ReportEdgeCaseTests(unittest.TestCase):
    def test_non_ascii_names_and_text_survive_the_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            leads = Path(tmp) / "leads.csv"
            leads.write_text("name,email,company\nZoë Müller,zoe@example.com,Café Ünïcode\n"
                             "李小龙,li@example.org,北京公司\n", encoding="utf-8")
            out = Path(tmp) / "out"
            reply = json.dumps({"subject": "Grüße für Zoë", "body": "Hallo Zoë,\n\nDanke — 谢谢"})
            run(leads, out, FakeClient(reply), clock=FIXED)
            page = (out / "report.html").read_text(encoding="utf-8")
            for text in ("Zoë Müller", "Café Ünïcode", "李小龙", "北京公司", "Grüße für Zoë", "谢谢"):
                self.assertIn(text, page)
            self.assertIn('charset="utf-8"', page)

    def test_empty_run_writes_a_page_with_a_next_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            leads = Path(tmp) / "leads.csv"
            leads.write_text("name,email\n", encoding="utf-8")
            out = Path(tmp) / "out"
            summary = run(leads, out, FakeClient("{}"), clock=FIXED)
            self.assertEqual(summary.total, 0)
            page = (out / "report.html").read_text(encoding="utf-8")
            self.assertIn("No leads to show", page)
            self.assertIn("at least one lead", page)
            self.assertRegex(page, r"<dt>Leads read</dt><dd>0</dd>")
            self.assertNotIn('class="lead"', page)

    def test_error_and_not_run_leads_are_still_listed(self):
        rows = [row(lead_id="L1", name="A", email="a@example.com", score="40", tier="warm",
                    status="error", notes="model call failed: boom"),
                row(lead_id="L2", name="B", email="b@example.com", status="not_run",
                    notes="not run: API key rejected")]
        page = render_report(rows)
        self.assertIn("No draft was written. Model call failed: boom", page)
        self.assertIn("Not run: API key rejected", page)
        self.assertNotIn("Not run: not run", page)
        self.assertIn('id="lead-L1"', page)
        self.assertIn('id="lead-L2"', page)

    def test_three_digit_figure_uses_the_smaller_size(self):
        rows = [row(lead_id="L%d" % i, name="n%d" % i, email="n%d@example.com" % i, score="10",
                    tier="cool", status="drafted", subject="s", body="b") for i in range(100)]
        page = render_report(rows)
        self.assertIn('class="figure wide" id="figure">100<', page)


class PrintAndAccessibilityTests(unittest.TestCase):
    def test_print_keeps_background_colours(self):
        page = render_report([])
        printed = page[page.index("@media print"):]
        self.assertIn("print-color-adjust: exact", printed)
        self.assertIn("-webkit-print-color-adjust: exact", printed)
        for selector in (".bar li", ".key i", ".meter i", "mark", ".flag", ".tier-hot"):
            self.assertIn(selector, printed)

    def test_rank_uses_hidden_text_not_an_aria_label_on_a_paragraph(self):
        page = render_report([row(lead_id="L1", name="n", email="a@example.com", score="10", tier="cool",
                                  status="drafted", subject="s", body="b")])
        self.assertIn('<p class="rank num"><span class="sr">Rank </span>1</p>', page)
        self.assertNotIn("aria-label=\"Rank", page)

    def test_new_scoring_labels_read_plainly(self):
        self.assertEqual(plain_reason("timeline not recognised"), "Timeline not recognised")
        self.assertEqual(plain_reason("company size not given"), "Company size not given")


if __name__ == "__main__":
    unittest.main()
