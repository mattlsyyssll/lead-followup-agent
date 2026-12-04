"""Write output/report.html: one self-contained page built from the same rows as results.csv.

Standard library only. Inline CSS, no JavaScript, no external fonts, images or links.
Every piece of lead text goes through html.escape before it reaches the page.
"""
from __future__ import annotations

import html
import re
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Set

from .drafting import RISKY

LIST_STATUSES = ("drafted", "needs_review", "error")      # leads that were scored and listed by rank
PASSED_OVER = ("skipped", "not_run")                      # leads that got no score and no draft

CSS = """\
:root {
  color-scheme: light dark;
  --paper: oklch(97.5% 0.006 255);       /* page ground, tinted toward the blue-grey hue */
  --surface: oklch(99% 0.003 255);       /* the email sheet, one step above the paper */
  --ink: oklch(19% 0.02 255);            /* primary text */
  --neutral-1: oklch(89% 0.01 255);      /* hairlines */
  --neutral-2: oklch(78% 0.012 255);     /* strong rules, empty bar segments */
  --neutral-3: oklch(60% 0.02 255);      /* error segment fill, meter track edge */
  --neutral-4: oklch(44% 0.02 255);      /* muted text, 4.5:1 or better on paper and surface */
  --neutral-5: oklch(31% 0.02 255);      /* strong secondary text */
  --accent: oklch(52% 0.19 32);          /* held for review */
  --accent-wash: oklch(94.5% 0.035 32);  /* held flag ground */
  --accent-ink: oklch(98% 0.01 32);      /* text on a filled accent */
  --focus: oklch(50% 0.22 255);          /* keyboard focus ring */

  --font-display: "Iowan Old Style", "Palatino Linotype", Palatino, "Book Antiqua", "Noto Serif", Georgia, serif;
  --font-body: ui-sans-serif, -apple-system, "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  --font-mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace;

  --s-1: 0.25rem; --s-2: 0.5rem; --s-3: 0.75rem; --s-4: 1rem; --s-5: 1.5rem;
  --s-6: 2rem; --s-7: 3rem; --s-8: 4rem; --s-9: 6rem;
  --t-xs: 0.8125rem; --t-sm: 0.9375rem; --t-md: 1rem; --t-lg: 1.25rem; --t-xl: 1.625rem;
  --t-2xl: clamp(1.625rem, 1.1rem + 2.2vw, 2.25rem);
  --t-figure: clamp(6rem, 3rem + 14vw, 11rem);
  --t-figure-wide: clamp(4.5rem, 2rem + 10vw, 8rem);
  --radius-1: 0.25rem; --radius-2: 0.5rem;
  --hairline: 1px solid var(--neutral-1);
  --rule: 2px solid var(--ink);
  --page: 70rem;
}
@media screen and (prefers-color-scheme: dark) {
  :root {
    --paper: oklch(15% 0.014 255);
    --surface: oklch(19% 0.016 255);
    --ink: oklch(93% 0.01 255);
    --neutral-1: oklch(29% 0.016 255);
    --neutral-2: oklch(40% 0.018 255);
    --neutral-3: oklch(58% 0.02 255);
    --neutral-4: oklch(73% 0.016 255);
    --neutral-5: oklch(84% 0.012 255);
    --accent: oklch(72% 0.15 32);
    --accent-wash: oklch(25% 0.05 32);
    --accent-ink: oklch(16% 0.02 32);
    --focus: oklch(78% 0.14 255);
  }
}
*, *::before, *::after { box-sizing: border-box; }
html { overflow-x: clip; -webkit-text-size-adjust: 100%; text-size-adjust: 100%; }
body {
  margin: 0; overflow-x: clip; background: var(--paper); color: var(--ink);
  font-family: var(--font-body); font-size: var(--t-md); line-height: 1.6;
  font-variant-numeric: lining-nums;
}
h1, h2, h3, h4, p, ul, dl, dd, figure { margin: 0; padding: 0; }
ul { list-style: none; }
h1, h2, h3, h4, .display { font-family: var(--font-display); font-weight: 600; text-wrap: balance;
  overflow-wrap: anywhere; }
p, li, dd { text-wrap: pretty; overflow-wrap: anywhere; }
a { color: var(--ink); text-decoration: underline; text-decoration-thickness: 1px; text-underline-offset: 0.2em; }
a:hover { text-decoration-thickness: 2px; }
a:active { color: var(--neutral-5); }
a:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; border-radius: var(--radius-1); }
.wrap { max-width: var(--page); margin-inline: auto; padding-inline: var(--s-4); }
.num { font-variant-numeric: lining-nums tabular-nums; }

/* masthead */
.mast { display: flex; flex-wrap: wrap; justify-content: space-between; gap: var(--s-2) var(--s-5);
  align-items: baseline; padding-block: var(--s-5) var(--s-3); border-bottom: var(--hairline); }
.mast-title { font-family: var(--font-display); font-size: var(--t-lg); font-weight: 600; letter-spacing: -0.01em; }
.mast-meta { font-size: var(--t-xs); color: var(--neutral-4); }

/* hero: a left-set column, narrower than the page */
.hero { max-width: 46rem; padding-block: var(--s-8) var(--s-7); }
.hero h1 { display: flex; flex-wrap: wrap; align-items: baseline; column-gap: var(--s-5); row-gap: var(--s-2);
  line-height: 1; letter-spacing: -0.03em; }
.figure { font-size: var(--t-figure); font-weight: 600; letter-spacing: -0.05em; line-height: 0.9;
  font-variant-numeric: lining-nums tabular-nums; }
.figure.wide { font-size: var(--t-figure-wide); }
.headline { flex: 1 1 15rem; min-width: 0; font-size: var(--t-2xl); line-height: 1.12; letter-spacing: -0.02em; }
.lede { margin-top: var(--s-5); max-width: 40rem; font-size: var(--t-lg); line-height: 1.5; color: var(--neutral-5); }
.notice { margin-top: var(--s-5); padding: var(--s-3) var(--s-4); border: 1px solid var(--ink);
  border-radius: var(--radius-1);
  max-width: 40rem; font-size: var(--t-sm); }

/* run totals */
.totals { border-block: var(--rule); padding-block: var(--s-5); }
.stats { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s-2); }
.stat { display: flex; justify-content: space-between; align-items: baseline; gap: var(--s-4);
  padding-block: var(--s-1); border-bottom: var(--hairline); }
.stat:last-child { border-bottom: 0; }
.stat dt { font-size: var(--t-xs); color: var(--neutral-4); letter-spacing: 0.06em; text-transform: uppercase; }
.stat dd { font-family: var(--font-display); font-size: var(--t-xl); font-weight: 600; line-height: 1.1;
  font-variant-numeric: lining-nums tabular-nums; }
.stat.held dd, .stat.held dt { color: var(--accent); }
.bar { display: flex; gap: 2px; margin-top: var(--s-5); height: var(--s-5); }
.bar li { flex: 1 1 0; min-width: 4px; border-radius: 1px; background: var(--ink); }
.bar li.s-needs_review { background: var(--accent); }
.bar li.s-skipped { background: transparent; box-shadow: inset 0 0 0 2px var(--neutral-2); }
.bar li.s-not_run { background: var(--neutral-1); box-shadow: inset 0 0 0 2px var(--neutral-2); }
.bar li.s-error { background: var(--neutral-3); }
.key { display: flex; flex-wrap: wrap; gap: var(--s-2) var(--s-5); margin-top: var(--s-3); font-size: var(--t-xs);
  color: var(--neutral-4); }
.key li { display: inline-flex; align-items: center; gap: var(--s-2); }
.key i { width: var(--s-3); height: var(--s-3); border-radius: 1px; background: var(--ink); display: inline-block; }
.key .s-needs_review { background: var(--accent); }
.key .s-skipped { background: transparent; box-shadow: inset 0 0 0 2px var(--neutral-2); }
.key .s-not_run { background: var(--neutral-1); box-shadow: inset 0 0 0 2px var(--neutral-2); }
.key .s-error { background: var(--neutral-3); }

/* section heads */
.block { padding-block: var(--s-8) 0; }
.block-head { display: grid; gap: var(--s-1); margin-bottom: var(--s-5); max-width: 40rem; }
.block-head h2 { font-size: var(--t-2xl); letter-spacing: -0.02em; line-height: 1.1; }
.block-head p { color: var(--neutral-4); font-size: var(--t-sm); }

/* ranked leads: open rows, the email sheet is the only boxed thing */
.tier-break { display: flex; align-items: baseline; gap: var(--s-3); margin-top: var(--s-7); padding-top: var(--s-3);
  border-top: var(--rule); font-family: var(--font-body); font-size: var(--t-xs); font-weight: 600;
  letter-spacing: 0.1em; }
.tier-break + .lead { border-top: 0; }
.tier-count { font-weight: 400; letter-spacing: 0.02em; color: var(--neutral-4); }
.why-label { margin-bottom: var(--s-1); font-size: var(--t-xs); letter-spacing: 0.06em; text-transform: uppercase;
  color: var(--neutral-4); }
.lead { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-areas: "side" "main" "reasons";
  gap: var(--s-4); padding-block: var(--s-6) var(--s-7);
  border-top: var(--hairline); scroll-margin-top: var(--s-5); }
.lead:target .lead-name { text-decoration: underline; text-decoration-thickness: 2px; text-underline-offset: 0.2em; }
.lead-side { grid-area: side; display: grid; gap: var(--s-1); align-content: start; min-width: 0; }
.rank { font-family: var(--font-display); font-size: var(--t-xl); font-weight: 600; line-height: 1;
  color: var(--neutral-4);
  font-variant-numeric: lining-nums tabular-nums; }
.lead-name { font-size: var(--t-xl); line-height: 1.15; letter-spacing: -0.015em; }
.lead-company { color: var(--neutral-5); }
.score-row { display: flex; align-items: center; gap: var(--s-3); margin-top: var(--s-2); }
.tier { display: inline-block; padding: 0 var(--s-2); border: 1px solid var(--ink); border-radius: var(--radius-1);
  font-size: var(--t-xs); font-weight: 600; line-height: 1.6; letter-spacing: 0.06em; text-transform: uppercase; }
.tier-hot { background: var(--ink); color: var(--paper); }
.tier-cool { border-color: var(--neutral-2); color: var(--neutral-4); }
.score { font-family: var(--font-display); font-size: var(--t-lg); font-weight: 600;
  font-variant-numeric: lining-nums tabular-nums; }
.score small { font-family: var(--font-body); font-size: var(--t-xs); font-weight: 400; color: var(--neutral-4); }
.meter { display: block; height: var(--s-1); max-width: 12rem; margin-top: var(--s-1); border-radius: 1px;
  background: var(--neutral-1); }
.meter i { display: block; height: 100%; width: calc(var(--score) * 1%); background: var(--ink); border-radius: 1px; }
.reasons { display: grid; gap: var(--s-1); align-content: start; font-size: var(--t-xs); color: var(--neutral-4);
  min-width: 0; }
.reasons li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: var(--s-3); padding-block: var(--s-1);
  border-bottom: var(--hairline); }
.reasons .pts { font-variant-numeric: lining-nums tabular-nums; color: var(--neutral-5); text-align: right; }
.status-word { font-size: var(--t-xs); font-weight: 600; color: var(--neutral-5); }
.status-word.held { color: var(--accent); }
mark { background: var(--accent-wash); color: inherit; box-shadow: 0 2px 0 var(--accent); padding: 0 1px; }
.nb { white-space: nowrap; }
.sr { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden;
  clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
.lead-main { grid-area: main; min-width: 0; }
.reasons-wrap { grid-area: reasons; }

.flag { display: grid; gap: var(--s-1); margin-bottom: var(--s-3); padding: var(--s-3) var(--s-4);
  background: var(--accent-wash); border: 1px solid var(--accent); border-radius: var(--radius-1); }
.flag strong { color: var(--accent); font-size: var(--t-sm); letter-spacing: 0.02em; }
.flag span { font-size: var(--t-sm); }
.email { background: var(--surface); border: 1px solid var(--neutral-2); border-radius: var(--radius-2); min-width: 0; }
.email-head { display: grid; gap: var(--s-1); padding: var(--s-4) var(--s-4) var(--s-3);
  border-bottom: var(--hairline); font-size: var(--t-sm); }
.email-head div { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0; }
.email-head dt { color: var(--neutral-4); }
.email-head dd { min-width: 0; }
.email-head .subject { font-weight: 600; }
.email-head .addr { display: block; font-family: var(--font-mono); font-size: var(--t-xs); color: var(--neutral-4);
  overflow-wrap: anywhere; word-break: break-all; }
.email-body { padding: var(--s-4); max-width: 38rem; display: grid; gap: var(--s-3); }
.email-body p { line-height: 1.6; }
.email-foot { padding: var(--s-2) var(--s-4); border-top: var(--hairline); font-size: var(--t-xs);
  color: var(--neutral-4); }
.no-draft { padding: var(--s-4); border: 1px solid var(--neutral-2); border-radius: var(--radius-2);
  font-size: var(--t-sm); }

/* passed-over leads */
.passed li { display: grid; gap: var(--s-1) var(--s-5); grid-template-columns: minmax(0, 1fr);
  padding-block: var(--s-4); border-top: var(--hairline); }
.passed .who { font-weight: 600; }
.passed .why { color: var(--neutral-5); }
.passed .addr { font-family: var(--font-mono); font-size: var(--t-xs); color: var(--neutral-4);
  overflow-wrap: anywhere; word-break: break-all; }

.empty { padding-block: var(--s-6); border-top: var(--hairline); max-width: 40rem; color: var(--neutral-5); }

footer { margin-top: var(--s-9); border-top: var(--rule); font-size: var(--t-xs); color: var(--neutral-4); }
footer .wrap { display: grid; gap: var(--s-2); padding-block: var(--s-5) var(--s-7); }
footer p { max-width: 46rem; }

@media (max-width: 47.99em) {
  .email-head .addr, .passed .addr { font-size: 0.75rem; letter-spacing: -0.02em; }
}
@media (min-width: 48em) {
  .wrap { padding-inline: var(--s-5); }
  .lead { grid-template-columns: 16rem minmax(0, 1fr); grid-template-areas: "side main" "reasons main";
  grid-template-rows: auto 1fr; gap: var(--s-4) var(--s-6); }
  .stats { grid-template-columns: repeat(var(--cols, 5), minmax(0, 1fr)); gap: var(--s-4); }
  .stat { display: block; border-bottom: 0; padding-block: 0; }
  .stat dd { text-align: left; }
}
@media (min-width: 64em) {
  .passed li { grid-template-columns: 14rem minmax(0, 1fr) minmax(0, 1fr); align-items: baseline; }
  .email-head div { grid-template-columns: 5rem minmax(0, 1fr); gap: var(--s-2); }
}
@media print {
  body { font-size: 11pt; }
  .hero { padding-block: var(--s-5); }
  .block { padding-top: var(--s-6); }
  .lead, .email, .flag, .passed li { break-inside: avoid; }
  .lead { grid-template-columns: 14rem minmax(0, 1fr); grid-template-areas: "side main" "reasons main";
    grid-template-rows: auto 1fr; }
  .stats { grid-template-columns: repeat(var(--cols, 5), minmax(0, 1fr)); }
  .stat { display: block; }
  a { text-decoration: none; }
  footer { margin-top: var(--s-6); }
  .bar li, .key i, .meter, .meter i, mark, .flag, .tier-hot {
    -webkit-print-color-adjust: exact; print-color-adjust: exact; }
}
"""


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_SOURCES = {"referral": "Came by referral", "demo request": "Came through a demo request",
            "webinar": "Joined a webinar", "website": "Came from the website",
            "unknown": "Source not given"}
_PLAIN = (
    (r"budget >= (\d+)", lambda m: "Budget $%s or more" % format(int(m.group(1)), ",")),
    (r"budget under (\d+)", lambda m: "Budget under $%s" % format(int(m.group(1)), ",")),
    (r"no usable budget", lambda m: "No budget given"),
    (r"no rush", lambda m: "No rush"),
    (r"urgent timeline", lambda m: "Wants it soon"),
    (r"timeline within a few months", lambda m: "Wants it within a few months"),
    (r"timeline unknown", lambda m: "No timeline given"),
    (r"timeline not recognised", lambda m: "Timeline not recognised"),
    (r"company size not given", lambda m: "Company size not given"),
    (r"company size not recognised", lambda m: "Company size not recognised"),
    (r"decision-maker role", lambda m: "Decision-maker"),
    (r"manager role", lambda m: "Manager"),
    (r"other role", lambda m: "Other role"),
    (r"company size (\d+)-(\d+) \(target range\)",
     lambda m: "Company size in the %s-%s target range" % (m.group(1), m.group(2))),
    (r"company size outside target range", lambda m: "Company size outside the target range"),
    (r"source '(.*)'", lambda m: _SOURCES.get(m.group(1).lower(), "Came from: %s" % m.group(1))),
    (r"message asks for price, demo or call", lambda m: "Asked for a price, demo or call"),
)


def plain_reason(label: str) -> str:
    """Turn a scoring label such as 'budget >= 10000' into plain words. Unknown labels pass through."""
    for pattern, make in _PLAIN:
        match = re.fullmatch(pattern, label.strip())
        if match:
            return make(match)
    return label.strip()


def _when(stamp: str) -> str:
    """'2026-12-03T22:16:24Z' -> '3 Dec 2026, 22:16 UTC'. Anything else is shown as given."""
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):\d{2}Z", stamp or "")
    if not match or not 1 <= int(match.group(2)) <= 12:
        return stamp
    year, month, day, hour, minute = match.groups()
    return "%d %s %s, %s:%s UTC" % (int(day), _MONTHS[int(month) - 1], year, hour, minute)


def _e(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _score(row: Dict[str, str]) -> Optional[int]:
    try:
        return max(0, min(100, int(float(row.get("score") or ""))))
    except ValueError:
        return None


def _anchor_ids(rows: List[Dict[str, str]]) -> List[str]:
    """One unique HTML id per row, even when two lead ids differ only in punctuation or are repeated."""
    used: Set[str] = set()
    ids = []
    for row in rows:
        base = "lead-" + (re.sub(r"[^A-Za-z0-9_-]+", "-", row.get("lead_id", "")).strip("-") or "row")
        candidate, n = base, 1
        while candidate in used:
            n += 1
            candidate = "%s-%d" % (base, n)
        used.add(candidate)
        ids.append(candidate)
    return ids


def _fold(text: str) -> str:
    """Lower-case and NFKC-fold the way check_draft does, but one character for one character, so
    positions in the result are positions in the original text."""
    out = []
    for ch in text:
        folded = unicodedata.normalize("NFKC", ch).lower()
        out.append(folded if len(folded) == 1 else (ch.lower() if len(ch.lower()) == 1 else ch))
    return "".join(out)


def _digit_at(text: str, i: int) -> bool:
    return 0 <= i < len(text) and text[i].isdigit()


def _marked(text: str, held: bool) -> str:
    """Escape text; when held, wrap the words the draft check matched in <mark>."""
    if not held:
        return _e(text)
    folded = _fold(text)
    raw = sorted((m.start(), m.end()) for pattern, _ in RISKY for m in pattern.finditer(folded)
                 if m.end() > m.start())
    spans: List[List[int]] = []
    for start, end in raw:
        while _digit_at(text, start - 1) or (text[start - 1:start] in (".", ",") and _digit_at(text, start - 2)) \
                or text[start - 1:start].isalpha():
            start -= 1                                   # "90%" is one phrase, not "%"
        while _digit_at(text, end) or (text[end:end + 1] in (".", ",") and _digit_at(text, end + 1)) \
                or text[end:end + 1].isalpha():
            end += 1                                     # "$500" is one phrase, not "$5"; "Guaranteed" a word
        if spans and (start <= spans[-1][1] or not text[spans[-1][1]:start].strip()):
            spans[-1][1] = max(spans[-1][1], end)         # touching or only spaces between: one mark
        else:
            spans.append([start, end])
    out, pos = [], 0
    for start, end in spans:
        out.append(_e(text[pos:start]))
        out.append("<mark>%s</mark>" % _e(text[start:end]))
        pos = end
    out.append(_e(text[pos:]))
    return "".join(out)


def _paragraphs(text: str, held: bool = False, sender: str = "") -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if sender:
        text = text.replace("[Your name]", sender)
    parts = [p.strip("\n") for p in re.split(r"\n\s*\n", text)]
    return "".join("<p>%s</p>" % _marked(p, held).replace("\n", "<br>") for p in parts if p.strip())


def _plural(count: int, singular: str, plural: Optional[str] = None) -> str:
    return "%d %s" % (count, singular if count == 1 else (plural or singular + "s"))


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _counts(rows: List[Dict[str, str]]) -> Dict[str, int]:
    counts = {"total": len(rows), "drafted": 0, "needs_review": 0, "skipped": 0, "error": 0, "not_run": 0}
    for row in rows:
        status = row.get("status", "")
        if status in counts:
            counts[status] += 1
    return counts


def _lede(c: Dict[str, int]) -> str:
    if c["total"] == 0:
        return "Add leads to your CSV file, then run the agent again."
    bits = []
    if c["needs_review"]:
        bits.append("%s held until a person reads %s" % (
            _plural(c["needs_review"], "draft"), "it" if c["needs_review"] == 1 else "them"))
    if c["skipped"]:
        bits.append("%s skipped" % _plural(c["skipped"], "lead"))
    if c["error"]:
        bits.append("%s failed" % _plural(c["error"], "lead"))
    if c["not_run"]:
        bits.append("%s not run" % _plural(c["not_run"], "lead"))
    text = "Nothing was sent."
    if c["drafted"] + c["needs_review"]:
        text += " Read each draft, then send it yourself."
    if bits:
        text += " " + "; ".join(bits).capitalize() + "."
    return text


def _hero(c: Dict[str, int]) -> str:
    figure = str(c["drafted"])
    cls = "figure wide" if len(figure) >= 3 else "figure"
    if c["total"] == 0:
        tail = "leads were read"
    else:
        tail = "of %s %s a follow-up draft ready to send" % (
            c["total"], "lead has" if c["total"] == 1 else "leads have")
    return ('<h1><span class="%s" id="figure">%s</span> <span class="headline">%s</span></h1>'
            % (cls, _e(figure), _e(tail).replace("follow-up", '<span class="nb">follow-up</span>')))


def _stats(c: Dict[str, int]) -> str:
    items = [("Leads read", c["total"], ""), ("Drafted", c["drafted"], ""),
             ("Held for review", c["needs_review"], " held"), ("Skipped", c["skipped"], ""),
             ("Errors", c["error"], "")]
    if c["not_run"]:
        items.append(("Not run", c["not_run"], ""))
    cells = "".join('<div class="stat%s"><dt>%s</dt><dd>%d</dd></div>' % (cls, _e(label), n)
                    for label, n, cls in items)
    return '<dl class="stats" style="--cols:%d">%s</dl>' % (len(items), cells)


_BAR_ORDER = ("drafted", "needs_review", "skipped", "error", "not_run")
_BAR_NAMES = {"drafted": "Drafted", "needs_review": "Held for review", "skipped": "Skipped",
              "error": "Error", "not_run": "Not run"}


def _bar(c: Dict[str, int]) -> str:
    """One segment per status, as wide as its share of the leads, so the bar fits any number of leads."""
    present = [s for s in _BAR_ORDER if c[s]]
    if not present:
        return ""
    segments = "".join('<li class="s-%s" style="flex-grow:%d" title="%s: %d"></li>' % (
        s, c[s], _e(_BAR_NAMES[s]), c[s]) for s in present)
    key = "".join('<li><i class="s-%s"></i><span>%s</span></li>' % (s, _e(_BAR_NAMES[s])) for s in present)
    return ('<ul class="bar" aria-hidden="true">%s</ul><ul class="key" aria-label="Key to the bar">%s</ul>'
            % (segments, key))


def _reason(text: str) -> str:
    label, sep, points = text.rpartition(":")
    if sep and re.fullmatch(r"\s*[+-]\d+\s*", points):
        return '<li><span>%s</span><span class="pts">%s</span></li>' % (
            _e(plain_reason(label)), _e(points.strip()))
    return "<li><span>%s</span></li>" % _e(plain_reason(text))


def _lead(rank: int, row: Dict[str, str], anchor: str, sender: str = "") -> str:
    status = row.get("status", "")
    held = status == "needs_review"
    tier = re.sub(r"\W", "", (row.get("tier") or "").lower())
    score = _score(row)
    reasons = [r.strip() for r in (row.get("score_reasons") or "").split(";") if r.strip()]
    status_word = {"drafted": "Draft ready", "needs_review": "Held for review",
                   "error": "Draft failed"}.get(status, status)
    side = ['<p class="rank num"><span class="sr">Rank </span>%d</p>' % rank,
            '<h4 class="lead-name">%s</h4>' % _e(row.get("name") or "No name given")]
    if row.get("company"):
        side.append('<p class="lead-company">%s</p>' % _e(row["company"]))
    if score is not None:
        side.append('<div class="score-row"><span class="tier tier-%s">%s</span>'
                    '<span class="score num">%d <small>of 100</small></span></div>'
                    '<span class="meter" aria-hidden="true"><i style="--score:%d"></i></span>'
                    % (_e(tier or "none"), _e(row.get("tier") or "unscored"), score, score))
    side.append('<p class="status-word%s">%s</p>' % (" held" if held else "", _e(status_word)))
    why = ""
    if reasons:
        why = ('<div class="reasons-wrap"><p class="why-label" id="why-%s">Why this score</p>'
               '<ul class="reasons" aria-labelledby="why-%s">%s</ul></div>'
               % (_e(anchor), _e(anchor), "".join(_reason(r) for r in reasons)))

    main = []
    if held:
        main.append('<p class="flag"><strong>Held for review</strong>'
                    '<span>%s. Read this draft before you send it.</span></p>'
                    % _e(_cap(row.get("notes") or "a check flagged this draft")))
    if status == "error" or not (row.get("subject") or row.get("body")):
        main.append('<p class="no-draft">No draft was written. %s</p>'
                    % _e(_cap(row.get("notes") or "The model call failed.")))
    else:
        main.append(
            '<div class="email"><dl class="email-head">'
            '<div><dt>To</dt><dd>%s <span class="addr">%s</span></dd></div>'
            '<div><dt>Subject</dt><dd class="subject">%s</dd></div></dl>'
            '<div class="email-body">%s</div>'
            '<p class="email-foot">Draft only. Not sent.</p></div>'
            % (_e(row.get("name") or ""), _e(row.get("email")), _marked(row.get("subject", ""), held),
               _paragraphs(row.get("body", ""), held, sender)))
    return ('<article class="lead" id="%s" data-lead="%s"><div class="lead-side">%s</div>'
            '<div class="lead-main">%s</div>%s</article>'
            % (_e(anchor), _e(row.get("lead_id", "")), "".join(side), "".join(main), why))


def _passed(row: Dict[str, str], anchor: str) -> str:
    notes = row.get("notes") or "no reason recorded"
    if row.get("status") == "not_run":
        label, notes = "Not run", re.sub(r"^not run:\s*", "", notes, flags=re.I)
    else:
        label = "Skipped"
    return ('<li id="%s" data-lead="%s"><span class="who">%s</span>'
            '<span class="why">%s: %s</span><span class="addr">%s</span></li>'
            % (_e(anchor), _e(row.get("lead_id")), _e(row.get("name") or "No name given"),
               _e(label), _e(notes), _e(row.get("email") or "no email")))


def _passed_note(c: Dict[str, int]) -> str:
    bits = []
    if c["skipped"]:
        bits.append("Skipped leads have a problem in your CSV. Fix it and run again.")
    if c["not_run"]:
        bits.append("Leads that were not run were never tried. Run again once the stop reason is fixed.")
    return " ".join(bits)


def render_report(rows: List[Dict[str, str]], *, mode: str = "live", source: str = "",
                  generated: str = "", tokens: str = "", stopped: str = "", sender: str = "") -> str:
    """Return the whole page as a string. rows are the dicts written to results.csv, in the same order."""
    c = _counts(rows)
    anchors = dict(zip(map(id, rows), _anchor_ids(rows)))
    listed = [r for r in rows if r.get("status") in LIST_STATUSES]
    passed = [r for r in rows if r.get("status") in PASSED_OVER]
    listed += [r for r in rows if r.get("status") not in LIST_STATUSES + PASSED_OVER]   # never dropped
    sample = mode == "demo" and source == "sample_leads.csv"
    meta = [("Demo run" if mode == "demo" else "Live run")]
    if mode != "demo" and source:
        meta.append(source)
    meta += [_plural(c["total"], "sample lead" if sample else "lead"), _when(generated)]

    parts = ['<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
             '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
             '<meta name="color-scheme" content="light dark">\n'
             '<title>Lead follow-up report</title>\n<style>\n%s</style>\n</head>\n<body>\n' % CSS]
    parts.append('<header class="wrap"><div class="mast"><span class="mast-title">Lead follow-up report</span>'
                 '<span class="mast-meta">%s</span></div>' % _e(" · ".join(x for x in meta if x)))
    notice = ('<p class="notice" role="alert"><strong>The run stopped early.</strong> %s</p>' % _e(stopped)
              ) if stopped else ""
    parts.append('<div class="hero">%s<p class="lede">%s</p>%s</div></header>' % (
        _hero(c), _e(_lede(c)), notice))
    parts.append('<main>')
    parts.append('<section class="totals" aria-label="Run totals"><div class="wrap">%s%s</div></section>'
                 % (_stats(c), _bar(c)))

    if not rows:
        parts.append('<section class="block"><div class="wrap"><div class="empty"><p>No leads to show. '
                     'Check that your CSV has a header row and at least one lead, then run the agent again.'
                     '</p></div></div></section>')
    if listed:
        parts.append('<section class="block" aria-labelledby="ranked"><div class="wrap"><div class="block-head">'
                     '<h2 id="ranked">Ranked leads</h2><p>Highest score first. '
                     'Each draft is shown as the email you would send.</p></div>')
        tier_counts: Dict[str, int] = {}
        for r in listed:
            key = (r.get("tier") or "").lower()
            tier_counts[key] = tier_counts.get(key, 0) + 1
        last_tier = None
        for i, r in enumerate(listed, start=1):
            tier = (r.get("tier") or "").lower()
            if tier != last_tier:
                parts.append('<h3 class="tier-break"><span>%s</span><span class="tier-count">%s</span></h3>' % (
                    _e((tier or "unscored").upper()), _e(_plural(tier_counts[tier], "lead"))))
                last_tier = tier
            parts.append(_lead(i, r, anchors[id(r)], sender))
        parts.append('</div></section>')
    if passed:
        parts.append('<section class="block passed" aria-labelledby="passed"><div class="wrap"><div class="block-head">'
                     '<h2 id="passed">Not drafted</h2><p>%s</p></div><ul>' % _e(_passed_note(c)))
        parts.extend(_passed(r, anchors[id(r)]) for r in passed)
        parts.append('</ul></div></section>')
    parts.append('</main>')

    foot = ["<p>%s</p>" % _e("Nothing in this report was sent to anyone. A person reads every draft "
                             "before it goes out.")]
    if tokens:
        foot.append("<p>%s</p>" % _e(tokens))
    foot.append('<p>Same results as <a href="results.csv">results.csv</a> and '
                '<a href="activity_log.csv">activity_log.csv</a>.</p>')
    parts.append('<footer><div class="wrap">%s</div></footer>\n</body>\n</html>\n' % "".join(foot))
    return "".join(parts)


def write_report(path: Path, rows: List[Dict[str, str]], **kwargs) -> None:
    """Write the page as UTF-8. Raises OSError; the caller turns that into its own error message."""
    Path(path).write_text(render_report(rows, **kwargs), encoding="utf-8")
