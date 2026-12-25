#!/usr/bin/env python3
"""Clean a subtitle file and (optionally) retime it precisely.

Cleaning rules (everything removed is logged in the report; surviving lines
always keep their original timestamps, so sync is never disturbed):

  ANYWHERE in the film:
    * channel/brand identity lines (known brands from the source file,
      e.g. EmpireBestTV / EBTV / MarvelVerse / NestedSubtitle, matched
      after normalising RTL marks, ZWNJ and Arabic diacritics)
    * URL / telegram links and channel @handles
    * promo phrases ("download & watch online", app promos, ...)
    * strong credit formulas ("with pride presents", "translated to
      Persian: <name>", "subtitles by ...", keyword + colon credits)
    * pure-decoration lines (no alphanumeric characters)
  HEAD/TAIL zones (first/last 12 cues) additionally:
    * keyword credit lines (translator / team / source / channel ...),
      including a following short name-only line
  AD CUES: if part of a long cue (>=4s) was removed and every remaining
  line looks like promotion text, the whole cue is removed.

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

ZONE = 12  # cues at the very beginning / end where opener/closer credits live

# ---------------------------------------------------------------- matching ---
_DROP_CHARS = (
    set(range(0x064B, 0x0653))          # Arabic vowel/diacritic marks
    | {0x0670, 0x0640}                   # superscript alef, tatweel
    | {0x200C, 0x200E, 0x200F}           # ZWNJ, LRM, RLM
    | {0x202A, 0x202B, 0x202C, 0x202D, 0x202E}  # bidi embeddings/overrides
    | {0xFEFF}
)


def normalize(line):
    """Lowercase, drop bidi marks/diacritics/ZWNJ, unify ي/ك/ة."""
    t = re.sub(r"<[^>]+>", "", line)
    t = "".join(ch for ch in t if ord(ch) not in _DROP_CHARS)
    t = (t.replace("ي", "ی").replace("ك", "ک").replace("ة", "ه")
           .replace("أ", "ا").replace("إ", "ا").replace("ؤ", "و"))
    return t.lower().strip()


DECOR_HEAD_RE = re.compile(r"^[\s«»\"'“”‘’.:·•\-–—|/\\\[\](){}<>*&]+")
DECOR_TAIL_RE = re.compile(r"[\s«»\"'“”‘’.:·•\-–—|/\\\[\](){}<>*&]+$")


def core_of(norm_text):
    return DECOR_TAIL_RE.sub("", DECOR_HEAD_RE.sub("", norm_text))


def strip_tags(line):
    return re.sub(r"<[^>]+>", "", line).strip()


# Channel / brand identities present in this subtitle (matched on the
# normalised text, so ZWNJ/diacritic variants are caught too).
BRANDS = ("empirebesttv", "ebtv", "امپایربستتیوی", "مارولورس", "nestedsubtitle")

LINK_RE = re.compile(r"(https?://|www\.|t\.me|telegram\.me)\S*", re.I)
HANDLE_RE = re.compile(r"@[\w.]+")
CHANNEL_LINE_RE = re.compile(r"(کانال\s*تلگرام|گروه\s*تلگرام|telegram\s*channel)", re.I)
CREDIT_WITH_BY_RE = re.compile(
    r"\b(subtitles?|translation|translated|transcribed)\b.{0,30}\bby\b", re.I)
KW_COLON_RE = re.compile(
    r"(مترجم(?:ان)?|برگردان|ترجمه|زیرنویس|تنظیم(?:\s*کننده)?|ویرایش(?:گر)?|"
    r"تهیه\s*و\s*تنظیم|کانال|منبع|سرپرست)[^\n:：]{0,25}[:：]")
STRONG_ANYWHERE_RES = (
    re.compile(r"باافتخارتقدیم"),                       # "with pride presents"
    re.compile(r"برگردانبهپارسی"),                      # "translated into Persian"
    re.compile(r"دانلودوتماشایآنلاین"),                 # "download & watch online"
    re.compile(r"کهکشانیازفیلم"),                       # "a galaxy of films.."
)
PROMO_COMBO_RE = re.compile(r"اپلیکیشن")                # + دانلود in same line

CREDIT_RE = re.compile(
    r"^("
    r"زیرنویس(?:\s*فارسی)?|ترجمه|برگردان|مترجم(?:ان)?|تنظیم(?:\s*کننده)?|"
    r"ویرایش(?:گر)?|سرپرست\s*ترجمه|تیم\s*(?:زیرنویس|ترجمه)|"
    r"گروه\s*(?:زیرنویس|ترجمه)|کانال(?:\s*تلگرام)?|وب\s*سایت|سایت\s*منبع|"
    r"منبع|دانلود\s*از|کپی\s*با|تقدیم|با\s*تشکر|سپاس\s*از|تهیه\s*و\s*تنظیم|"
    r"ترجمه\s*و\s*زیرنویس|با\s*افتخار\s*تقدیم|"
    r"subtitles?|translation|translated\s*by|translator|transcription|timing|"
    r"credits?|download(?:ed)?\s*from|source\s*:|visit\s*us|follow\s*us"
    r")",
    re.I,
)
PERSIAN_CREDIT_CTX_RE = re.compile(
    r"(زیرنویس|ترجمه|برگردان).{0,40}(تیم|گروه|کانال|توسط|به\s*وسیله|به\s*پارسی)")
SENTENCE_END_RE = re.compile(r"[.!?؟…]$")

PROMO_WORDS = ("مرجع", "دانلود", "تماشا", "اپلیکیشن", "فیلموسریال",
               "بزرگترین", "قدیمیترین", "حرفهایترین", "کهکشانی", "رسانه")


def is_name_line(line):
    """A short line with no sentence punctuation: likely a person's/group name."""
    t = strip_tags(line)
    if not t or len(t) > 40 or len(t.split()) > 5:
        return False
    if SENTENCE_END_RE.search(t):
        return False
    if LINK_RE.search(t) or HANDLE_RE.fullmatch(t.strip()):
        return False
    return True


def looks_like_dialogue(line):
    t = strip_tags(line)
    return len(t) > 80 or bool(SENTENCE_END_RE.search(t))


def looks_promo(norm_text):
    if len(norm_text) > 120 or SENTENCE_END_RE.search(norm_text):
        return False
    return any(w in norm_text for w in PROMO_WORDS)


def line_is_credit(line, in_zone):
    t = strip_tags(line)
    if not t:
        return False
    if not any(ch.isalnum() for ch in t):
        return True  # pure decoration (".:: ::." etc.)
    n = normalize(line)
    core = core_of(n)

    # --- channel / brand identity: remove anywhere -------------------------
    if any(b in n for b in BRANDS):
        return True
    if core == "nested":
        return True
    if CHANNEL_LINE_RE.search(t):
        return True

    # --- links and handles: remove anywhere --------------------------------
    if LINK_RE.search(t):
        return True
    m = HANDLE_RE.search(t)
    if m:
        handle = m.group(0).lower()
        if ("t.me" in n or "telegram" in n or "تلگرام" in n or "کانال" in n
                or len(n) <= 45 or "sub" in handle or "tv" in handle
                or any(b in normalize(handle) for b in BRANDS)):
            return True

    # --- strong credit / promo formulas: remove anywhere -------------------
    if any(r.search(n) for r in STRONG_ANYWHERE_RES):
        return True
    if "برگردان" in n and ("بهپارسی" in n or ":" in t or "：" in t):
        return True
    if CREDIT_WITH_BY_RE.search(t):
        return True
    if PROMO_COMBO_RE.search(n) and "دانلود" in n:
        return True
    # keyword + colon credit in a short line (translator/team credits can
    # also appear mid-film in ad cards)
    if len(t) <= 90 and KW_COLON_RE.search(t):
        return True

    if not in_zone:
        return False

    # --- head/tail zone credits --------------------------------------------
    if PERSIAN_CREDIT_CTX_RE.search(t):
        return True
    if "تقدیم" in n and len(n) <= 70 and not SENTENCE_END_RE.search(t):
        return True
    if CREDIT_RE.match(core):
        if re.search(r"[:：\-–—]\s*\S", core) or re.search(r"\bby\b", core) \
                or "توسط" in core:
            return True
        if len(core) <= 60 and not SENTENCE_END_RE.search(t):
            return True
    return False


def clean_events(events, dry_run=False):
    removals = []
    total = len(events)
    for idx, ev in enumerate(events):
        in_zone = idx < ZONE or idx >= total - ZONE
        # pysubs2 joins lines with a literal \N, not a newline
        lines = re.split(r"(?:\\N|\n)", ev.text)
        keep, removed_all = [], []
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
                removed_all.extend(removed)
                i += 1
                continue
            keep.append(line)
            i += 1
        # ad-cue sweep: cue partly removed and everything left is promo text
        if removed_all and keep and (ev.end - ev.start >= 4000) \
                and all(looks_promo(normalize(k)) for k in keep):
            removed_all.extend(keep)
            keep = []
        if removed_all:
            removals.append({
                "cue": idx + 1,
                "start": ev.start,
                "end": ev.end,
                "removed_lines": removed_all,
                "whole_cue": not keep,
                "original": ev.text,
            })
        if not dry_run:
            ev.text = "\\N".join(keep).strip()
    return removals


def fmt_ms(ms):
    ms = int(max(0, ms))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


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
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
