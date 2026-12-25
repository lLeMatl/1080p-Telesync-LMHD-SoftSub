#!/usr/bin/env python3
"""Clean a subtitle file and (optionally) retime it precisely.

Cleaning rules (everything removed is logged in the report):
  * URLs / telegram links / standalone @handles: removed on ANY line.
  * Credit lines (translator / subtitle team / channel / source / download
    credits, in Persian or English): removed only in the head/tail zones
    (first/last 12 cues), so real dialogue in the body is never touched.
  * A short name-only line right after a credit line (in head/tail) is
    removed together with the credit line.
  * If a cue is left with no text it is deleted; if only some lines are
    removed the remaining lines keep the cue's original timestamps, so
    synchronisation is never disturbed by cleaning.

Retiming:  new_time = round(old_time * scale + shift_ms)
  Applied only with values measured by subtitle_analyze.py.
  Also repairs objectively broken cues (end <= start, overlaps, empties)
  minimally and logs every repair.

Usage:
  subtitle_apply.py in.srt out.srt [--shift-ms 0] [--scale 1.0]
                    [--report CLEAN-REPORT.md] [--dry-run]
"""
import argparse
import re
import sys

import pysubs2

ZONE = 12  # cues at the very beginning / end where credits live

URL_RE = re.compile(r"(https?://|www\.|t\.me/|telegram\.me/)\S+", re.I)
HANDLE_ONLY_RE = re.compile(r"^@[\w.\-]+$")
HANDLE_CTX_RE = re.compile(
    r"(@[\w.\-]+.*(کانال|تلگرام|channel|telegram|follow)|"
    r"(کانال|تلگرام|گروه).*(تلگرام|@))",
    re.I,
)
CHANNEL_LINE_RE = re.compile(r"(کانال\s*تلگرام|گروه\s*تلگرام|telegram\s*channel)", re.I)

# Credit lines in head/tail zones: keyword followed by a colon, "by", a team
# word, or standing alone as a short credit phrase.
CREDIT_RE = re.compile(
    r"^("
    r"زیرنویس(?:\s+فارسی)?|ترجمه|مترجم(?:ان)?|تنظیم(?:\s+کننده)?|ویرایش(?:گر)?|"
    r"سرپرست\s+ترجمه|تیم\s+(?:زیرنویس|ترجمه)|گروه\s+(?:زیرنویس|ترجمه)|"
    r"کانال(?:\s+تلگرام)?|وب\s*سایت|سایت\s+منبع|منبع|دانلود\s+از|کپی\s+با|"
    r"تقدیم\s+به|با\s+تشکر|سپاس\s+از|تهیه\s+و\s+تنظیم|ترجمه\s+و\s+زیرنویس|"
    r"subtitles?|translation|translated\s+by|translator|transcription|timing|"
    r"credits?|download(?:ed)?\s+from|source\s*:|visit\s+us|follow\s+us"
    r")\b",
    re.I,
)
CREDIT_WITH_BY_RE = re.compile(
    r"\b(subtitles?|translation|translated|transcribed)\b.{0,30}\bby\b", re.I
)
PERSIAN_CREDIT_CTX_RE = re.compile(
    r"(زیرنویس|ترجمه).{0,40}(تیم|گروه|کانال|توسط|به\s+وسیله)"
)
SENTENCE_END_RE = re.compile(r"[.!?؟…]$")


def strip_tags(line):
    return re.sub(r"<[^>]+>", "", line).strip()


def is_name_line(line):
    """A short line with no sentence punctuation: likely a person's/group name."""
    t = strip_tags(line)
    if not t or len(t) > 40 or len(t.split()) > 5:
        return False
    if SENTENCE_END_RE.search(t):
        return False
    if URL_RE.search(t) or HANDLE_ONLY_RE.match(t):
        return False
    return True


def looks_like_dialogue(line):
    t = strip_tags(line)
    return len(t) > 80 or bool(SENTENCE_END_RE.search(t))


def fmt_ms(ms):
    ms = int(max(0, ms))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def line_is_credit(line, in_zone):
    t = strip_tags(line)
    if not t:
        return False
    if URL_RE.search(t) or HANDLE_ONLY_RE.match(t) or HANDLE_CTX_RE.search(t):
        return True
    if CHANNEL_LINE_RE.search(t):
        return True
    if not in_zone:
        return False
    if CREDIT_WITH_BY_RE.search(t) or PERSIAN_CREDIT_CTX_RE.search(t):
        return True
    if CREDIT_RE.match(t):
        # keyword + colon / by / dash, or the whole short line is a credit phrase
        rest = t[1:] if False else t
        if re.search(r"[:：\-–—]\s*\S", rest) or re.search(r"\bby\b", rest, re.I):
            return True
        if len(t) <= 60 and not SENTENCE_END_RE.search(t):
            return True
    return False


def clean_events(events, dry_run=False):
    removals = []
    total = len(events)
    for idx, ev in enumerate(events):
        in_zone = idx < ZONE or idx >= total - ZONE
        # pysubs2 joins lines with a literal \N, not a newline
        lines = re.split(r"(?:\\N|\n)", ev.text)
        keep = []
        i = 0
        while i < len(lines):
            line = lines[i]
            if line_is_credit(line, in_zone):
                removed = [line]
                # swallow a following name-only line in the head/tail zone
                if in_zone and i + 1 < len(lines) and is_name_line(lines[i + 1]) \
                        and not looks_like_dialogue(lines[i + 1]):
                    removed.append(lines[i + 1])
                    i += 1
                removals.append({
                    "cue": idx + 1,
                    "start": ev.start,
                    "end": ev.end,
                    "removed_lines": removed,
                    "whole_cue": len(removed) >= len(lines),
                    "original": ev.text,
                })
                i += 1
                continue
            keep.append(line)
            i += 1
        if not dry_run:
            ev.text = "\\N".join(keep).strip()
    return removals


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inp")
    ap.add_argument("out", nargs="?", default=None)
    ap.add_argument("--shift-ms", type=int, default=0)
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--report", default="CLEAN-REPORT.md")
    ap.add_argument("--dry-run", action="store_true",
                    help="only report what would be removed; write nothing")
    args = ap.parse_args()

    subs = pysubs2.load(args.inp)
    n_before = len(subs.events)

    removals = clean_events(subs.events, dry_run=args.dry_run)

    timing_fixes = []
    if not args.dry_run:
        # chronological order (repair a file that is not already sorted)
        order = sorted(range(len(subs.events)),
                       key=lambda i: (subs.events[i].start, subs.events[i].end))
        if order != list(range(len(subs.events))):
            timing_fixes.append("events were out of chronological order; sorted")
            subs.events = [subs.events[i] for i in order]

        for ev in subs.events:
            ev.start = max(0, int(round(ev.start * args.scale + args.shift_ms)))
            ev.end = max(0, int(round(ev.end * args.scale + args.shift_ms)))
            if ev.end <= ev.start:
                timing_fixes.append(
                    f"cue at {fmt_ms(ev.start)}: end <= start, set end = start+800ms")
                ev.end = ev.start + 800
        for a, b in zip(subs.events, subs.events[1:]):
            if a.end > b.start:
                new_end = max(a.start + 200, b.start - 40)
                timing_fixes.append(
                    f"overlap at {fmt_ms(a.start)}: end {fmt_ms(a.end)} -> {fmt_ms(new_end)}")
                a.end = new_end
        before = len(subs.events)
        subs.events = [e for e in subs.events if e.text.strip()]
        dropped_empty = before - len(subs.events)
        if dropped_empty:
            timing_fixes.append(f"dropped {dropped_empty} empty cue(s)")

    lines = [
        "# Subtitle cleaning / retiming report",
        "",
        f"- Input cues: {n_before}",
        f"- Shift applied: {args.shift_ms} ms; scale applied: {args.scale}",
        f"- Dry run: {args.dry_run}",
        f"- Cues modified or removed: {len(removals)} removal record(s)",
        "" if args.dry_run else f"- Output cues: {len(subs.events)}",
        "",
        "## Removed credit / channel lines",
        "",
    ]
    if removals:
        for r in removals:
            kind = "WHOLE CUE" if r["whole_cue"] else "line(s) in cue"
            lines.append(
                f"- cue #{r['cue']} [{fmt_ms(r['start'])} --> {fmt_ms(r['end'])}] "
                f"({kind}): {r['removed_lines']!r}"
                + ("" if r["whole_cue"] else f" | kept: cue text was {r['original']!r}")
            )
    else:
        lines.append("- none found")
    lines += ["", "## Timing repairs", ""]
    lines += [f"- {t}" for t in timing_fixes] or ["- none"]
    lines.append("")
    report = "\n".join(lines)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(report)
    print(report)

    if not args.dry_run:
        if not args.out:
            print("ERROR: output path required when not --dry-run", file=sys.stderr)
            return 2
        subs.save(args.out, encoding="utf-8")
        print(f"wrote {args.out} ({len(subs.events)} cues)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
