#!/usr/bin/env python3
"""Fit residual speech lag from Silero bucket CSV and shift an SRT.

Usage: fit_and_shift.py BUCKETS.csv IN.srt OUT.srt

- BUCKETS.csv columns: start (s), lag (s), corr. Positive lag means
  speech is later than the subtitles, so cues must be DELAYED by lag.
- Robust linear fit lag(t) = a*t + b over buckets with corr >= 0.25,
  with iterative outlier rejection (MAD based).
- Applies shift(t) = a*t + b (evaluated at each cue start) to both cue
  start and end, clamped to [-5, +5] s; times clamped at >= 0.
- Writes the shifted SRT (renumbered, same texts) and prints
  KEY=VALUE summary: fit_a fit_b inliers total shift_at_0 shift_at_end.
"""
import csv
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from correct_subtitle import fmt, parse_srt  # noqa: E402


def robust_fit(t, y):
    keep = np.ones(len(t), dtype=bool)
    a = b = 0.0
    for _ in range(4):
        if keep.sum() < 5:
            break
        A = np.vstack([t[keep], np.ones(int(keep.sum()))]).T
        sol, *_ = np.linalg.lstsq(A, y[keep], rcond=None)
        a, b = float(sol[0]), float(sol[1])
        resid = y - (a * t + b)
        med = np.median(resid[keep])
        mad = np.median(np.abs(resid[keep] - med)) * 1.4826
        thr = max(0.6, 3.0 * mad)
        new_keep = np.abs(resid - med) < thr
        if new_keep.sum() < 5 or (new_keep == keep).all():
            keep = new_keep if new_keep.sum() >= 5 else keep
            break
        keep = new_keep
    return a, b, keep


def main():
    buckets_path, in_path, out_path = sys.argv[1:4]
    starts, lags, corrs = [], [], []
    with open(buckets_path, encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            try:
                c = float(row["corr"])
                if c >= 0.25:
                    starts.append(float(row["start"]))
                    lags.append(float(row["lag"]))
                    corrs.append(c)
            except (KeyError, ValueError):
                continue
    if len(starts) < 5:
        print(f"ABORT too few usable buckets: {len(starts)}")
        sys.exit(2)
    t = np.array(starts)
    y = np.array(lags)
    a, b, keep = robust_fit(t, y)
    a = float(np.clip(a, -0.001, 0.001))
    b = float(np.clip(b, -5.0, 5.0))

    def shift(sec):
        return float(np.clip(a * sec + b, -5.0, 5.0))

    cues = parse_srt(in_path)
    with open(out_path, "w", encoding="utf-8") as f:
        for i, (s, e, body) in enumerate(cues, 1):
            sh = shift(s)
            ns = max(0.0, s + sh)
            ne = max(ns + 0.001, e + sh)
            f.write(f"{i}\n{fmt(ns)} --> {fmt(ne)}\n{body}\n\n")
    print(f"fit_a={a:.8f} fit_b={b:.3f} inliers={int(keep.sum())}/{len(t)} "
          f"shift_at_0={shift(0):.3f} shift_at_3600={shift(3600):.3f} "
          f"shift_at_end={shift(8483):.3f} cues={len(cues)}")


if __name__ == "__main__":
    main()
