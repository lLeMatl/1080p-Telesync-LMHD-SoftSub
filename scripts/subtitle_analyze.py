#!/usr/bin/env python3
"""Subtitle sync analysis by audio/subtitle envelope correlation.

Method (language-agnostic, no ASR needed):
  * Decode the film audio to mono 8 kHz PCM and compute an RMS envelope.
  * Build a binary "subtitle active" track from the cue timings.
  * Find the lag that maximises cosine similarity between the two tracks.
    lag > 0  means subtitles are LATE (subtitle_time = speech_time + lag).
  * Repeat per third of the film to detect linear drift (clock-rate error,
    e.g. a subtitle authored for 23.976 fps played at 25/50/60 fps):
    a constant offset -> shift only; a linear offset -> scale + shift.
  * A recommendation is printed, but nothing is applied here.

Usage:
  subtitle_analyze.py subs.srt audio.raw [--sample-rate 8000]
                      [--report SYNC-REPORT.md] [--env-out sync.env]
"""
import argparse
import sys

import numpy as np
import pysubs2


def _ms(v):
    """pysubs2 times are int milliseconds; tolerate timedelta across versions."""
    if hasattr(v, "total_seconds"):
        return int(round(v.total_seconds() * 1000))
    return int(v)


def load_subtitle_activity(path, duration_sec, bin_sec):
    subs = pysubs2.load(path)
    n = int(np.ceil(duration_sec / bin_sec))
    act = np.zeros(n, dtype=np.float32)
    cues = []
    for ev in subs.events:
        start = _ms(ev.start) / 1000.0
        end = _ms(ev.end) / 1000.0
        cues.append((start, end, ev.text))
        i0 = max(0, int(start / bin_sec))
        i1 = min(n, int(np.ceil(end / bin_sec)))
        if i1 > i0:
            act[i0:i1] = 1.0
    return subs, cues, act


def rms_envelope(samples_f32, sr, bin_sec):
    spb = int(round(sr * bin_sec))
    n = len(samples_f32) // spb
    trimmed = samples_f32[: n * spb].reshape(n, spb)
    return np.sqrt(np.mean(trimmed * trimmed, axis=1))


def smooth(x, win):
    if win <= 1:
        return x
    kernel = np.ones(win, dtype=x.dtype) / win
    return np.convolve(x, kernel, mode="same")


def best_lag(env, sub, lag_lo, lag_hi):
    """Lag (bins) maximising cosine similarity of env[t] vs sub[t+lag].

    Positive lag => the subtitle track is delayed relative to the audio.
    """
    n = len(env)
    best_lag_v, best_score = 0, -1.0
    scores = {}
    for lag in range(lag_lo, lag_hi + 1):
        if lag >= 0:
            e = env[: n - lag] if lag else env
            s = sub[lag:] if lag else sub
        else:
            e = env[-lag:]
            s = sub[: n + lag]
        if len(e) != len(s):  # defensive: tracks may differ by a bin
            L = min(len(e), len(s))
            e, s = e[:L], s[:L]
        denom = np.sqrt(np.dot(e, e) * np.dot(s, s))
        score = float(np.dot(e, s) / denom) if denom > 0 else 0.0
        scores[lag] = score
        if score > best_score:
            best_lag_v, best_score = lag, score
    # best score outside +-1s of the peak (for confidence)
    second = 0.0
    for lag, score in scores.items():
        if abs(lag - best_lag_v) > max(1, int(round(1.0 / 0.1))):
            second = max(second, score)
    return best_lag_v, best_score, second


def analyse_segment(env, sub, bin_sec, coarse_range_sec=180.0):
    """Return (offset_ms, score, second_score) for one time segment."""
    # never search a lag that is a large fraction of the segment itself
    seg_sec = min(len(env), len(sub)) * bin_sec
    coarse_range_sec = min(coarse_range_sec, 0.15 * seg_sec)
    coarse_bin = 0.1
    # downsample the supplied (10 ms) series to 100 ms for the coarse search
    step = int(round(coarse_bin / bin_sec))
    env_c = env[::step]
    sub_c = sub[::step]
    max_lag = int(round(coarse_range_sec / coarse_bin))
    lag_c, score_c, second_c = best_lag(env_c, sub_c, -max_lag, max_lag)
    if abs(lag_c) >= max_lag:
        print(f"WARNING: coarse peak at search boundary "
              f"({lag_c * coarse_bin:+.1f}s of +-{coarse_range_sec:.0f}s range); "
              f"true offset may exceed the search range", flush=True)
    # refine at native resolution around the coarse peak (+-0.35 s)
    centre = lag_c * step
    max_fine = int(round(0.35 / bin_sec))
    lag_f, score_f, _ = best_lag(env, sub, centre - max_fine, centre + max_fine)
    return lag_f * bin_sec * 1000.0, score_f, second_c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("srt")
    ap.add_argument("raw")
    ap.add_argument("--sample-rate", type=int, default=8000)
    ap.add_argument("--report", default="SYNC-REPORT.md")
    ap.add_argument("--env-out", default="sync.env")
    args = ap.parse_args()

    samples = np.fromfile(args.raw, dtype="<i2").astype(np.float32) / 32768.0
    duration = len(samples) / args.sample_rate
    print(f"audio: {len(samples)} samples, {duration:.3f}s @ {args.sample_rate} Hz", flush=True)

    bin_sec = 0.01  # 10 ms native resolution
    env = smooth(rms_envelope(samples, args.sample_rate, bin_sec), 5)
    del samples
    # robust normalisation of the envelope (music/shouts must not dominate)
    lo, hi = np.percentile(env, [10, 90])
    env = np.clip((env - lo) / max(hi - lo, 1e-9), 0.0, 3.0).astype(np.float32)
    print(f"envelope built: {len(env)} bins", flush=True)

    subs, cues, sub_act = load_subtitle_activity(args.srt, duration, bin_sec)
    sub_act = smooth(sub_act, 5)
    print(f"subtitle cues: {len(cues)}", flush=True)

    # envelope length uses floor(), activity uses ceil(): align before compare
    m = min(len(env), len(sub_act))
    if len(env) != len(sub_act):
        print(f"aligning track lengths: envelope {len(env)} vs activity "
              f"{len(sub_act)} -> {m} bins", flush=True)
    env, sub_act = env[:m], sub_act[:m]

    g_off, g_score, g_second = analyse_segment(env, sub_act, bin_sec)

    thirds = []
    bounds = [(0.0, duration / 3), (duration / 3, 2 * duration / 3),
              (2 * duration / 3, duration)]
    for (t0, t1) in bounds:
        i0, i1 = int(t0 / bin_sec), int(t1 / bin_sec)
        off, sc, _ = analyse_segment(env[i0:i1], sub_act[i0:i1], bin_sec)
        thirds.append(off)
        print(f"third {t0:.0f}-{t1:.0f}s: offset {off:+.0f} ms (score {sc:.4f})")

    centres = np.array([duration / 6, duration / 2, 5 * duration / 6])
    offs = np.array(thirds)
    spread = float(offs.max() - offs.min())
    drift = float(offs[2] - offs[0])
    monotonic = bool(np.all(np.diff(offs) >= 0) or np.all(np.diff(offs) <= 0))
    slope, intercept = np.polyfit(centres, offs / 1000.0, 1)  # offset_sec(t)

    fit_pred = (slope * centres + intercept) * 1000.0
    fit_residual = float(np.max(np.abs(offs - fit_pred))) if len(offs) else 0.0
    total_drift_ms = float(slope) * duration * 1000.0

    if spread <= 120:
        model = "constant offset"
        rec_shift_ms = -int(round(g_off)) if abs(g_off) > 80 else 0
        rec_scale = 1.0
    elif monotonic and fit_residual <= 80 and abs(total_drift_ms) > 250:
        model = "linear drift"
        rec_scale = round(1.0 - float(slope), 6)
        rec_shift_ms = -int(round(float(intercept) * 1000.0))
    else:
        model = "ambiguous - no correction recommended"
        rec_shift_ms = 0
        rec_scale = 1.0

    ratio = (g_score / g_second) if g_second > 0 else float("inf")
    if spread <= 120 and ratio > 1.10 and abs(g_off) <= 30000:
        confidence = "HIGH" if abs(g_off) > 80 else "HIGH (already in sync)"
    elif model == "linear drift" and fit_residual <= 50 and ratio > 1.10:
        confidence = "HIGH"
    elif model == "linear drift":
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    lines = [
        "# Subtitle sync analysis",
        "",
        f"- Audio duration: {duration:.3f} s",
        f"- Subtitle cues: {len(cues)}",
        f"- First cue: {cues[0][0]:.3f}s  Last cue end: {cues[-1][1]:.3f}s",
        "",
        "Offset convention: positive = subtitles are LATE relative to speech.",
        "",
        f"- Global offset: **{g_off:+.0f} ms** (score {g_score:.4f}, "
        f"best competing peak {g_second:.4f}, ratio {ratio:.2f})",
        f"- Third 1 offset: {thirds[0]:+.0f} ms",
        f"- Third 2 offset: {thirds[1]:+.0f} ms",
        f"- Third 3 offset: {thirds[2]:+.0f} ms",
        f"- Spread across thirds: {spread:.0f} ms; drift (3rd-1st): {drift:+.0f} ms",
        f"- Fitted offset(t) = {slope:.8f}*t + {intercept:+.4f} (seconds), "
        f"total drift over film {total_drift_ms:+.0f} ms, max fit residual {fit_residual:.0f} ms",
        "",
        f"## Model: {model}",
        f"- Recommended shift: **{rec_shift_ms} ms**",
        f"- Recommended scale: **{rec_scale}**",
        f"- Confidence: **{confidence}**",
        "",
    ]
    report = "\n".join(lines)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(report)
    with open(args.env_out, "w", encoding="utf-8") as f:
        f.write(f"GLOBAL_OFFSET_MS={g_off:.0f}\n")
        f.write(f"OFFSET_T1_MS={thirds[0]:.0f}\n")
        f.write(f"OFFSET_T2_MS={thirds[1]:.0f}\n")
        f.write(f"OFFSET_T3_MS={thirds[2]:.0f}\n")
        f.write(f"DRIFT_MS={drift:.0f}\n")
        f.write(f"SPREAD_MS={spread:.0f}\n")
        f.write(f"TOTAL_DRIFT_MS={total_drift_ms:.0f}\n")
        f.write(f"FIT_RESIDUAL_MS={fit_residual:.0f}\n")
        f.write(f"GLOBAL_SCORE={g_score:.4f}\n")
        f.write(f"SECOND_SCORE={g_second:.4f}\n")
        f.write(f"RECOMMENDED_SHIFT_MS={rec_shift_ms}\n")
        f.write(f"RECOMMENDED_SCALE={rec_scale}\n")
        f.write(f"SYNC_MODEL={model}\n")
        f.write(f"SYNC_CONFIDENCE={confidence}\n")
    print(report, flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
