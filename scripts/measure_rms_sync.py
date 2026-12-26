#!/usr/bin/env python3
"""Measure subtitle offset vs speech onsets from RMS envelope dump.

Usage: measure_rms_sync.py RMS.txt SUBTITLE.srt [label]

RMS.txt is ametadata print output (key=lavfi.astats.RMS_level) after
asetnsamples=n=1600 at 16kHz (100ms windows). Speech segments are runs
above an adaptive threshold sustained >=0.3s. Each non-song cue start is
matched to the nearest segment start within +/-12s; delta is robustly
fit linear in cue time. Prints ::notice annotations.
"""
import bisect
import re
import statistics
import sys

PTS_RE = re.compile(r"pts_time[:=]([0-9.eE+-]+)")
RMS_RE = re.compile(r"RMS_level=(-inf|inf|[\-0-9.]+)")


def parse_rms(path):
    pts = []
    cur = None
    for line in open(path, errors="ignore"):
        if line.startswith("frame:"):
            m = PTS_RE.search(line)
            if m:
                try:
                    cur = float(m.group(1))
                except ValueError:
                    cur = None
        elif cur is not None:
            m = RMS_RE.search(line)
            if m:
                if pts and cur == pts[-1][0]:
                    continue
                v = m.group(1)
                try:
                    db = -120.0 if v in ("inf", "-inf") else float(v)
                except ValueError:
                    continue
                pts.append((cur, db))
    return pts


def parse_cues(path):
    text = open(path, encoding="utf-8-sig", errors="ignore").read()
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.splitlines()
        start = None
        body = []
        for i, ln in enumerate(lines):
            m = re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->", ln)
            if m and start is None:
                g = [int(x) for x in m.groups()]
                start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
                body = lines[i + 1:]
                break
        if start is not None:
            cues.append((start, " ".join(body)))
    return cues


def segments_from_rms(pts):
    if not pts:
        return [], 0.0, 0.0, 0.0
    dbs = sorted(d for _t, d in pts)
    n = len(dbs)
    p1 = dbs[int(n * 0.01)]
    p99 = dbs[int(n * 0.99)]
    thr = p1 + 0.45 * (p99 - p1)
    starts = []
    run_start = None
    below_run = 0
    for idx, (t, db) in enumerate(pts):
        if db >= thr:
            if run_start is None:
                run_start = (idx, t)
            below_run = 0
        else:
            if run_start is not None:
                below_run += 1
                if below_run >= 3:
                    s_idx, s_t = run_start
                    if idx - below_run - s_idx >= 3:  # >=0.3s above (incl. current below run start approx)
                        starts.append(s_t)
                    run_start = None
                    below_run = 0
    if run_start is not None:
        s_idx, s_t = run_start
        if len(pts) - s_idx >= 3:
            starts.append(s_t)
    return starts, thr, p1, p99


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
    rms_path, srt_path = sys.argv[1:3]
    label = sys.argv[3] if len(sys.argv) > 3 else "x"
    pts = parse_rms(rms_path)
    starts, thr, p1, p99 = segments_from_rms(pts)
    cues = parse_cues(srt_path)
    print(
        f"::notice title=rms-data-{label}::windows={len(pts)} segments={len(starts)} "
        f"thr={thr:.1f} p1={p1:.1f} p99={p99:.1f} cues={len(cues)}"
    )
    if not starts:
        print(f"::notice title=rms-fit-{label}::no segments")
        return

    matched = []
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
            matched.append((cs, d))

    if not matched:
        print(f"::notice title=rms-fit-{label}::no matched points")
        return

    buckets = {}
    for t, d in matched:
        buckets.setdefault(int(t // 600), []).append(d)
    btxt = " ".join(
        f"b{k*600}s={statistics.median(v):.2f}(n={len(v)})"
        for k, v in sorted(buckets.items())
    )
    print(f"::notice title=rms-buckets-{label}::{btxt}")

    xs = [p[0] for p in matched]
    ys = [p[1] for p in matched]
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
        f"::notice title=rms-fit-{label}::n={len(xs)} a={a:.8f} b={b:.3f} rmse={rmse:.3f} "
        f"delta0={b:.3f} delta3600={a*3600+b:.3f} delta_end={a*t_end+b:.3f}"
    )


if __name__ == "__main__":
    main()
