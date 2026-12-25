#!/usr/bin/env python3
"""Subtitle sync analysis by speech-band envelope correlation.

Method (language-agnostic, no ASR needed):
  * Decode film audio to mono 8 kHz PCM.
  * STFT (25 ms window / 10 ms hop), speech band 300-3400 Hz:
      - band-energy envelope (primary signal)
      - spectral-flux onset envelope (secondary signal)
  * Correlate band-energy vs subtitle activity (primary) and
    flux vs subtitle cue-start impulses (secondary): find the lag that
    maximises cosine similarity. lag > 0 means subtitles are LATE.
  * Repeat the measurement in windows across the film and fit offset(t)
    robustly (two-pass residual rejection):
      constant offset -> shift only; linear offset -> scale + shift.
  * The primary measurement is used when decisive; otherwise the
    secondary; otherwise the report says "ambiguous" (no correction).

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


def load_cues(path):
    subs = pysubs2.load(path)
    return [(_ms(ev.start) / 1000.0, _ms(ev.end) / 1000.0) for ev in subs.events]


def stft_envelopes(samples_f32, sr, hop_sec=0.01, win_sec=0.025):
    """Return (band_energy_env, spectral_flux) at hop_sec resolution."""
    win = int(round(win_sec * sr))
    hop = int(round(hop_sec * sr))
    nfft = 256
    window = np.hanning(win).astype(np.float32)
    lo, hi = 10, 110  # bins ~312 Hz .. ~3437 Hz at 8 kHz / 256-pt FFT
    n_frames = 1 + max(0, (len(samples_f32) - win) // hop)
    energy = np.zeros(n_frames, dtype=np.float32)
    flux = np.zeros(n_frames, dtype=np.float32)
    prev = None
    chunk = 8192
    for start in range(0, n_frames, chunk):
        end = min(start + chunk, n_frames)
        a0 = start * hop
        seg = samples_f32[a0:(end - 1) * hop + win]
        frames = np.lib.stride_tricks.sliding_window_view(seg, win)[::hop]
        mags = np.abs(np.fft.rfft(frames * window, n=nfft, axis=1)).astype(np.float32)
        mags = mags[:, lo:hi]
        energy[start:end] = np.sqrt(np.sum(mags * mags, axis=1))
        if prev is not None and len(mags):
            flux[start] = float(np.maximum(mags[0] - prev, 0).sum())
        d = np.maximum(np.diff(mags, axis=0), 0)
        flux[start + 1:start + 1 + len(d)] = d.sum(axis=1)
        if len(mags):
            prev = mags[-1]
    return energy, flux


def smooth(x, win):
    if win <= 1:
        return x
    kernel = np.ones(win, dtype=x.dtype) / win
    return np.convolve(x, kernel, mode="same")


def normalize_clip(x, lo_p, hi_p, cap=3.0):
    lo, hi = np.percentile(x, [lo_p, hi_p])
    return np.clip((x - lo) / max(hi - lo, 1e-9), 0.0, cap).astype(np.float32)


def block_reduce(x, step, mode):
    n = (len(x) // step) * step
    x = x[:n].reshape(-1, step)
    return x.max(axis=1) if mode == "max" else x.sum(axis=1)


def cosine_scores(env, sub, lags):
    """Cosine similarity of env[t] vs sub[t+lag] for each lag in `lags`."""
    n = min(len(env), len(sub))
    env, sub = env[:n], sub[:n]
    out = np.empty(len(lags), dtype=np.float64)
    for k, lag in enumerate(lags):
        lag = int(lag)
        if lag >= 0:
            e, s = env[: n - lag], sub[lag:]
        else:
            e, s = env[-lag:], sub[: n + lag]
        denom = np.sqrt(np.dot(e, e) * np.dot(s, s))
        out[k] = float(np.dot(e, s) / denom) if denom > 0 else 0.0
    return out


def best_from_scores(scores, lags, exclude_bins):
    i = int(np.argmax(scores))
    second = 0.0
    for j, sc in enumerate(scores):
        if abs(int(lags[j]) - int(lags[i])) > exclude_bins:
            second = max(second, float(sc))
    return int(lags[i]), float(scores[i]), second


def coarse_scores(env, sub, bin_sec, range_sec, coarse_bin=0.1):
    step = int(round(coarse_bin / bin_sec))
    env_c = block_reduce(env, step, "max")
    sub_c = block_reduce(sub, step, "sum")
    max_lag = int(round(range_sec / coarse_bin))
    lags = np.arange(-max_lag, max_lag + 1)
    return cosine_scores(env_c, sub_c, lags), lags, step


def refine(env, sub, bin_sec, centre_bin, half_sec=0.35):
    max_fine = int(round(half_sec / bin_sec))
    lags = np.arange(centre_bin - max_fine, centre_bin + max_fine + 1)
    scores = cosine_scores(env, sub, lags)
    j = int(np.argmax(scores))
    return int(lags[j]) * bin_sec * 1000.0, float(scores[j])


def robust_linear_fit(points, reject_ms=250.0):
    """Theil-Sen init + iterative LS refit with outlier rejection.

    points: [(centre_s, offset_ms), ...]
    Returns (used, slope, intercept_s, fit_residual_ms, spread_ms, median_off_ms).
    """
    pts = list(points)
    if not pts:
        return [], 0.0, 0.0, 0.0, 0.0, 0.0
    if len(pts) == 1:
        return pts, 0.0, pts[0][1] / 1000.0, 0.0, 0.0, float(pts[0][1])
    slopes = []
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            dx = pts[j][0] - pts[i][0]
            if abs(dx) > 1e-9:
                slopes.append(((pts[j][1] - pts[i][1]) / 1000.0) / dx)
    slope = float(np.median(slopes)) if slopes else 0.0
    intercept = float(np.median([o / 1000.0 - slope * c for c, o in pts]))
    used = pts
    for _ in range(4):
        resid = np.array([o - (slope * c + intercept) * 1000.0 for c, o in used])
        keep = np.abs(resid) <= reject_ms
        if keep.sum() == len(used) or keep.sum() < 2:
            break
        used = [p for p, k in zip(used, keep) if k]
        cc = np.array([c for c, _ in used])
        oo = np.array([o for _, o in used])
        slope, intercept = np.polyfit(cc, oo / 1000.0, 1)
    if len(used) >= 2:
        cc = np.array([c for c, _ in used])
        oo = np.array([o for _, o in used])
        slope, intercept = np.polyfit(cc, oo / 1000.0, 1)
        resid = oo - (slope * cc + intercept) * 1000.0
        # 90th-percentile absolute residual (robust to a few noisy windows)
        fit_residual = float(np.percentile(np.abs(resid), 90))
        return (used, float(slope), float(intercept),
                fit_residual, float(oo.max() - oo.min()),
                float(np.median(oo)))
    median_off = float(used[0][1])
    return used, 0.0, median_off / 1000.0, 0.0, 0.0, median_off


def measure(env, sub, bin_sec, duration, n_windows, label):
    """Global search + windowed robust fit for one signal pair."""
    # global stage 1: +-20 s
    scores, lags, step = coarse_scores(env, sub, bin_sec, 20.0)
    lag_c, _, second_c = best_from_scores(scores, lags, 10)
    g_off, g_score = refine(env, sub, bin_sec, lag_c * step)
    # second score from the coarse curve (outside +-1 s of the peak)
    _, _, second_c = best_from_scores(scores, lags, 10)
    ratio = (g_score / second_c) if second_c > 0 else float("inf")
    print(f"[{label}] global +-20s: offset {g_off:+.0f} ms score {g_score:.4f} "
          f"second {second_c:.4f} ratio {ratio:.2f}", flush=True)
    if ratio < 1.10:
        scores2, lags2, _ = coarse_scores(env, sub, bin_sec, 300.0)
        lag2, _, sec2 = best_from_scores(scores2, lags2, 10)
        off2, sc2 = refine(env, sub, bin_sec, lag2 * step)
        ratio2 = (sc2 / sec2) if sec2 > 0 else float("inf")
        print(f"[{label}] global +-300s: offset {off2:+.0f} ms score {sc2:.4f} "
              f"second {sec2:.4f} ratio {ratio2:.2f}", flush=True)
        if ratio2 > ratio:
            g_off, g_score, second_c, ratio = off2, sc2, sec2, ratio2

    # windowed measurements around the global anchor
    win_len = duration / n_windows
    windows = []
    anchor_bin = int(round(g_off / 1000.0 / bin_sec))
    for w in range(n_windows):
        t0 = w * win_len
        i0, i1 = int(t0 / bin_sec), int((t0 + win_len) / bin_sec)
        f_seg, s_seg = env[i0:i1], sub[i0:i1]
        f_c = block_reduce(f_seg, step, "max")
        s_c = block_reduce(s_seg, step, "sum")
        anchor_c = anchor_bin // step
        wl = np.arange(anchor_c - 100, anchor_c + 101)
        wscores = cosine_scores(f_c, s_c, wl)
        lag_cw, _, sec_cw = best_from_scores(wscores, wl, 10)
        off, sc = refine(f_seg, s_seg, bin_sec, lag_cw * step)
        wr = (sc / sec_cw) if sec_cw > 0 else float("inf")
        windows.append((t0 + win_len / 2, off, sc, wr))
        print(f"[{label}] window {w+1}/{n_windows} centre {t0 + win_len/2:.0f}s: "
              f"offset {off:+.0f} ms (score {sc:.4f}, ratio {wr:.2f})", flush=True)

    # robust linear fit (Theil-Sen + rejection). When per-window peaks are
    # weak (e.g. drift smearing on a noisy film) fall back to all scored
    # windows and mark the measurement "weak_peak" (caps confidence).
    ratio_filtered = [(c, o) for (c, o, sc, wr) in windows if wr >= 1.05]
    weak_peak = len(ratio_filtered) < max(2, int(0.34 * n_windows))
    if weak_peak:
        used_in = [(c, o) for (c, o, sc, wr) in windows if sc >= 0.30]
        if len(used_in) < 2:
            used_in = [(c, o) for (c, o, sc, wr) in windows]
    else:
        used_in = ratio_filtered
    used, slope, intercept, fit_residual, spread, median_off = \
        robust_linear_fit(used_in, reject_ms=250.0)
    if not used:
        slope, intercept, median_off = 0.0, g_off / 1000.0, g_off

    return {
        "label": label,
        "global_off": g_off, "global_score": g_score,
        "global_second": second_c, "ratio": ratio,
        "windows": windows, "used": used,
        "slope": float(slope), "intercept": float(intercept),
        "fit_residual": fit_residual, "spread": spread,
        "median_off": median_off,
        "n_windows": n_windows,
        "weak_peak": weak_peak,
    }


def classify(res, duration):
    """Return (model, shift_ms, scale, confidence, total_drift_ms)."""
    total_drift = res["slope"] * duration * 1000.0
    n_used = len(res["used"])
    n_win = res["n_windows"]
    min_used = 3 if n_win <= 4 else 4
    drift_min_ms = 250.0 if duration > 2000 else 120.0
    weak = bool(res.get("weak_peak"))
    # fit_residual is the p90 absolute residual (ms)
    resid_gate = 400.0 if weak else 300.0
    resid_drift_limit = 350.0 if weak else 200.0
    resid_med_limit = 350.0 if weak else 250.0
    if n_used < min_used or res["fit_residual"] > resid_gate:
        return "ambiguous - no correction recommended", 0, 1.0, "LOW", total_drift
    if res["spread"] <= 120:
        model = "constant offset"
        shift = -int(round(res["median_off"])) if abs(res["median_off"]) > 80 else 0
        scale = 1.0
    elif res["fit_residual"] <= resid_drift_limit and abs(total_drift) > drift_min_ms:
        model = "linear drift"
        scale = round(1.0 - res["slope"], 6)
        shift = -int(round(res["intercept"] * 1000.0))
    else:
        return "ambiguous - no correction recommended", 0, 1.0, "LOW", total_drift
    high_need = max(3, int(0.66 * n_win))
    med_need = max(3, int(0.5 * n_win))
    if not weak and n_used >= high_need and res["ratio"] >= 1.15 \
            and res["fit_residual"] <= 150:
        conf = "HIGH"
    elif n_used >= med_need and res["fit_residual"] <= resid_med_limit:
        conf = "MEDIUM"
    else:
        return "ambiguous - no correction recommended", 0, 1.0, "LOW", total_drift
    return model, shift, scale, conf, total_drift


def build_tracks(cues, duration, bin_sec):
    n = int(np.ceil(duration / bin_sec))
    starts = np.zeros(n, dtype=np.float32)
    act = np.zeros(n, dtype=np.float32)
    for (s, e) in cues:
        i0 = int(s / bin_sec)
        if 0 <= i0 < n:
            starts[i0] = 1.0
        j0, j1 = max(0, i0), min(n, int(np.ceil(e / bin_sec)))
        if j1 > j0:
            act[j0:j1] = 1.0
    return starts, act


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
    print(f"audio: {len(samples)} samples, {duration:.3f}s @ {args.sample_rate} Hz",
          flush=True)

    bin_sec = 0.01
    cues = load_cues(args.srt)
    print(f"subtitle cues: {len(cues)}", flush=True)

    energy, flux = stft_envelopes(samples, args.sample_rate, hop_sec=bin_sec)
    del samples
    band_env = normalize_clip(smooth(energy, 5), 10, 90)
    flux_n = normalize_clip(smooth(flux, 3), 50, 99)
    print(f"envelopes built: {len(band_env)} bins", flush=True)

    starts_raw, act_raw = build_tracks(cues, duration, bin_sec)
    starts = smooth(starts_raw, 11)
    act = smooth(act_raw, 5)

    m = min(len(band_env), len(flux_n), len(starts), len(act))
    if not (len(band_env) == len(flux_n) == len(starts) == len(act)):
        print(f"aligning track lengths to {m} bins", flush=True)
    band_env, flux_n = band_env[:m], flux_n[:m]
    starts, act = starts[:m], act[:m]
    duration = m * bin_sec

    if len(cues) >= 480:
        n_windows = 12
    else:
        n_windows = max(3, min(12, len(cues) // 30))

    primary = measure(band_env, act, bin_sec, duration, n_windows, "band-energy")
    secondary = measure(flux_n, starts, bin_sec, duration, n_windows, "onset-flux")

    p_model, p_shift, p_scale, p_conf, p_drift = classify(primary, duration)
    s_model, s_shift, s_scale, s_conf, s_drift = classify(secondary, duration)

    chosen, method = None, "none"
    if p_model != "ambiguous - no correction recommended":
        chosen = (primary, p_model, p_shift, p_scale, p_conf, p_drift)
        method = "band-energy"
    elif s_model != "ambiguous - no correction recommended":
        chosen = (secondary, s_model, s_shift, s_scale, s_conf, s_drift)
        method = "onset-flux"

    if chosen is None:
        model = "ambiguous - no correction recommended"
        rec_shift_ms, rec_scale, confidence = 0, 1.0, "LOW"
        res = primary
        total_drift_ms = p_drift
    else:
        res, model, rec_shift_ms, rec_scale, confidence, total_drift_ms = chosen

    def fitted_at(t):
        return res["slope"] * t * 1000.0 + res["intercept"] * 1000.0

    if model == "linear drift":
        t1, t2, t3 = fitted_at(duration / 6), fitted_at(duration / 2), \
            fitted_at(5 * duration / 6)
    else:
        t1 = t2 = t3 = res["median_off"]

    used_set = {(round(c), round(o)) for c, o in res["used"]}
    win_lines = []
    for (c, o, sc, wr) in res["windows"]:
        tag = "USED" if (round(c), round(o)) in used_set else "rejected"
        win_lines.append(f"- centre {c:.0f}s: offset {o:+.0f} ms "
                         f"(score {sc:.4f}, ratio {wr:.2f}) [{tag}]")

    lines = [
        "# Subtitle sync analysis",
        "",
        f"- Audio duration: {duration:.3f} s",
        f"- Subtitle cues: {len(cues)}",
        f"- First cue: {cues[0][0]:.3f}s  Last cue end: {cues[-1][1]:.3f}s",
        "",
        "Offset convention: positive = subtitles are LATE relative to speech.",
        "",
        f"- Primary (band-energy): global {primary['global_off']:+.0f} ms "
        f"(score {primary['global_score']:.4f}, ratio {primary['ratio']:.2f}), "
        f"median window offset {primary['median_off']:+.0f} ms, "
        f"model: {p_model}, shift {p_shift} ms, scale {p_scale}, conf {p_conf}",
        f"- Secondary (onset-flux): global {secondary['global_off']:+.0f} ms "
        f"(score {secondary['global_score']:.4f}, ratio {secondary['ratio']:.2f}), "
        f"median window offset {secondary['median_off']:+.0f} ms, "
        f"model: {s_model}, shift {s_shift} ms, scale {s_scale}, conf {s_conf}",
        f"- Method used for recommendation: **{method}**",
        "",
        "## Windowed measurements (chosen method)",
        "",
        *win_lines,
        "",
        f"- Windows used in fit: {len(res['used'])}/{res['n_windows']}; "
        f"median offset {res['median_off']:+.0f} ms; "
        f"spread of used offsets {res['spread']:.0f} ms",
        f"- Fitted offset(t) = {res['slope']:.8f}*t + {res['intercept']:+.4f} "
        f"(seconds), total drift over film {total_drift_ms:+.0f} ms, "
        f"max fit residual {res['fit_residual']:.0f} ms",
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
        f.write(f"GLOBAL_OFFSET_MS={res['global_off']:.0f}\n")
        f.write(f"OFFSET_T1_MS={t1:.0f}\n")
        f.write(f"OFFSET_T2_MS={t2:.0f}\n")
        f.write(f"OFFSET_T3_MS={t3:.0f}\n")
        f.write(f"DRIFT_MS={t3 - t1:.0f}\n")
        f.write(f"SPREAD_MS={res['spread']:.0f}\n")
        f.write(f"TOTAL_DRIFT_MS={total_drift_ms:.0f}\n")
        f.write(f"FIT_RESIDUAL_MS={res['fit_residual']:.0f}\n")
        f.write(f"GLOBAL_SCORE={res['global_score']:.4f}\n")
        f.write(f"SECOND_SCORE={res['global_second']:.4f}\n")
        f.write(f"WINDOWS_USED={len(res['used'])}\n")
        f.write(f"MEDIAN_OFFSET_MS={res['median_off']:.0f}\n")
        f.write(f"METHOD_USED={method}\n")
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
