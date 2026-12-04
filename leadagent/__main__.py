from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .drafting import CannedClient, ClaudeClient, ModelError
from .pipeline import LeadFileError, run

ROOT = Path(__file__).resolve().parent.parent
DEMO_LEADS = ROOT / "demo" / "sample_leads.csv"
DEMO_REPLIES = ROOT / "demo" / "canned_replies.json"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="leadagent",
        description="Score new leads and draft a follow-up email for each. Nothing is sent.")
    parser.add_argument("--demo", action="store_true",
                        help="offline: sample leads and canned model replies, no key needed")
    parser.add_argument("--input", type=Path, help="CSV of leads (live mode)")
    parser.add_argument("--out", type=Path, default=Path("output"), help="output folder")
    parser.add_argument("--limit", type=int, help="only process the first N leads")
    parser.add_argument("--sender", help="sign-off shown in report.html in place of [Your name], "
                        "for example \"Sam from Acme Ltd\" (the CSV keeps the draft as written)")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be 1 or more")

    if args.demo:
        input_csv = args.input or DEMO_LEADS
        client = CannedClient(DEMO_REPLIES)
        print("DEMO MODE: replies are canned, no model is called.")
    else:
        if not args.input:
            parser.error("--input is required unless --demo is used")
        try:
            client = ClaudeClient()
        except ModelError as exc:
            print("error: %s. Set it in your shell, or use --demo." % exc, file=sys.stderr)
            return 2
        input_csv = args.input
        print("LIVE MODE: using %s" % client)

    try:
        progress = None if args.demo else (lambda line: print(line, file=sys.stderr, flush=True))
        summary = run(input_csv, args.out, client, limit=args.limit, sender=(args.sender or "").strip(),
                      progress=progress)
    except LeadFileError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    print("Leads read:      %d" % summary.total)
    print("Drafted:         %d" % summary.drafted)
    print("Needs review:    %d" % summary.needs_review)
    print("Skipped:         %d" % summary.skipped)
    print("Errors:          %d" % summary.errors)
    if summary.not_run:
        print("Not run:         %d" % summary.not_run)
    print("Tokens in/out:   %d / %d%s" % (summary.input_tokens, summary.output_tokens,
                                          " (estimated)" if args.demo else ""))
    print("Wrote %s, %s and %s" % (args.out / "results.csv", args.out / "activity_log.csv",
                                   args.out / "report.html"))
    if summary.stopped:
        print("error: %s" % summary.stopped, file=sys.stderr)
        return 130 if summary.interrupted else 2
    return 0 if summary.errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
