#!/usr/bin/env python3
"""Correct embedded-subtitle sync against a trusted reference SRT.

Usage: correct_subtitle.py RAW.srt REF.srt OUT.srt

- Matches cues by normalized text between RAW (embedded in film) and
  REF (site SRT, known synced).
- Fits delta(t) = ref_start - raw_start as a linear function of raw_start.
- Matched cues take REF timings (exactly synced), keeping RAW text.
- Unmatched cues that look like fansub credits (position based and/or
  keyword based) are dropped; other unmatched cues are retimed by the fit.
- Aborts (exit 2) when match rate < 0.5 so callers can try another track.
Prints a KEY=VALUE summary to stdout.
"""
import re
import sys

CREDIT_RE = re.compile(
    r"marvelverse|credit|subtitles?\s+(by|from)|timing\s+by|timed\s+by|"
    r"translated\s+by|edited\s+by|کردیت|تایمینگ\s*(از|توسط)|اعتبار|"
    r"ترجمه\s*(از|توسط)|زیرنویس\s*(از|توسط|مجدد)|گروه\s+[^|]{0,24}ترجمه",
    re.I,
)
TIME_RE = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")


def parse_srt(path):
    text = open(path, encoding="utf-8-sig", errors="ignore").read()
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.splitlines()
        timing_idx = None
        times = None
        for i, ln in enumerate(lines):
            m = TIME_RE.search(ln)
            if m:
                timing_idx = i
                g = [int(x) for x in m.groups()]
                start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
                end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0
                times = (start, end)
                break
        if times is None or timing_idx is None:
            continue
        body = "\n".join(lines[timing_idx + 1:]).strip()
        if body:
            cues.append((times[0], times[1], body))
    return cues


def normalize(t):
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"[\u202a-\u202e\u200e\u200f\ufeff]", "", t)
    t = t.replace("♪", " ")
    t = re.sub(r"\s+", " ", t).strip().strip('"').strip()
    return t


def fmt(sec):
    if sec < 0:
        sec = 0.0
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def main():
    raw_path, ref_path, out_path = sys.argv[1:4]
    raw = parse_srt(raw_path)
    ref = parse_srt(ref_path)

    ref_by_text = {}
    for idx, (s, e, t) in enumerate(ref):
        ref_by_text.setdefault(normalize(t), []).append(idx)
    used = set()

    pairs = []  # (raw_idx, ref_idx or None)
    for ri, (rs, _re_, rt) in enumerate(raw):
        cand = ref_by_text.get(normalize(rt), [])
        hit = next((c for c in cand if c not in used), None)
        if hit is not None:
            used.add(hit)
        pairs.append((ri, hit))

    matched = sum(1 for _ri, hit in pairs if hit is not None)
    match_rate = matched / max(1, len(raw))

    # Linear fit delta(t) = a*t + b  (delta = ref_start - raw_start)
    xs = [raw[ri][0] for ri, hit in pairs if hit is not None]
    ys = [ref[hit][0] - raw[ri][0] for ri, hit in pairs if hit is not None]
    a = b = 0.0
    if len(xs) >= 2:
        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        den = sum((x - mx) ** 2 for x in xs)
        if den > 0:
            a = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
            b = my - a * mx

    print(f"total_raw={len(raw)} matched={matched} match_rate={match_rate:.4f}")
    print(f"fit_a={a:.8f} fit_b={b:.3f}")
    if xs:
        print(f"delta_at_0={b:.3f} delta_at_3600={a*3600+b:.3f} delta_at_end={a*xs[-1]+b:.3f}")

    if match_rate < 0.5:
        print("ABORT low match rate")
        sys.exit(2)

    out_cues = []
    dropped = []
    n = len(raw)
    for ri, hit in pairs:
        rs, rend, rt = raw[ri]
        if hit is not None:
            ns, ne = ref[hit][0], ref[hit][1]
        else:
            near_edge = ri < 20 or ri >= n - 20
            if near_edge or CREDIT_RE.search(rt):
                dropped.append(rt.replace("\n", " ")[:100])
                continue
            d = a * rs + b
            ns, ne = rs + d, rend + d
        if ne <= ns:
            ne = ns + 0.5
        out_cues.append((ns, ne, rt))

    out_cues.sort(key=lambda c: c[0])
    with open(out_path, "w", encoding="utf-8") as f:
        for i, (s, e, t) in enumerate(out_cues, 1):
            f.write(f"{i}\n{fmt(s)} --> {fmt(e)}\n{t}\n\n")

    print(f"dropped_credits={len(dropped)}")
    if dropped:
        print("dropped_texts=" + " | ".join(dropped))
    if out_cues:
        print(f"out_first={fmt(out_cues[0][0])}")
        print(f"out_last={fmt(out_cues[-1][0])} out_count={len(out_cues)}")


if __name__ == "__main__":
    main()
