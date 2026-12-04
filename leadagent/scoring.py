"""Rule-based lead scoring. Deterministic, explainable, no model call."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List

URGENT = re.compile(r"\b(asap|as soon as possible|urgently|urgent|immediate|immediately|right away|now|today|"
                    r"tonight|tomorrow|this month|this week|next week|"
                    r"(?:within|in) (?:a|an|one|\d+|\w+) (?:day|days|week|weeks)|within (?:a|the) month|"
                    r"[1-4](?:\s*-\s*[1-4])?\s+weeks?|"
                    r"(?:[1-9]|[12]\d|3[01])(?:\s*-\s*(?:[1-9]|[12]\d|3[01]))?\s+days?|"
                    r"end of (?:the |this )?(?:week|month))\b", re.I)
SOON = re.compile(r"\b(this quarter|next quarter|next month|1-3 months|3-6 months|few months|couple of months|"
                  r"q[1-4]|(?:a )?few weeks|couple of weeks|"
                  r"[1-6](?:\s*-\s*[1-6])?\s+months?|"
                  r"end of (?:the |this )?quarter)\b", re.I)
# checked before URGENT, so "not now" is not read as urgent
LATER = re.compile(r"\b((?<!no )(?<!not )later|exploring|next year|no rush|just looking|not (right )?now|not yet|"
                   r"not urgent|nothing urgent)\b", re.I)
NOT_SENIOR = re.compile(r"\b(assistant to|(executive|personal|virtual|administrative) assistant|"
                        r"secretary|intern)\b", re.I)
SENIOR = re.compile(r"\b(owner|founder|co-founder|cofounder|ceo|coo|cto|cfo|cio|cmo|cpo|chief|"
                    r"director|head|vp|president|partner|managing partner|proprietor)\b", re.I)
MANAGER = re.compile(r"\b(manager|lead|principal)\b", re.I)
INTENT = re.compile(r"\b(price|prices|pricing|quote|quotes|quotation|quotations|cost|costs|how much|"
                    r"demo|demos|call|calls|trial|buy|purchase|proposal|estimate)\b", re.I)
# "please don't call me" is not a request for a call
NO_CONTACT = re.compile(r"\b(don'?t|do not|dont|never|no need to|not)\s+(\w+\s+){0,2}?"
                        r"(call|calls|phone|ring|contact)\b", re.I)

_CURRENCY = r"(?:usd|eur|gbp|cad|aud|hkd|dollars?|euros?|pounds?)"
_BUDGET = re.compile(r"(\d[\d,]*(?:\.\d+)?)(?!\d)\s*(thousand|million|mm|k|m)?\s*" + _CURRENCY + r"?(?![a-z])")


SOURCE_POINTS = {"referral": 10, "demo request": 7, "webinar": 7, "website": 5}


@dataclass
class ScoreResult:
    score: int
    tier: str
    reasons: List[str] = field(default_factory=list)


def parse_budget(raw: str) -> int:
    """Return a whole-dollar budget from '$12,000', '10k', '1.5M', '1 million', '5000USD',
    '12.000' or '5000-10000' (first number). Returns 0 when blank or not a number ('TBD')."""
    match = _BUDGET.search((raw or "").lower())
    if not match:
        return 0
    number = match.group(1)
    if "," not in number and re.fullmatch(r"\d{1,3}(\.\d{3})+", number):
        number = number.replace(".", "")          # '12.000' is twelve thousand in many countries
    try:
        value = float(number.replace(",", ""))
    except ValueError:
        return 0
    factor = {"k": 1000, "thousand": 1000, "m": 1000000, "mm": 1000000, "million": 1000000}
    return int(value * factor.get(match.group(2), 1))


def parse_size(raw: str) -> int:
    """Return the first number in a size like '11-50' or '200'; 0 if none."""
    match = re.search(r"\d+", (raw or "").replace(",", ""))
    return int(match.group()) if match else 0


def size_in_target_range(raw: str, low: int = 11, high: int = 200) -> bool:
    """True when the whole size ('50', '11-50') sits inside low..high. '200+', 'over 200' and
    '200-500' reach past the top of the range and are outside it."""
    text = (raw or "").replace(",", "").lower()
    numbers = [int(n) for n in re.findall(r"\d+", text)]
    if not numbers:
        return False
    first, last = numbers[0], numbers[-1]
    if re.search(r"\d\s*\+|\b(?:over|above|more than|at least)\b|>", text):
        return False
    return low <= min(first, last) and max(first, last) <= high


def tier_for(score: int) -> str:
    if score >= 70:
        return "hot"
    if score >= 40:
        return "warm"
    return "cool"


def score_lead(lead: Dict[str, str]) -> ScoreResult:
    points = 0
    reasons: List[str] = []

    budget = parse_budget(lead.get("budget_usd", ""))
    if budget >= 10000:
        points += 30
        reasons.append("budget >= 10000: +30")
    elif budget >= 3000:
        points += 20
        reasons.append("budget >= 3000: +20")
    elif budget >= 1000:
        points += 10
        reasons.append("budget >= 1000: +10")
    elif budget > 0:
        reasons.append("budget under 1000: +0")
    else:
        reasons.append("no usable budget: +0")

    timeline = lead.get("timeline", "")
    if LATER.search(timeline):
        points += 5
        reasons.append("no rush: +5")
    elif URGENT.search(timeline):
        points += 25
        reasons.append("urgent timeline: +25")
    elif SOON.search(timeline):
        points += 15
        reasons.append("timeline within a few months: +15")
    elif timeline.strip():
        reasons.append("timeline not recognised: +0")
    else:
        reasons.append("timeline unknown: +0")

    role = lead.get("role", "")
    if SENIOR.search(role) and not NOT_SENIOR.search(role):
        points += 15
        reasons.append("decision-maker role: +15")
    elif MANAGER.search(role):
        points += 10
        reasons.append("manager role: +10")
    else:
        points += 5
        reasons.append("other role: +5")

    size_text = lead.get("company_size", "")
    size = parse_size(size_text)
    if size_in_target_range(size_text):
        points += 10
        reasons.append("company size 11-200 (target range): +10")
    elif not size_text.strip():
        points += 5
        reasons.append("company size not given: +5")
    elif size == 0:
        points += 5
        reasons.append("company size not recognised: +5")
    else:
        points += 5
        reasons.append("company size outside target range: +5")

    shown = " ".join(lead.get("source", "").replace(";", ",").split())     # original case, no ';'
    source = shown.lower()
    source_points = SOURCE_POINTS.get(source, 3)
    points += source_points
    reasons.append("source '%s': +%d" % ((source if source in SOURCE_POINTS else shown) or "unknown",
                                          source_points))

    if INTENT.search(NO_CONTACT.sub(" ", (lead.get("message", "") or "").replace("\u2019", "'"))):
        points += 10
        reasons.append("message asks for price, demo or call: +10")

    return ScoreResult(score=points, tier=tier_for(points), reasons=reasons)
