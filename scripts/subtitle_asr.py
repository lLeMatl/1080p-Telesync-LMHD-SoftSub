#!/usr/bin/env python3
"""Subtitle sync measurement by ASR (Whisper) speech timing.

For windows sampled evenly across the film:
  * transcribe the audio (English, faster-whisper, VAD on, word timestamps)
  * build the ASR speech-activity track from segment [start, end] spans
  * correlate it with the subtitle-activity track in the same window
    (coarse +-15 s + fine +-0.35 s) -> per-window offset
Then fit offset(t) robustly over all windows:
  constant -> shift only; linear -> scale + shift.

This measures TRUE speech times (immune to music/effects loudness), so
per-window precision is typically a few tens of milliseconds.

Usage:
  subtitle_asr.py subs.srt audio16.raw [--sample-rate 16000]
                  [--model base.en] [--win-sec 120] [--n-windows auto]
                  [--report ASR-REPORT.md] [--env-out asr.env]
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from subtitle_analyze import (  # noqa: E402
    block_reduce, classify, cosine_scores, load_cues, refine,
    robust_linear_fit, smooth,
)


def transcribe_window(model, chunk_f32):
    """Return ASR speech segments [(start_s, end_s), ...] for one window."""
    segments, _info = model.transcribe(
        chunk_f32,
        language="en",
        beam_size=1,
        vad_filter=True,
        vad_parameters={
            "threshold": 0.35,
            "min_speech_duration_ms": 250,
            "min_silence_duration_ms": 500,
        },
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    segs = []
    for s in segments:
        start = float(s.words[0].start) if s.words else float(s.start)
        segs.append((start, float(s.end)))
    return segs


def activity_track(spans, n_bins, bin_sec):
    act = np.zeros(n_bins, dtype=np.float32)
    for (a, b) in spans:
        i0 = max(0, int(a / bin_sec))
        i1 = min(n_bins, int(np.ceil(b / bin_sec)))
        if i1 > i0:
            act[i0:i1] = 1.0
    return act


def window_offset(asr_act, sub_act, bin_sec):
    """Offset (ms) of subtitles vs ASR speech within one window + quality."""
    step = int(round(0.1 / bin_sec))
    a_c = block_reduce(asr_act, step, "max")
    s_c = block_reduce(sub_act, step, "sum")
    max_lag = int(round(15.0 / 0.1))
    lags = np.arange(-max_lag, max_lag + 1)
    scores = cosine_scores(a_c, s_c, lags)
    i = int(np.argmax(scores))
    if abs(int(lags[i])) >= max_lag - 1:
        return float(lags[i]) * 100.0, 0.0, 1.0  # peak at boundary: unreliable
    off, sc = refine(asr_act, sub_act, bin_sec, int(lags[i]) * step)
    # competing-peak score at native resolution, +-15 s in 250 ms steps,
    # excluding +-1 s around the chosen peak (meaningful distinctiveness)
    peak_bin = int(round(off / 1000.0 / bin_sec))
    step_lag = max(1, int(round(0.25 / bin_sec)))
    range_bins = int(round(15.0 / bin_sec))
    excl = int(round(1.0 / bin_sec))
    wide_lags = np.arange(-range_bins, range_bins + 1, step_lag)
    wide = cosine_scores(asr_act, sub_act, wide_lags)
    second = 0.0
    for lg, s in zip(wide_lags, wide):
        if abs(int(lg) - peak_bin) > excl:
            second = max(second, float(s))
    ratio = (sc / second) if second > 0 else float("inf")
    return off, sc, ratio


def robust_fit(points, fallback_off, reject_ms=200.0):
    """Wrap robust_linear_fit (Theil-Sen) into a dict; empty -> fallback."""
    if not points:
        return {"used": [], "slope": 0.0, "intercept": fallback_off / 1000.0,
                "fit_residual": 0.0, "spread": 0.0, "median_off": fallback_off}
    used, slope, intercept, residual, spread, median_off = \
        robust_linear_fit(points, reject_ms=reject_ms)
    return {"used": used, "slope": slope, "intercept": intercept,
            "fit_residual": residual, "spread": spread,
            "median_off": median_off}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("srt")
    ap.add_argument("raw")
    ap.add_argument("--sample-rate", type=int, default=16000)
    ap.add_argument("--model", default="small.en")
    ap.add_argument("--win-sec", type=float, default=180.0)
    ap.add_argument("--n-windows", type=int, default=0,
                    help="0 = auto from duration")
    ap.add_argument("--report", default="ASR-REPORT.md")
    ap.add_argument("--env-out", default="asr.env")
    args = ap.parse_args()

    bin_sec = 0.01
    samples = np.fromfile(args.raw, dtype="<i2").astype(np.float32) / 32768.0
    duration = len(samples) / args.sample_rate
    cues = load_cues(args.srt)
    print(f"audio: {len(samples)} samples, {duration:.3f}s @ {args.sample_rate} Hz; "
          f"cues: {len(cues)}", flush=True)

    n_windows = args.n_windows or int(max(16, min(40, duration // 240)))
    win_sec = args.win_sec
    if duration <= win_sec * 1.5:
        n_windows = 1
        win_sec = duration
    starts = np.linspace(0, max(0.0, duration - win_sec), n_windows) \
        if n_windows > 1 else np.array([0.0])
    print(f"measuring {n_windows} ASR windows of {win_sec:.0f}s", flush=True)

    from faster_whisper import WhisperModel
    model = WhisperModel(args.model, device="cpu", compute_type="int8")
    print(f"whisper model loaded: {args.model}", flush=True)

    results = []  # (centre_s, offset_ms, score, ratio, n_segs, n_cues)
    for wi, w0 in enumerate(starts):
        w1 = min(duration, w0 + win_sec)
        i0 = int(w0 * args.sample_rate)
        i1 = int(w1 * args.sample_rate)
        chunk = samples[i0:i1]
        segs = transcribe_window(model, chunk)
        n_bins = int(np.ceil((w1 - w0) / bin_sec))
        asr_act = smooth(activity_track(segs, n_bins, bin_sec), 5)
        sub_spans = [(s - w0, e - w0) for (s, e) in cues if e > w0 and s < w1]
        sub_act = smooth(activity_track(sub_spans, n_bins, bin_sec), 5)
        off, sc, ratio = window_offset(asr_act, sub_act, bin_sec)
        centre = (w0 + w1) / 2
        results.append((centre, off, sc, ratio, len(segs), len(sub_spans)))
        print(f"window {wi+1}/{n_windows} centre {centre:.0f}s: "
              f"offset {off:+.0f} ms (score {sc:.4f}, ratio {ratio:.2f}, "
              f"asr segs {len(segs)}, cues {len(sub_spans)})", flush=True)

    # tiered quality gates: ASR segment count + cue count + correlation score
    def gate(min_segs, min_cues, min_score):
        return [(c, o) for (c, o, sc, r, ns, nc) in results
                if ns >= min_segs and nc >= min_cues and sc >= min_score]

    good = gate(8, 8, 0.45)
    tier = "strict"
    if len(good) < 8:
        good = gate(5, 5, 0.40)
        tier = "relaxed"
    if len(good) < 6:
        good = gate(3, 3, 0.35)
        tier = "loose"
    if len(good) < 4:
        good = [(c, o) for (c, o, sc, r, ns, nc) in results if sc >= 0.30]
        tier = "minimal"
    fallback_off = float(np.median([o for _, o in good])) if good else 0.0
    fit = robust_fit(good, fallback_off, reject_ms=200.0)

    used_set_exact = set(fit["used"])
    used_ratios = [r for (c, o, sc, r, ns, nc) in results
                   if (c, o) in used_set_exact]
    res = {
        "label": "asr",
        "global_off": fit["median_off"],
        "global_score": float(np.median([sc for _, _, sc, _, _, _ in results])) \
            if results else 0.0,
        "global_second": 0.0,
        "ratio": float(np.median(used_ratios)) if used_ratios else 0.0,
        "windows": [(c, o, sc, r) for (c, o, sc, r, ns, nc) in results],
        "used": fit["used"],
        "slope": fit["slope"], "intercept": fit["intercept"],
        "fit_residual": fit["fit_residual"], "spread": fit["spread"],
        "median_off": fit["median_off"],
        "n_windows": max(len(good), len(fit["used"])),
        "weak_peak": tier != "strict",
    }
    model_name, shift, scale, conf, total_drift = classify(res, duration)

    win_lines = []
    used_set = {(round(c), round(o)) for c, o in fit["used"]}
    for (c, o, sc, r, ns, nc) in results:
        tag = "USED" if (round(c), round(o)) in used_set else "rejected"
        win_lines.append(f"- centre {c:.0f}s: offset {o:+.0f} ms "
                         f"(score {sc:.4f}, ratio {r:.2f}, asr segs {ns}, "
                         f"cues {nc}) [{tag}]")

    lines = [
        "# Subtitle sync analysis (ASR / Whisper)",
        "",
        f"- Audio duration: {duration:.3f} s",
        f"- Subtitle cues: {len(cues)}",
        f"- ASR model: {args.model} (int8 CPU), windows: {n_windows} x {win_sec:.0f}s, "
        f"quality tier: {tier} ({len(good)} windows passed the gate)",
        "",
        "Offset convention: positive = subtitles are LATE relative to speech.",
        "",
        "## Windowed ASR measurements",
        "",
        *win_lines,
        "",
        f"- Windows used in fit: {len(fit['used'])}/{n_windows}; "
        f"median offset {fit['median_off']:+.0f} ms; "
        f"spread of used offsets {fit['spread']:.0f} ms",
        f"- Fitted offset(t) = {fit['slope']:.8f}*t + {fit['intercept']:+.4f} "
        f"(seconds), total drift over film {total_drift:+.0f} ms, "
        f"max fit residual {fit['fit_residual']:.0f} ms",
        "",
        f"## Model: {model_name}",
        f"- Recommended shift: **{shift} ms**",
        f"- Recommended scale: **{scale}**",
        f"- Confidence: **{conf}**",
        "",
    ]
    report = "\n".join(lines)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(report)
    with open(args.env_out, "w", encoding="utf-8") as f:
        f.write(f"GLOBAL_OFFSET_MS={fit['median_off']:.0f}\n")
        f.write(f"DRIFT_MS={fit['slope'] * duration * 1000.0:.0f}\n")
        f.write(f"SPREAD_MS={fit['spread']:.0f}\n")
        f.write(f"TOTAL_DRIFT_MS={total_drift:.0f}\n")
        f.write(f"FIT_RESIDUAL_MS={fit['fit_residual']:.0f}\n")
        f.write(f"FIT_SLOPE={fit['slope']:.8f}\n")
        f.write(f"FIT_INTERCEPT_MS={fit['intercept'] * 1000.0:.0f}\n")
        f.write(f"WINDOWS_USED={len(fit['used'])}\n")
        f.write(f"WINDOWS_TOTAL={n_windows}\n")
        f.write(f"MEDIAN_OFFSET_MS={fit['median_off']:.0f}\n")
        f.write(f"METHOD_USED=asr\n")
        f.write(f"RECOMMENDED_SHIFT_MS={shift}\n")
        f.write(f"RECOMMENDED_SCALE={scale}\n")
        f.write(f"SYNC_MODEL={model_name}\n")
        f.write(f"SYNC_CONFIDENCE={conf}\n")
    print(report, flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
