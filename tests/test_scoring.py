import unittest

from leadagent.scoring import parse_budget, parse_size, score_lead, tier_for


class SourceLabelTests(unittest.TestCase):
    BASE = {"budget_usd": "", "timeline": "", "role": "", "company_size": "", "message": ""}

    def test_source_keeps_its_own_case_when_unknown(self):
        reasons = score_lead(dict(self.BASE, source="Trade Show")).reasons
        self.assertIn("source 'Trade Show': +3", reasons)

    def test_known_source_is_matched_in_any_case(self):
        result = score_lead(dict(self.BASE, source="Referral"))
        self.assertIn("source 'referral': +10", result.reasons)

    def test_semicolon_in_a_source_does_not_split_the_reason(self):
        reasons = score_lead(dict(self.BASE, source="expo; booth 4")).reasons
        self.assertTrue(all(";" not in r for r in reasons))
        self.assertIn("source 'expo, booth 4': +3", reasons)


class ParsingTests(unittest.TestCase):
    def test_budget_parsing(self):
        self.assertEqual(parse_budget("$12,000"), 12000)
        self.assertEqual(parse_budget("3500"), 3500)
        self.assertEqual(parse_budget("TBD"), 0)
        self.assertEqual(parse_budget(""), 0)

    def test_budget_with_k_m_suffix_and_ranges(self):
        self.assertEqual(parse_budget("$10K"), 10000)
        self.assertEqual(parse_budget("1.5k"), 1500)
        self.assertEqual(parse_budget("2M"), 2000000)
        self.assertEqual(parse_budget("5000-10000"), 5000)
        self.assertEqual(parse_budget("USD 3,000"), 3000)
        self.assertEqual(parse_budget("10 kids"), 10)

    def test_budget_with_currency_words_millions_and_dot_thousands(self):
        for raw, expected in (("5000USD", 5000), ("12000usd", 12000), ("8,000EUR", 8000),
                              ("1 million", 1000000), ("12.000", 12000), ("1.5 thousand", 1500),
                              ("EUR 2k", 2000), ("12,000.50", 12000)):
            self.assertEqual(parse_budget(raw), expected, raw)

    def test_size_parsing(self):
        self.assertEqual(parse_size("11-50"), 11)
        self.assertEqual(parse_size("1,200"), 1200)
        self.assertEqual(parse_size(""), 0)

    def test_tier_thresholds(self):
        self.assertEqual(tier_for(70), "hot")
        self.assertEqual(tier_for(69), "warm")
        self.assertEqual(tier_for(40), "warm")
        self.assertEqual(tier_for(39), "cool")


class ScoringTests(unittest.TestCase):
    def strong_lead(self):
        return {"budget_usd": "12000", "timeline": "this month", "role": "Owner",
                "company_size": "11-50", "source": "referral",
                "message": "Can you send a quote?"}

    def test_strong_lead_scores_100_and_is_hot(self):
        result = score_lead(self.strong_lead())
        self.assertEqual(result.score, 100)
        self.assertEqual(result.tier, "hot")

    def test_weak_lead_is_cool(self):
        weak = {"budget_usd": "TBD", "timeline": "just looking", "role": "Student",
                "company_size": "1", "source": "website", "message": "Curious."}
        result = score_lead(weak)
        self.assertEqual(result.score, 20)
        self.assertEqual(result.tier, "cool")

    def test_urgent_timeline_beats_later_timeline(self):
        urgent = self.strong_lead()
        later = dict(urgent, timeline="no rush")
        self.assertGreater(score_lead(urgent).score, score_lead(later).score)

    def test_missing_fields_do_not_crash(self):
        result = score_lead({})
        self.assertEqual(result.tier, "cool")

    def test_every_component_is_explained(self):
        result = score_lead(self.strong_lead())
        self.assertEqual(len(result.reasons), 6)
        total = sum(int(r.rsplit("+", 1)[1]) for r in result.reasons)
        self.assertEqual(total, result.score)


class RuleEdgeTests(unittest.TestCase):
    BASE = {"budget_usd": "TBD", "timeline": "", "role": "", "company_size": "", "source": "",
            "message": ""}

    def reasons(self, **fields):
        return " | ".join(score_lead(dict(self.BASE, **fields)).reasons)

    def test_not_now_is_not_urgent(self):
        for text in ("not now", "Not right now", "not yet", "not urgent, exploring"):
            self.assertIn("no rush", self.reasons(timeline=text), text)
        self.assertIn("urgent timeline", self.reasons(timeline="now"))

    def test_c_level_and_partner_roles_are_decision_makers(self):
        for role in ("CTO", "CFO", "Chief Revenue Officer", "Partner", "Managing Partner"):
            self.assertIn("decision-maker", self.reasons(role=role), role)

    def test_assistant_to_the_ceo_is_not_a_decision_maker(self):
        for role in ("Assistant to the CEO", "Executive Assistant"):
            self.assertIn("other role", self.reasons(role=role), role)

    def test_intent_words_and_negations(self):
        for message in ("What are your prices?", "I need a quotation", "What does it cost?",
                        "Can we have calls this week", "Send a quote please"):
            self.assertIn("asks for price", self.reasons(message=message), message)
        for message in ("Please don't call me", "Do not call", "Please do not call me, email only",
                        "Please don\u2019t call me"):
            self.assertNotIn("asks for price", self.reasons(message=message), message)

    def test_small_budget_is_labelled_under_1000(self):
        self.assertIn("budget under 1000: +0", self.reasons(budget_usd="800"))
        self.assertIn("no usable budget: +0", self.reasons(budget_usd="TBD"))


class FinalAuditPhraseTests(unittest.TestCase):
    def reasons(self, **lead):
        return score_lead(lead).reasons

    def test_more_urgent_phrases(self):
        for phrase in ("ASAP - no later than Friday", "as soon as possible", "urgently", "immediate",
                       "right away", "2 weeks", "1-2 weeks", "30 days"):
            self.assertIn("urgent timeline: +25", self.reasons(timeline=phrase), phrase)

    def test_soon_means_one_to_six_months(self):
        for phrase in ("1 month", "3-6 months", "in 4 months", "6 months"):
            self.assertIn("timeline within a few months: +15", self.reasons(timeline=phrase), phrase)
        for phrase in ("24 months", "12 months", "18 months"):
            self.assertIn("timeline not recognised: +0", self.reasons(timeline=phrase), phrase)

    def test_later_still_means_later(self):
        self.assertIn("no rush: +5", self.reasons(timeline="maybe later this year"))
        self.assertIn("no rush: +5", self.reasons(timeline="not now"))

    def test_open_ended_and_wide_sizes_are_outside_the_target_range(self):
        for size in ("200+", "over 200", "200-500", "5000", "10-20"):
            self.assertIn("company size outside target range: +5", self.reasons(company_size=size), size)
        for size in ("11-50", "51-200", "200", "11"):
            self.assertIn("company size 11-200 (target range): +10", self.reasons(company_size=size), size)


class TimelineAndSizeTests(unittest.TestCase):
    def points(self, timeline):
        return score_lead({"timeline": timeline}).score

    def test_everyday_phrases_are_read(self):
        for phrase in ("next week", "today", "tomorrow", "within 2 weeks", "within a month"):
            self.assertIn("urgent timeline: +25", score_lead({"timeline": phrase}).reasons, phrase)
        for phrase in ("next quarter", "3-6 months", "in 2 months", "a few weeks", "next month"):
            self.assertIn("timeline within a few months: +15", score_lead({"timeline": phrase}).reasons, phrase)

    def test_sooner_never_scores_below_later(self):
        self.assertGreaterEqual(self.points("next week"), self.points("next month"))
        self.assertGreaterEqual(self.points("this month"), self.points("next quarter"))
        self.assertGreater(self.points("next month"), self.points("exploring"))

    def test_unmatched_and_blank_timeline_have_different_labels(self):
        self.assertIn("timeline not recognised: +0", score_lead({"timeline": "whenever it suits"}).reasons)
        self.assertIn("timeline unknown: +0", score_lead({"timeline": ""}).reasons)

    def test_company_size_labels(self):
        self.assertIn("company size not given: +5", score_lead({"company_size": ""}).reasons)
        self.assertIn("company size not recognised: +5", score_lead({"company_size": "a lot"}).reasons)
        self.assertIn("company size outside target range: +5", score_lead({"company_size": "5000"}).reasons)
        self.assertIn("company size 11-200 (target range): +10", score_lead({"company_size": "50"}).reasons)


if __name__ == "__main__":
    unittest.main()
