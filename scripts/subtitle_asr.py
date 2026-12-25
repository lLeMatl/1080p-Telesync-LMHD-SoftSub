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
    block_reduce, classify, cosine_scores, load_cues, refine, smooth,
)


def transcribe_window(model, chunk_f32):
    """Return ASR speech segments [(start_s, end_s), ...] for one window."""
    segments, _info = model.transcribe(
        chunk_f32,
        language="en",
        beam_size=1,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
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
    second = 0.0
    for j, sc in enumerate(scores):
        if abs(int(lags[j]) - int(lags[i])) > 10:
            second = max(second, float(sc))
    off, sc = refine(asr_act, sub_act, bin_sec, int(lags[i]) * step)
    ratio = (sc / second) if second > 0 else float("inf")
    return off, sc, ratio


def robust_fit(points, fallback_off):
    """points: [(centre_s, offset_ms), ...] -> fit dict like the analyzer's."""
    used = list(points)
    slope, intercept = 0.0, fallback_off / 1000.0
    for _ in range(3):
        if len(used) < 2:
            break
        cc = np.array([c for c, _ in used])
        oo = np.array([o for _, o in used])
        slope, intercept = np.polyfit(cc, oo / 1000.0, 1)
        resid = oo - (slope * cc + intercept) * 1000.0
        keep = np.abs(resid) <= 150
        if keep.sum() == len(used) or keep.sum() < 2:
            break
        used = [(c, o) for (c, o), k in zip(used, keep) if k]
    if len(used) >= 2:
        cc = np.array([c for c, _ in used])
        oo = np.array([o for _, o in used])
        slope, intercept = np.polyfit(cc, oo / 1000.0, 1)
        fit_residual = float(np.max(np.abs(oo - (slope * cc + intercept) * 1000.0)))
        spread = float(oo.max() - oo.min())
        median_off = float(np.median(oo))
    elif len(used) == 1:
        fit_residual, spread = 0.0, 0.0
        median_off = float(used[0][1])
        intercept = median_off / 1000.0
        slope = 0.0
    else:
        fit_residual, spread, median_off = 0.0, 0.0, fallback_off
    return {
        "used": used, "slope": float(slope), "intercept": float(intercept),
        "fit_residual": fit_residual, "spread": spread,
        "median_off": median_off,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("srt")
    ap.add_argument("raw")
    ap.add_argument("--sample-rate", type=int, default=16000)
    ap.add_argument("--model", default="base.en")
    ap.add_argument("--win-sec", type=float, default=120.0)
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

    n_windows = args.n_windows or int(max(9, min(33, duration // 300)))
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

    # quality filter, then robust fit
    good = [(c, o) for (c, o, sc, r, ns, nc) in results if r >= 1.05 and sc >= 0.30]
    if len(good) < max(4, n_windows // 3):
        good = [(c, o) for (c, o, sc, r, ns, nc) in results if sc >= 0.30]
    if len(good) < 4:
        good = [(c, o) for (c, o, sc, r, ns, nc) in results]
    fallback_off = float(np.median([o for _, o in good])) if good else 0.0
    fit = robust_fit(good, fallback_off)

    res = {
        "label": "asr",
        "global_off": fit["median_off"],
        "global_score": float(np.median([sc for _, _, sc, _, _, _ in results])) \
            if results else 0.0,
        "global_second": 0.0,
        "ratio": float(np.median([r for _, _, _, r, _, _ in results])) \
            if results else 0.0,
        "windows": [(c, o, sc, r) for (c, o, sc, r, ns, nc) in results],
        "used": fit["used"],
        "slope": fit["slope"], "intercept": fit["intercept"],
        "fit_residual": fit["fit_residual"], "spread": fit["spread"],
        "median_off": fit["median_off"],
        "n_windows": n_windows,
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
        f"- ASR model: {args.model} (int8 CPU), windows: {n_windows} x {win_sec:.0f}s",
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
