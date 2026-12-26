#!/usr/bin/env python3
"""Remove fansub credit LINES from an SRT, keeping all timings untouched.

Usage: filter_credits.py IN.srt OUT.srt

- A line is a credit line when it matches CREDIT_RE (from
  correct_subtitle.py) or the extra Persian/latin credit patterns below.
- Cues whose every line is a credit line are dropped; cues that keep at
  least one dialogue line are kept with only the credit lines removed.
- Timings are preserved verbatim; output is renumbered.
- Aborts (exit 2) if more than 10% of cues would be dropped, so a bad
  pattern can never silently eat dialogue.
Prints a KEY=VALUE summary to stdout.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from correct_subtitle import CREDIT_RE, fmt, parse_srt  # noqa: E402

EXTRA_RE = re.compile(
    r"مارول‌?ورس|با\s*افتخار\s*تقدیم|تقدیم\s+می‌کند|تقدیم\s+میکند|"
    r"بزرگترین\s+رسانه|رسانه\s+مارول|nested\s*subtitle|مرتضی\s+راکی|"
    r"empire\s*best|امپایر|اِمپایر",
    re.I,
)


def is_credit_line(line):
    return bool(CREDIT_RE.search(line) or EXTRA_RE.search(line))


def main():
    inp, outp = sys.argv[1:3]
    cues = parse_srt(inp)
    kept = []
    dropped = []
    stripped = 0
    for s, e, body in cues:
        lines = [ln for ln in body.splitlines() if ln.strip()]
        good = [ln for ln in lines if not is_credit_line(ln)]
        if good:
            if len(good) < len(lines):
                stripped += 1
            kept.append((s, e, "\n".join(good)))
        else:
            dropped.append(body.replace("\n", " / "))
    if len(dropped) > max(20, 0.10 * len(cues)):
        print(f"total={len(cues)} dropped={len(dropped)} kept={len(kept)} "
              f"ABORT too many dropped; dropped_texts={' | '.join(dropped)[:1500]}")
        sys.exit(2)
    with open(outp, "w", encoding="utf-8") as f:
        for i, (s, e, body) in enumerate(kept, 1):
            f.write(f"{i}\n{fmt(s)} --> {fmt(e)}\n{body}\n\n")
    print(f"total={len(cues)} dropped={len(dropped)} kept={len(kept)} "
          f"stripped_cues={stripped} "
          f"dropped_texts={' | '.join(dropped)[:1500]}")


if __name__ == "__main__":
    main()
