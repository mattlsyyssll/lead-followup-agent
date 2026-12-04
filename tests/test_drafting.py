import json
import unittest
from pathlib import Path

from leadagent.drafting import (SYSTEM_PROMPT, CannedClient, ClaudeClient, ModelError,
                                build_user_prompt, check_draft, parse_reply)

TEST_KEY = "TEST-KEY-NOT-REAL"
REPLIES = Path(__file__).resolve().parent.parent / "demo" / "canned_replies.json"


def api_body(text, tokens_in=11, tokens_out=7):
    return json.dumps({"content": [{"type": "text", "text": text}],
                       "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out}}).encode()


class ParseReplyTests(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(parse_reply('{"subject": "Hi", "body": "Hello"}'), ("Hi", "Hello"))

    def test_json_inside_code_fence(self):
        text = 'Here you go:\n```json\n{"subject": "Hi", "body": "Hello"}\n```'
        self.assertEqual(parse_reply(text), ("Hi", "Hello"))

    def test_not_json_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_reply("Sure! Here is an email for you.")

    def test_missing_body_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_reply('{"subject": "Hi"}')

    def test_literal_newline_inside_the_json_string_is_accepted(self):
        self.assertEqual(parse_reply('{"subject": "Hi", "body": "Line one\n\nLine two"}'),
                         ("Hi", "Line one\n\nLine two"))

    def test_text_before_and_after_the_json_is_ignored(self):
        self.assertEqual(parse_reply('Sure, here it is: {"subject": "Hi", "body": "Hello"} Hope it helps!'),
                         ("Hi", "Hello"))
        with self.assertRaises(ValueError):
            parse_reply("Sure {not json} here")


class CheckDraftTests(unittest.TestCase):
    def test_clean_draft_has_no_flags(self):
        self.assertEqual(check_draft("Hello", "Thanks for your note. Can we talk this week?"), [])

    def test_flags_discount_link_price_guarantee(self):
        self.assertIn("mentions a discount", check_draft("x", "We offer a 90% discount"))
        self.assertIn("contains a link", check_draft("x", "See https://example.com"))
        self.assertIn("quotes a price", check_draft("x", "It costs $500 per month"))
        self.assertIn("makes a guarantee", check_draft("x", "We guarantee results"))

    def test_flags_overlong_body(self):
        self.assertTrue(check_draft("x", "word " * 200))


class CannedClientTests(unittest.TestCase):
    def test_known_lead_gets_its_own_reply(self):
        client = CannedClient(REPLIES)
        lead = {"lead_id": "L003", "name": "Amara Okafor", "company": "Bluebird Bakery"}
        reply = client.complete(SYSTEM_PROMPT, build_user_prompt(lead, "warm"))
        subject, _ = parse_reply(reply.text)
        self.assertIn("Bluebird", subject)

    def test_other_file_with_same_lead_id_does_not_get_the_sample_reply(self):
        client = CannedClient(REPLIES)
        lead = {"lead_id": "L001", "name": "John Carter", "company": "Carter Roofing"}
        body = parse_reply(client.complete(SYSTEM_PROMPT, build_user_prompt(lead, "hot")).text)[1]
        self.assertTrue(body.startswith("Hi John,"))
        self.assertNotIn("Harbor Light", body)
        self.assertNotIn("Priya", body)
        self.assertIn("[Demo template", body)

    def test_unknown_lead_gets_generic_reply_with_first_name(self):
        client = CannedClient(REPLIES)
        lead = {"lead_id": "NEW1", "name": "Test Lead"}
        reply = client.complete(SYSTEM_PROMPT, build_user_prompt(lead, "cool"))
        self.assertIn("Hi Test,", parse_reply(reply.text)[1])


class ClaudeClientTests(unittest.TestCase):
    def test_missing_key_is_a_clear_error(self):
        import os
        saved = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            with self.assertRaises(ModelError) as ctx:
                ClaudeClient()
            self.assertIn("ANTHROPIC_API_KEY", str(ctx.exception))
        finally:
            if saved is not None:
                os.environ["ANTHROPIC_API_KEY"] = saved

    def test_success_returns_text_and_usage_and_sends_expected_request(self):
        seen = {}

        def transport(url, headers, body):
            seen.update(url=url, headers=headers, body=json.loads(body))
            return 200, {}, api_body('{"subject":"S","body":"B"}', 120, 40)

        client = ClaudeClient(api_key=TEST_KEY, model="test-model", transport=transport)
        completion = client.complete("sys", "usr")
        self.assertEqual(completion.input_tokens, 120)
        self.assertEqual(completion.output_tokens, 40)
        self.assertEqual(seen["body"]["model"], "test-model")
        self.assertEqual(seen["body"]["system"], "sys")
        self.assertEqual(seen["headers"]["x-api-key"], TEST_KEY)
        self.assertTrue(seen["url"].startswith("https://api.anthropic.com/"))

    def test_key_is_not_exposed_by_repr(self):
        client = ClaudeClient(api_key=TEST_KEY, transport=lambda *a: (200, {}, b"{}"))
        self.assertNotIn(TEST_KEY, repr(client))

    def test_server_error_is_retryable_with_retry_after(self):
        client = ClaudeClient(api_key=TEST_KEY, transport=lambda *a: (529, {"Retry-After": "3"}, b""),
                              sleep=lambda seconds: None)
        with self.assertRaises(ModelError) as ctx:
            client.complete("s", "u")
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.retry_after, 3.0)

    def test_api_error_message_is_kept(self):
        body = json.dumps({"error": {"type": "x", "message": "model: claude-nope\nnot found"}}).encode()
        client = ClaudeClient(api_key=TEST_KEY, transport=lambda *a: (404, {}, body))
        with self.assertRaises(ModelError) as ctx:
            client.complete("s", "u")
        self.assertEqual(str(ctx.exception), "model API returned HTTP 404: model: claude-nope not found")

    def test_bad_request_is_not_retryable(self):
        client = ClaudeClient(api_key=TEST_KEY, transport=lambda *a: (400, {}, b""))
        with self.assertRaises(ModelError) as ctx:
            client.complete("s", "u")
        self.assertFalse(ctx.exception.retryable)

    def test_timeout_while_reading_is_a_model_error_not_a_crash(self):
        import socket
        from unittest import mock
        from leadagent import drafting
        with mock.patch.object(drafting.urllib.request, "urlopen", side_effect=socket.timeout("timed out")):
            client = ClaudeClient(api_key=TEST_KEY, sleep=lambda seconds: None)
            with self.assertRaises(ModelError) as ctx:
                client.complete("s", "u")
        self.assertTrue(ctx.exception.retryable)

    def test_dropped_connection_is_a_model_error(self):
        import http.client
        from unittest import mock
        from leadagent import drafting
        with mock.patch.object(drafting.urllib.request, "urlopen",
                               side_effect=http.client.RemoteDisconnected("closed")):
            with self.assertRaises(ModelError):
                ClaudeClient(api_key=TEST_KEY, sleep=lambda seconds: None).complete("s", "u")

    def test_reply_that_is_not_the_expected_shape_is_a_model_error(self):
        for raw in (b"<html>gateway</html>", b"[1, 2]", b'{"content": 5}'):
            client = ClaudeClient(api_key=TEST_KEY, transport=lambda *a, raw=raw: (200, {}, raw))
            with self.assertRaises(ModelError):
                client.complete("s", "u")

    def test_rejected_key_message_says_to_check_the_key(self):
        client = ClaudeClient(api_key=TEST_KEY, transport=lambda *a: (401, {}, b""))
        with self.assertRaises(ModelError) as ctx:
            client.complete("s", "u")
        self.assertIn("ANTHROPIC_API_KEY", str(ctx.exception))
        self.assertNotIn(TEST_KEY, str(ctx.exception))

    def test_key_with_trailing_newline_is_cleaned(self):
        seen = {}

        def transport(url, headers, body):
            seen.update(headers)
            return 200, {}, api_body('{"subject":"S","body":"B"}', 1, 1)

        ClaudeClient(api_key=TEST_KEY + "\n", transport=transport).complete("s", "u")
        self.assertEqual(seen["x-api-key"], TEST_KEY)

    def scripted(self, statuses, headers=None):
        """A client whose transport returns the given statuses in order; records sleeps."""
        calls, waits = [], []

        def transport(url, hdrs, body):
            status = statuses[min(len(calls), len(statuses) - 1)]
            calls.append(status)
            if status == 200:
                return 200, {}, api_body('{"subject":"S","body":"B"}', 7, 3)
            return status, headers or {}, b""

        return ClaudeClient(api_key=TEST_KEY, transport=transport, sleep=waits.append), calls, waits

    def test_429_then_success_is_retried_with_backoff(self):
        client, calls, waits = self.scripted([429, 200])
        self.assertEqual(client.complete("s", "u").input_tokens, 7)
        self.assertEqual((calls, waits), ([429, 200], [1.0]))

    def test_500_twice_then_success_uses_all_three_tries(self):
        client, calls, waits = self.scripted([500, 503, 200])
        client.complete("s", "u")
        self.assertEqual((len(calls), waits), (3, [1.0, 2.0]))

    def test_retries_stop_after_three_tries(self):
        client, calls, waits = self.scripted([429])
        with self.assertRaises(ModelError) as ctx:
            client.complete("s", "u")
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(waits), 2)
        self.assertEqual(ctx.exception.status, 429)

    def test_retry_after_header_is_honoured_and_capped(self):
        client, _, waits = self.scripted([429, 200], headers={"retry-after": "4"})
        client.complete("s", "u")
        self.assertEqual(waits, [4.0])
        client, _, waits = self.scripted([429, 200], headers={"Retry-After": "3600"})
        client.complete("s", "u")
        self.assertEqual(waits, [30.0])
        client, _, waits = self.scripted([429, 200], headers={"Retry-After": "nan"})
        client.complete("s", "u")
        self.assertEqual(waits, [1.0])

    def test_client_errors_are_not_retried(self):
        for status in (400, 401, 403, 404):
            client, calls, waits = self.scripted([status])
            with self.assertRaises(ModelError):
                client.complete("s", "u")
            self.assertEqual((len(calls), waits), (1, []))

    def test_network_error_is_retried(self):
        from unittest import mock
        from leadagent import drafting
        waits = []
        with mock.patch.object(drafting.urllib.request, "urlopen", side_effect=OSError("reset")):
            with self.assertRaises(ModelError):
                ClaudeClient(api_key=TEST_KEY, sleep=waits.append).complete("s", "u")
        self.assertEqual(waits, [1.0, 2.0])


class MoreRiskyPhrasesTests(unittest.TestCase):
    def test_more_ways_to_say_discount_or_price_are_held(self):
        cases = {"half price": "We can do half price for you.",
                 "at no cost": "The first audit is at no cost.",
                 "costs 500 a month": "It costs 500 a month.",
                 "price colon": "Price: 500",
                 "waive fee": "We can waive the setup fee.",
                 "on us": "Your first month is on us.",
                 "no extra charge": "At no extra charge."}
        for name, text in cases.items():
            self.assertTrue(check_draft("Hello", text), name)

    def test_ordinary_sentences_stay_clean(self):
        for text in ("Can we talk this week about how enquiries reach you?",
                     "Thanks for the introduction. I will send a short plan.",
                     "That costs us nothing to check and takes ten minutes."):
            self.assertEqual(check_draft("Hello", text), [], text)


class DraftCheckTests(unittest.TestCase):
    RISKY_TEXT = {
        "calendly link": ("Book here: calendly.com/me. 50 percent off, EUR 400.", ["link", "discount", "price"]),
        "ninety percent off": ("We can do ninety percent off.", ["discount"]),
        "% off": ("Take 20% off today.", ["discount"]),
        "save 90%": ("You can save 90% this year.", ["discount"]),
        "save 90": ("Save 90 on setup.", ["discount"]),
        "free": ("The first month is free.", ["discount"]),
        "no charge": ("There is no charge for the pilot.", ["discount"]),
        "complimentary": ("A complimentary review.", ["discount"]),
        "coupon": ("Use this coupon.", ["discount"]),
        "promo": ("Promo code inside.", ["discount"]),
        "euro sign": ("It costs \u20ac500.", ["price"]),
        "pound sign": ("It costs \u00a3500.", ["price"]),
        "USD prefix": ("It costs USD 500.", ["price"]),
        "500 euros": ("It costs 500 euros.", ["price"]),
        "500 usd": ("It costs 500 usd.", ["price"]),
        "per month": ("It is 1,200 per month.", ["price"]),
        "slash month": ("It is 99/month.", ["price"]),
        "dollar": ("It is $500.", ["price"]),
        "bit.ly": ("See bit.ly/x for times.", ["link"]),
        "bare domain": ("Visit example.com/book.", ["link"]),
        "https": ("See https://x.test/a.", ["link"]),
        "mailto": ("Write to mailto:me@x.test.", ["link"]),
        "money-back": ("It has a money-back period.", ["guarantee"]),
        "money back": ("You get your money back.", ["guarantee"]),
        "risk-free": ("A risk-free trial.", ["guarantee"]),
        "100% satisfaction": ("100% satisfaction.", ["guarantee"]),
        "promise": ("I promise a reply.", ["guarantee"]),
        "guarantee": ("We guarantee results.", ["guarantee"]),
        "warranty": ("Includes a warranty.", ["guarantee"]),
        "full-width 90%": ("\uff19\uff10\uff05 off", ["discount"]),
        "capitals": ("FREE TRIAL", ["discount"]),
    }

    def test_every_risky_variant_is_held(self):
        for label, (text, kinds) in self.RISKY_TEXT.items():
            flags = " ".join(check_draft("Hello", "Hi Sam,\n\n" + text + "\n\n[Your name]"))
            for kind in kinds:
                self.assertIn({"link": "link", "discount": "discount", "price": "price",
                               "guarantee": "guarantee"}[kind], flags, label)
            self.assertTrue(flags, label)

    def test_risky_words_in_the_subject_are_held(self):
        self.assertTrue(check_draft("Free audit", "Hi Sam,\n\n[Your name]"))

    def test_plain_friendly_text_is_not_held(self):
        for text in ("Feel free to reply with a time.", "Thanks for the note. Do you have 15 minutes this week?",
                     "I can show how it saves time for your team.", "We kick off next month."):
            self.assertEqual(check_draft("Following up", "Hi Sam,\n\n" + text + "\n\n[Your name]"), [], text)

    def test_only_the_expected_demo_draft_is_held(self):
        import json as _json
        held = [key for key, entry in _json.loads(REPLIES.read_text(encoding="utf-8")).items()
                if check_draft(entry["subject"], entry["body"])]
        self.assertEqual(held, ["L009"])

    def test_lead_message_is_cut_at_2000_characters_in_the_prompt(self):
        prompt = build_user_prompt({"lead_id": "A", "message": "x" * 5000}, "hot")
        self.assertLess(len(prompt), 2400)


class GreetingTests(unittest.TestCase):
    def test_first_name_drops_punctuation_and_keeps_letters(self):
        from leadagent.drafting import first_name
        cases = {"Smith, Zo\u00eb": "Zo\u00eb", "Zo\u00eb": "Zo\u00eb", "Ana-Mar\u00eda L\u00f3pez": "Ana-Mar\u00eda",
                 "O'Brien, Pat": "Pat", "Smith, Jr.": "Smith", "MR SMITH": "there", "Mr Smith": "there",
                 "PRIYA RAMAN": "Priya", "Dr. Jane": "there", "Ms. Anna Berg": "Anna", "\u674e\u660e": "\u674e\u660e", "Dr. Jane Roe": "Jane",
                 '"Sam" Ortiz': "Sam", "(Kim)": "Kim", "...": "there", "": "there", "  ": "there",
                 "J\u00fcrgen;": "J\u00fcrgen", "1234": "there"}
        for name, expected in cases.items():
            self.assertEqual(first_name(name), expected, name)

    def test_canned_greeting_has_no_double_punctuation_or_spaces(self):
        client = CannedClient(REPLIES)
        for name in ("Smith, Zo\u00eb", "Pat,", "Ana  Mar\u00eda", "\u674e\u660e", "'Q'"):
            lead = {"lead_id": "NEW", "name": name}
            body = parse_reply(client.complete(SYSTEM_PROMPT, build_user_prompt(lead, "cool")).text)[1]
            greeting = body.split("\n")[0]
            self.assertRegex(greeting, r"^Hi [^\W\d_][^\s,]*,$")
            self.assertNotIn("  ", body)
            self.assertNotIn(",,", body)


class FalseHoldTests(unittest.TestCase):
    def test_harmless_sentences_are_not_held(self):
        for text in ("Are you free on Thursday?", "Feel free to reply with a time.",
                     "I can take this off your plate.", "That sounds promising.",
                     "How many enquiries arrive per week?", "You could save 5 hours a week.",
                     "We reply to 100% of enquiries within a day.", "About 20 minutes per week of your time."):
            self.assertEqual(check_draft("Hello", "Hi Sam,\n\n" + text + "\n\n[Your name]"), [], text)

    def test_the_risky_versions_are_still_held(self):
        for text in ("We offer a 90% discount.", "Take 20% off.", "Save 20% today.", "Save $500 this year.",
                     "The first month is free.", "A free trial is included.", "It is free of charge.",
                     "I promise a reply by Friday.", "We guarantee results.", "It costs $500 per month.",
                     "That is 500 a month, 20 dollars per user.", "Price: 500.", "Your first month is on us.",
                     "We can waive the setup fee.", "Save 90 on setup."):
            self.assertTrue(check_draft("Hello", "Hi Sam,\n\n" + text + "\n\n[Your name]"), text)

    def test_free_in_a_question_about_time_is_not_a_discount(self):
        for text in ("Are you free for a call on Thursday?", "Would you be free for a 15-minute call?",
                     "I am free to talk any day this week."):
            self.assertEqual(check_draft("Hello", "Hi Sam,\n\n" + text + "\n\n[Your name]"), [], text)
        for text in ("It is free for the first month.", "The setup is free for 30 days.", "Free first month.",
                     "A free first month for you."):
            self.assertTrue(check_draft("Hello", "Hi Sam,\n\n" + text + "\n\n[Your name]"), text)

    def test_reductions_and_total_prices_are_held_and_nearby_sentences_are_not(self):
        for text in ("That is a 90% reduction.", "We can do it at 90% less.", "I can lower the price.",
                     "The cost is 500.", "Total: 4,500", "The total will be 4500.", "It costs you nothing."):
            self.assertTrue(check_draft("Hello", "Hi Sam,\n\n" + text + "\n\n[Your name]"), text)
        for text in ("It costs us nothing to check.", "How much does a lost lead cost you?",
                     "We cut reply times by 50%.", "Can I take this off your plate?", "That sounds promising.",
                     "How many enquiries per week?", "You could save 5 hours.", "We answer 100% of enquiries."):
            self.assertEqual(check_draft("Hello", "Hi Sam,\n\n" + text + "\n\n[Your name]"), [], text)

    def test_guarantee_words(self):
        for text in ("We offer 100% satisfaction.", "I promise a reply.", "Includes a warranty."):
            self.assertIn("makes a guarantee", check_draft("Hello", text), text)
        for text in ("No promises, but we will try.", "We handle warranty claims for you.",
                     "Do you use Booking.com for reservations?"):
            self.assertEqual(check_draft("Hello", "Hi Sam,\n\n" + text + "\n\n[Your name]"), [], text)

    def test_links_need_a_path_a_shortener_or_an_unfamiliar_domain(self):
        for text in ("Book at calendly.com/me", "Use bit.ly/x", "See example.com/book", "Visit acme.com",
                     "Go to www.booking.com", "Open https://booking.com/x"):
            self.assertIn("contains a link", check_draft("Hello", text), text)

    def test_network_error_shows_the_reason_not_the_wrapper(self):
        import urllib.error
        from unittest import mock
        from leadagent import drafting
        err = urllib.error.URLError("[Errno 8] nodename nor servname provided, or not known")
        with mock.patch.object(drafting.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(ModelError) as ctx:
                ClaudeClient(api_key=TEST_KEY, sleep=lambda s: None).complete("s", "u")
        self.assertEqual(str(ctx.exception), "network error: [Errno 8] nodename nor servname provided, or not known")
        self.assertTrue(ctx.exception.network)

    def test_long_drafts_are_held(self):
        self.assertIn("longer than 160 words", check_draft("Hello", "word " * 161))


if __name__ == "__main__":
    unittest.main()
