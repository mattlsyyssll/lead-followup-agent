"""Read leads from CSV, score, draft, write results and an activity log."""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from .drafting import ModelError, draft_followup
from .report import write_report
from .scoring import score_lead

_LABEL = r"[^\W_](?:[\w-]*[^\W_])?"
EMAIL = re.compile(r"^[\w.!#$%&'*+/=?^`{|}~-]+@(?:" + _LABEL + r"\.)+" + _LABEL + r"$")
RESULT_FIELDS = ["lead_id", "name", "email", "company", "score", "tier", "status",
                 "notes", "subject", "body", "score_reasons"]
LOG_FIELDS = ["timestamp", "lead_id", "event", "detail"]
REQUIRED_COLUMNS = ["name", "email"]
# other spellings of the column names (lower case, '_' and '-' read as spaces)
ALIASES = {
    "email address": "email", "e mail": "email", "e mail address": "email", "email id": "email",
    "full name": "name", "contact name": "name", "contact": "name", "customer name": "name",
    "first name": "first_name", "firstname": "first_name", "given name": "first_name",
    "last name": "last_name", "lastname": "last_name", "surname": "last_name",
    "family name": "last_name",
    "company name": "company", "organisation": "company", "organization": "company",
    "business": "company", "business name": "company",
    "job title": "role", "title": "role", "position": "role",
    "lead id": "lead_id", "id": "lead_id", "company size": "company_size", "size": "company_size",
    "employees": "company_size", "budget": "budget_usd", "budget usd": "budget_usd",
    "timeframe": "timeline", "time frame": "timeline", "lead source": "source",
    "enquiry": "message", "inquiry": "message", "comments": "message",
}
NOT_RUN = "not run: API key rejected"
# These replies mean every later call would fail the same way (bad key, no access, wrong model name,
# no credit), so the run stops and keeps the work already done.
STOP_STATUSES = (400, 401, 403, 404)
MAX_NETWORK_FAILURES = 3      # this many leads in a row failing on the network ends the run
DEMO_SENDER = "Alex from Your Company"


class LeadFileError(Exception):
    """The input file, output folder or API key cannot be used; the message says what to fix."""


@dataclass
class RunSummary:
    total: int = 0
    drafted: int = 0
    needs_review: int = 0
    skipped: int = 0
    errors: int = 0
    not_run: int = 0
    stopped: str = ""      # set when the run stopped early, with the reason
    interrupted: bool = False   # True when the person pressed Ctrl+C
    input_tokens: int = 0
    output_tokens: int = 0


def _stopped_text(reason: str, done: int, total: int) -> str:
    """'<reason>. Stopped after 2 of 10 leads; the other 8 leads were not run.' with correct small numbers."""
    left = total - done
    if done == 0:
        head = "Stopped before the first lead"
    else:
        head = "Stopped after %d of %d leads" % (done, total)
    if left == total:
        tail = "none of the %d leads was run" % left if left > 1 else "the lead was not run"
    elif left == 1:
        tail = "the other lead was not run"
    else:
        tail = "the other %d leads were not run" % left
    if left == 0:
        tail = "no lead was left to run"
    return "%s. %s; %s." % (reason, head, tail)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical(header: str) -> str:
    spaced = re.sub(r"[\s_\-]+", " ", header).strip()
    return ALIASES.get(spaced, header)


def read_leads(path: Path) -> List[Dict[str, str]]:
    """Read a CSV or a Google Sheets 'Download as CSV' export. Headers are case-insensitive."""
    path = Path(path)
    try:
        with open(path, "rb") as probe:
            start = probe.read(512)
        if start[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in start:
            raise LeadFileError("%s is UTF-16; save it as UTF-8 CSV" % path.name)
        with open(path, newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None:
                raise LeadFileError("%s is empty: it needs a header row and one row per lead"
                                    % path.name)
            raw_headers = [(name or "").strip().lower() for name in reader.fieldnames]
            headers = [_canonical(name) for name in raw_headers]
            has_name = "name" in headers or "first_name" in headers or "last_name" in headers
            missing = [name for name in REQUIRED_COLUMNS
                       if name not in headers and not (name == "name" and has_name)]
            if missing and any("@" in name for name in raw_headers):
                raise LeadFileError("%s: first row must be the header: name,email,..." % path.name)
            if missing:
                hint = ""
                if len(headers) == 1 and (";" in headers[0] or "\t" in headers[0]):
                    hint = " (the columns look separated by ; or tabs: export a comma-separated CSV)"
                raise LeadFileError("%s is missing the required column(s): %s. Columns found: %s%s" % (
                    path.name, ", ".join(missing), ", ".join(raw_headers), hint))
            rows = []
            for raw in reader:
                # a row with more cells than headers puts the extras under the key None: drop them
                row: Dict[str, str] = {}
                for key, value in raw.items():
                    if key is None:
                        continue
                    column = _canonical((key or "").strip().lower())
                    if not row.get(column):          # first non-empty cell wins
                        row[column] = (value or "").strip()
                if not any(row.values()):
                    continue                          # fully blank row
                if not row.get("name"):
                    row["name"] = " ".join(
                        part for part in (row.get("first_name", ""), row.get("last_name", "")) if part)
                rows.append(row)
    except FileNotFoundError:
        raise LeadFileError("input file not found: %s" % path) from None
    except UnicodeDecodeError:
        raise LeadFileError("%s is not UTF-8 text. In your spreadsheet choose "
                            "'CSV UTF-8' when you save or download it" % path.name) from None
    except csv.Error as exc:
        raise LeadFileError("%s could not be read as CSV: %s" % (path.name, exc)) from None
    except OSError as exc:
        raise LeadFileError("cannot read %s: %s" % (path, exc.strerror or exc)) from None
    return rows


def _safe_cell(value):
    """Stop spreadsheet programs from running a text cell that starts like a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _write_csv(path: Path, fields: List[str], rows: List[Dict[str, str]]) -> None:
    try:
        with open(path, "w", newline="", encoding="utf-8-sig") as handle:   # BOM: Excel shows accents
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows({k: _safe_cell(v) for k, v in r.items()} for r in rows)
    except OSError as exc:
        raise LeadFileError("cannot write %s: %s (is it open in another program?)" % (
            path, exc.strerror or exc)) from None


def run(input_csv: Path, out_dir: Path, client, clock: Callable[[], str] = _utc_now,
        limit: Optional[int] = None, sender: str = "",
        progress: Optional[Callable[[str], None]] = None) -> RunSummary:
    out_dir = Path(out_dir)
    log: List[Dict[str, str]] = []

    def note(lead_id: str, event: str, detail: str = "") -> None:
        log.append({"timestamp": clock(), "lead_id": lead_id, "event": event, "detail": detail})

    leads = read_leads(Path(input_csv))
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LeadFileError("cannot create output folder %s: %s" % (
            out_dir, exc.strerror or exc)) from None
    if limit is not None:
        leads = leads[:limit]
    summary = RunSummary(total=len(leads))
    note("", "run_started", "%d leads read from %s" % (len(leads), Path(input_csv).name))

    results: List[Dict[str, str]] = []
    seen: Set[str] = set()
    net_failures = 0

    def tell(index: int, lead_id: str, what: str) -> None:
        if progress:
            progress("[%d/%d] %s: %s" % (index, len(leads), lead_id, what))

    def not_run_rows(first: int, current: Optional[Dict[str, str]], why: str) -> None:
        """Record leads number `first` onward (1-based) as not run; `current` is the row already built."""
        for number, later in enumerate(leads[first - 1:], start=first):
            if current is not None and number == first:
                current.update(status="not_run", notes=why)
                results.append(current)
            else:
                results.append({"lead_id": later.get("lead_id") or "row-%d" % number,
                                "name": later.get("name", ""), "email": later.get("email", ""),
                                "company": later.get("company", ""), "score": "", "tier": "",
                                "status": "not_run", "notes": why, "subject": "", "body": "",
                                "score_reasons": ""})
            summary.not_run += 1

    for index, lead in enumerate(leads, start=1):
        lead_id = lead.get("lead_id") or "row-%d" % index
        lead["lead_id"] = lead_id
        email = lead.get("email", "").lower()
        row = {"lead_id": lead_id, "name": lead.get("name", ""), "email": lead.get("email", ""),
               "company": lead.get("company", ""), "score": "", "tier": "", "status": "",
               "notes": "", "subject": "", "body": "", "score_reasons": ""}

        problem = None
        if not EMAIL.match(email) or ".." in email or email.startswith(".") or ".@" in email:
            problem = "missing or invalid email"
        elif email in seen:
            problem = "duplicate email, already handled above"
        if problem:
            row.update(status="skipped", notes=problem)
            summary.skipped += 1
            note(lead_id, "lead_skipped", problem)
            results.append(row)
            tell(index, lead_id, "skipped (%s)" % problem)
            continue
        seen.add(email)

        scored = score_lead(lead)
        row.update(score=str(scored.score), tier=scored.tier,
                   score_reasons="; ".join(scored.reasons))
        note(lead_id, "scored", "%d (%s)" % (scored.score, scored.tier))

        try:
            draft, completion = draft_followup(client, lead, scored.tier)
        except KeyboardInterrupt:
            note(lead_id, "run_interrupted", "Ctrl+C")
            summary.interrupted = True
            summary.stopped = _stopped_text("You pressed Ctrl+C", index - 1, len(leads))
            not_run_rows(index, row, "not run: stopped with Ctrl+C")
            tell(index, lead_id, "stopped with Ctrl+C")
            break
        except ModelError as exc:
            if exc.status in STOP_STATUSES:
                reason = str(exc)
                summary.stopped = _stopped_text(reason[:1].upper() + reason[1:].rstrip("."),
                                                index - 1, len(leads))
                note(lead_id, "run_stopped", str(exc))
                not_run_rows(index, row, NOT_RUN if exc.status in (401, 403) else
                             "not run: the model API stopped the run (HTTP %d)" % exc.status)
                tell(index, lead_id, "stopped: %s" % exc)
                break
            row.update(status="error", notes="model call failed: %s" % exc)
            summary.errors += 1
            note(lead_id, "draft_failed", str(exc))
            net_failures = net_failures + 1 if exc.network else 0
            if net_failures >= MAX_NETWORK_FAILURES and index < len(leads):
                reason = "Cannot reach the model API (%d leads in a row failed: %s)" % (
                    net_failures, str(exc)[:200].rstrip("."))
                summary.stopped = _stopped_text(reason, index, len(leads))
                note(lead_id, "run_stopped", str(exc))
                results.append(row)
                not_run_rows(index + 1, None, "not run: the model API could not be reached")
                tell(index, lead_id, "draft failed: %s" % exc)
                break
            tell(index, lead_id, "draft failed: %s" % exc)
        except ValueError as exc:
            net_failures = 0
            row.update(status="error", notes="unusable model reply: %s" % exc)
            summary.errors += 1
            note(lead_id, "draft_failed", str(exc))
            tell(index, lead_id, "draft failed: %s" % exc)
        else:
            net_failures = 0
            summary.input_tokens += completion.input_tokens
            summary.output_tokens += completion.output_tokens
            row.update(subject=draft.subject, body=draft.body)
            if draft.flags:
                row.update(status="needs_review", notes="; ".join(draft.flags))
                summary.needs_review += 1
                note(lead_id, "draft_flagged", "; ".join(draft.flags))
                tell(index, lead_id, "held for review (%s)" % row["notes"])
            else:
                row.update(status="drafted")
                summary.drafted += 1
                note(lead_id, "draft_ok", "subject: %s" % draft.subject)
                tell(index, lead_id, "drafted (score %s, %s)" % (row["score"], row["tier"]))
        results.append(row)

    results.sort(key=lambda r: (r["status"] in ("skipped", "not_run"), -int(r["score"] or 0)))
    note("", "run_finished",
         "drafted=%d needs_review=%d skipped=%d errors=%d not_run=%d tokens_in=%d tokens_out=%d" % (
             summary.drafted, summary.needs_review, summary.skipped, summary.errors,
             summary.not_run, summary.input_tokens, summary.output_tokens))

    _write_csv(out_dir / "results.csv", RESULT_FIELDS, results)
    _write_csv(out_dir / "activity_log.csv", LOG_FIELDS, log)
    demo = bool(getattr(client, "is_demo", False))
    tokens = "Tokens in %s, out %s%s." % (format(summary.input_tokens, ","),
                                          format(summary.output_tokens, ","), " (estimated)" if demo else "")
    try:
        write_report(out_dir / "report.html", results, mode="demo" if demo else "live",
                     source=Path(input_csv).name, generated=clock(), tokens=tokens,
                     stopped=summary.stopped,
                     sender=sender or (DEMO_SENDER if demo else ""))
    except OSError as exc:
        raise LeadFileError("cannot write %s: %s (is it open in another program?)" % (
            out_dir / "report.html", exc.strerror or exc)) from None
    return summary
