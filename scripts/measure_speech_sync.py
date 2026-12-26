#!/usr/bin/env python3
"""Measure subtitle offset vs actual speech onsets.

Usage: measure_speech_sync.py SILENCE_LOG SUBTITLE.srt

Reads ffmpeg silencedetect output (silence_start/silence_end lines),
derives speech segment starts, matches each non-song cue start to the
nearest speech start within +/-12s, then robustly fits
delta(t) = speech_start - cue_start as a linear function of cue time.
Prints ::notice annotations.
"""
import bisect
import re
import statistics
import sys

SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.]+)")
SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.]+)")
TIME_RE = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->")


def parse_cues(path):
    text = open(path, encoding="utf-8-sig", errors="ignore").read()
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.splitlines()
        start = None
        body_lines = []
        for i, ln in enumerate(lines):
            m = TIME_RE.search(ln)
            if m and start is None:
                g = [int(x) for x in m.groups()]
                start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
                body_lines = lines[i + 1:]
                break
        if start is not None:
            cues.append((start, " ".join(body_lines)))
    return cues


def speech_starts(log_path):
    silences = []
    cur_start = None
    for line in open(log_path, errors="ignore"):
        m = SILENCE_START_RE.search(line)
        if m:
            cur_start = float(m.group(1))
            continue
        m = SILENCE_END_RE.search(line)
        if m and cur_start is not None:
            silences.append((cur_start, float(m.group(1))))
            cur_start = None
    starts = []
    prev_end = 0.0
    for s, e in silences:
        if s - prev_end >= 0.4:  # real speech segment before this silence
            starts.append(prev_end)
        prev_end = e
    return starts


def fit(xs, ys):
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return 0.0, my
    a = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    return a, my - a * mx


def main():
    log_path, srt_path = sys.argv[1:3]
    label = sys.argv[3] if len(sys.argv) > 3 else "x"
    starts = speech_starts(log_path)
    cues = parse_cues(srt_path)
    print(f"::notice title=speech-data-{label}::speech_segments={len(starts)} cues={len(cues)}")

    pts = []  # (cue_start, delta)
    for cs, body in cues:
        if "♪" in body:
            continue
        i = bisect.bisect_left(starts, cs)
        cands = []
        if i < len(starts):
            cands.append(starts[i] - cs)
        if i > 0:
            cands.append(starts[i - 1] - cs)
        if not cands:
            continue
        d = min(cands, key=abs)
        if abs(d) <= 12:
            pts.append((cs, d))

    if not pts:
        print(f"::notice title=speech-fit-{label}::no points")
        return

    # Bucket medians (10-minute buckets)
    buckets = {}
    for t, d in pts:
        buckets.setdefault(int(t // 600), []).append(d)
    btxt = " ".join(
        f"b{k*600}s={statistics.median(v):.2f}(n={len(v)})"
        for k, v in sorted(buckets.items())
    )
    print(f"::notice title=speech-buckets-{label}::{btxt}")

    # First-cue spot check
    if cues:
        c0 = cues[0][0]
        near = [round(s - c0, 2) for s in starts if abs(s - c0) <= 15]
        print(f"::notice title=first-cue-{label}::cue0_start={c0:.3f} nearest_speech_deltas={near[:5]}")

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    a, b = fit(xs, ys)
    for _ in range(2):
        keep = [(x, y) for x, y in zip(xs, ys) if abs(y - (a * x + b)) <= 2.5]
        if len(keep) < 10:
            break
        xs = [p[0] for p in keep]
        ys = [p[1] for p in keep]
        a, b = fit(xs, ys)
    resid = [y - (a * x + b) for x, y in zip(xs, ys)]
    rmse = (sum(r * r for r in resid) / len(resid)) ** 0.5 if resid else 0.0
    t_end = cues[-1][0]
    print(
        f"::notice title=speech-fit-{label}::n={len(xs)} a={a:.8f} b={b:.3f} rmse={rmse:.3f} "
        f"delta0={b:.3f} delta3600={a*3600+b:.3f} delta_end={a*t_end+b:.3f}"
    )


if __name__ == "__main__":
    main()
