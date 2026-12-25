#!/usr/bin/env python3
"""A/V quality measurements: frame timing, cadence, AV sync, audio lag.

Subcommands:
  packets  packets.tsv            -> frame-duration stats from ffprobe packet PTS
  avsync   audio.rawdata FILM     -> audio-vs-video lag: spectral-flux onsets
                                     (audio) vs luma-flash derivative (video)
                                     in the loudest windows of the film
  audiolag old.rawdata new.rawdata-> lag of new audio vs old audio
                                     (envelope cross-correlation)

Conventions: positive lag = the second signal is LATER than the first.
"""
import argparse
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from subtitle_analyze import (  # noqa: E402
    block_reduce, cosine_scores, normalize_clip, refine, smooth,
    stft_envelopes,
)


# ------------------------------------------------------------------ packets --
import re as _re

_NUM_RE = _re.compile(r"-?\d+\.\d+(?:e[+-]?\d+)?|-?\d+")


def cmd_packets(args):
    pts = []
    skipped = 0
    sample_lines = []
    with open(args.tsv) as f:
        for i, line in enumerate(f):
            if i < 3:
                sample_lines.append(line.strip())
            m = _NUM_RE.findall(line)
            if not m:
                skipped += 1
                continue
            try:
                v = float(m[0])
            except ValueError:
                skipped += 1
                continue
            # pts_time is non-negative and within the film duration range
            if -1.0 <= v <= 100000.0:
                pts.append(v)
            else:
                skipped += 1
    pts = np.array(sorted(pts), dtype=np.float64)
    if len(pts) < 3:
        diag = "\n".join([
            "## Frame timing (packet PTS)",
            "",
            f"- ERROR: only {len(pts)} numeric PTS values parsed "
            f"({skipped} lines skipped)",
            "- First input lines:",
            "",
            "```",
            *sample_lines,
            "```",
            "",
        ])
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(diag)
        open(args.env_out, "w").close()
        print(diag, flush=True)
        return 0
    d = np.diff(pts) * 1000.0  # ms
    med = float(np.median(d))
    mean = float(np.mean(d))
    std = float(np.std(d))
    gap_thr = 1.5 * med
    short_thr = 0.5 * med
    gaps = [(float(pts[i]), float(d[i])) for i in range(len(d)) if d[i] > gap_thr]
    shorts = int(np.sum(d < short_thr))
    zeros = int(np.sum(d < 0.001))
    gaps_sorted = sorted(gaps, key=lambda x: -x[1])[:15]
    # fps from span: Matroska timestamps are quantized to 1 ms, so the
    # median delta (16 or 17 ms) is a biased fps estimator.
    span = float(pts[-1] - pts[0])
    fps = (len(pts) - 1) / span if span > 0 else 0.0
    print(f"packets: {len(pts)} frames, span {pts[-1]-pts[0]:.3f}s")
    print(f"frame duration ms: median {med:.3f} mean {mean:.3f} std {std:.3f} "
          f"min {float(d.min()):.3f} max {float(d.max()):.3f}")
    print(f"implied fps: {fps:.4f}; gaps>1.5x median: {len(gaps)}; "
          f"short<0.5x: {shorts}; zero-delta: {zeros}")
    lines = [
        "## Frame timing (packet PTS)",
        "",
        f"- Frames (video packets): {len(pts)}",
        f"- Span: {pts[-1]-pts[0]:.3f} s; implied fps (from span): {fps:.4f}",
        f"- Frame duration: median {med:.3f} ms, mean {mean:.3f} ms, "
        f"std {std:.3f} ms, min {float(d.min()):.3f} ms, max {float(d.max()):.3f} ms",
        f"- Gaps >1.5x median: {len(gaps)}; short deltas <0.5x median: {shorts}; "
        f"zero deltas: {zeros}",
        "- Note: Matroska timestamps are quantized to 1 ms, so frame durations "
        "alternate 16/17 ms around the true 16.667 ms (std is quantization, "
        "not jitter).",
        "",
        "Top gaps (time s -> gap ms):",
        "",
    ]
    if gaps_sorted:
        lines += [f"- {t:.3f}s -> {g:.1f} ms" for t, g in gaps_sorted]
    else:
        lines.append("- none")
    lines.append("")
    report = "\n".join(lines)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(report)
    with open(args.env_out, "w") as f:
        f.write(f"PKT_COUNT={len(pts)}\n")
        f.write(f"FRAME_MEDIAN_MS={med:.3f}\n")
        f.write(f"FRAME_MEAN_MS={mean:.3f}\n")
        f.write(f"FRAME_STD_MS={std:.3f}\n")
        f.write(f"IMPLIED_FPS={fps:.4f}\n")
        f.write(f"GAP_COUNT_1P5={len(gaps)}\n")
        f.write(f"SHORT_COUNT={shorts}\n")
        f.write(f"ZERO_COUNT={zeros}\n")
        f.write(f"MAX_GAP_MS={float(d.max()):.3f}\n")
        if gaps_sorted:
            f.write(f"MAX_GAP_AT_S={gaps_sorted[0][0]:.3f}\n")
    print(report)
    return 0


# ------------------------------------------------------------------- avsync --
def best_lag_interp(scores, lags):
    i = int(np.argmax(scores))
    delta = 0.0
    if 0 < i < len(scores) - 1:
        a, b, c = float(scores[i - 1]), float(scores[i]), float(scores[i + 1])
        denom = (a - 2 * b + c)
        if denom != 0:
            delta = 0.5 * (a - c) / denom
            delta = float(np.clip(delta, -1.0, 1.0))
    return float(lags[i]) + delta, float(scores[i])


def _detrend(x, win):
    """x minus its moving average (win samples): keeps transients only."""
    if win <= 1 or len(x) < win:
        return x - float(np.mean(x))
    ker = np.ones(win, dtype=np.float64) / win
    base = np.convolve(x.astype(np.float64), ker, mode="same")
    return x.astype(np.float64) - base


def pearson_lag(a, b, bin_sec=0.01, max_lag_sec=1.5, detrend_sec=2.0):
    """Lag (ms) of b vs a via detrended Pearson correlation.

    Positive = b (audio) later than a (video).  Plain cosine similarity on
    non-negative envelopes is badly biased for dense film signals (the
    correlation curve is almost flat, ratio ~1.0); mean-subtraction plus
    ~2 s detrending emphasises event timing instead of bulk overlap.
    """
    n = min(len(a), len(b))
    a = np.asarray(a[:n], dtype=np.float64)
    b = np.asarray(b[:n], dtype=np.float64)
    win = max(3, int(round(detrend_sec / bin_sec)))
    if win % 2 == 0:
        win += 1
    a0 = _detrend(a, win)
    b0 = _detrend(b, win)
    na = float(np.sqrt(np.dot(a0, a0)))
    nb = float(np.sqrt(np.dot(b0, b0)))
    if na == 0 or nb == 0 or n < 10:
        return 0.0, 0.0, 1.0
    a0 /= na
    b0 /= nb
    max_lag = int(round(max_lag_sec / bin_sec))
    # R[L] = sum_t a0[t] * b0[t+L]  ->  via FFT cross-correlation
    nf = 1 << int(np.ceil(np.log2(2 * n)))
    fa = np.fft.rfft(a0, nf)
    fb = np.fft.rfft(b0, nf)
    corr_full = np.fft.irfft(np.conj(fa) * fb, nf)  # corr_full[L] = sum a0[t] b0[t+L] (circular, |L|<<n)
    lags = np.arange(-max_lag, max_lag + 1)
    scores = np.array([corr_full[L % nf] for L in lags])
    i = int(np.argmax(scores))
    delta = 0.0
    if 0 < i < len(scores) - 1:
        aa, bb, cc = float(scores[i - 1]), float(scores[i]), float(scores[i + 1])
        denom = aa - 2 * bb + cc
        if denom != 0:
            delta = float(np.clip(0.5 * (aa - cc) / denom, -1.0, 1.0))
    lag_ms = (float(lags[i]) + delta) * bin_sec * 1000.0
    excl = int(round(0.25 / bin_sec))
    second = 0.0
    for j, s in enumerate(scores):
        if abs(int(lags[j]) - int(lags[i])) > excl:
            second = max(second, float(s))
    ratio = (float(scores[i]) / second) if second > 0 else float("inf")
    return lag_ms, float(scores[i]), ratio


def window_lag(flash_grid, flux_slice, bin_sec=0.01, max_lag_sec=1.5):
    """Lag (ms) of flux vs flash. Positive = audio (flux) LATER than video."""
    max_lag = int(round(max_lag_sec / bin_sec))
    lags = np.arange(-max_lag, max_lag + 1)
    scores = cosine_scores(flash_grid, flux_slice, lags)
    lag_bins, sc = best_lag_interp(scores, lags)
    second = 0.0
    excl = int(round(0.25 / bin_sec))
    for lg, s in zip(lags, scores):
        if abs(int(lg) - int(round(lag_bins))) > excl:
            second = max(second, float(s))
    ratio = (sc / second) if second > 0 else float("inf")
    return lag_bins * bin_sec * 1000.0, sc, ratio


def decode_luma_means(film, t0, dur, w=160, h=90):
    """Return (mean luma per frame, motion energy per frame)."""
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{t0:.3f}", "-i", film,
           "-t", f"{dur:.3f}", "-vf", f"scale={w}:{h},format=gray",
           "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, check=True).stdout
    fs = w * h
    n = len(raw) // fs
    if n == 0:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)
    arr = np.frombuffer(raw[: n * fs], dtype=np.uint8).reshape(n, fs)
    luma = arr.mean(axis=1).astype(np.float64)
    motion = np.zeros(n, dtype=np.float64)
    if n > 1:
        motion[1:] = np.abs(np.diff(arr.astype(np.int16), axis=0)).mean(axis=1)
        motion[0] = motion[1]
    return luma, motion


def cmd_avsync(args):
    sr, ch = args.sample_rate, args.channels
    bin_sec = 0.01
    mm = np.memmap(args.raw, dtype="<i2", mode="r")
    n_frames = len(mm) // ch
    duration = n_frames / sr
    # Mono downmix, chunked, decimated to ~8 kHz: the shared STFT helper
    # (256-pt FFT, 25 ms window) is only well-defined at low sample rates
    # (at 48 kHz its 1200-sample window exceeds the FFT size and the hop
    # leaves gaps, corrupting the flux envelope).
    factor = max(1, sr // 8000)
    mono_chunks = []
    step = sr * 30
    for i0 in range(0, n_frames, step):
        i1 = min(i0 + step, n_frames)
        x = mm[i0 * ch:i1 * ch].reshape(-1, ch).astype(np.float32) / 32768.0
        m = x.mean(axis=1)
        if factor > 1:
            usable = (len(m) // factor) * factor
            m = m[:usable].reshape(-1, factor).mean(axis=1)
        mono_chunks.append(m)
    mono = np.concatenate(mono_chunks) if mono_chunks else np.zeros(0, np.float32)
    del mono_chunks
    sr_work = sr // factor if factor > 1 else sr
    energy, flux = stft_envelopes(mono, sr_work, hop_sec=bin_sec)
    # coarse (100 ms) audio envelope for the gross-offset check
    _n100 = (len(energy) // 10) * 10
    rms100 = energy[:_n100].reshape(-1, 10).mean(axis=1).astype(np.float32)
    del mono
    flux = normalize_clip(smooth(flux, 3), 50, 99)
    n_bins = len(flux)
    print(f"flux envelope: {n_bins} bins ({n_bins*bin_sec:.1f}s)", flush=True)

    # candidate action windows: 60s blocks ranked by flux energy
    win = 90.0
    block = 60.0
    energies = []
    nb = int(duration // block)
    for b in range(nb):
        i0 = int(b * block / bin_sec)
        i1 = int((b + 1) * block / bin_sec)
        energies.append(float(np.sum(flux[i0:i1] ** 2)))
    order = np.argsort(energies)[::-1]
    chosen = []
    for b in order:
        t0 = float(b * block)
        if all(abs(t0 - c) >= 600 for c in chosen):
            chosen.append(t0)
        if len(chosen) >= 6:
            break
    chosen.sort()
    print(f"action windows (s): {[f'{c:.0f}' for c in chosen]}", flush=True)

    event_deltas = []  # ms, audio peak minus video flash-event time
    results = []  # (centre, flash_lag, flash_sc, flash_ratio, mot_lag, mot_sc, mot_ratio)
    fps_guess = float(getattr(args, "fps", 60.0) or 60.0)
    for t0 in chosen:
        luma, motion = decode_luma_means(args.film, t0, win)
        if len(luma) < int(win * fps_guess * 0.9):
            print(f"window @{t0:.0f}s: too few frames decoded ({len(luma)})",
                  flush=True)
            continue
        flash = np.diff(luma, prepend=luma[0])
        flash = np.maximum(flash, 0.0)
        flash = smooth(flash.astype(np.float32), 3)
        mot = smooth(motion.astype(np.float32), 3)
        # upsample frame-rate signals onto the 10 ms grid
        t_frames = t0 + np.arange(len(flash)) / fps_guess
        t_grid = t0 + np.arange(int(win / bin_sec)) * bin_sec
        flash_grid = np.interp(t_grid, t_frames, flash).astype(np.float32)
        mot_grid = np.interp(t_grid, t_frames, mot).astype(np.float32)
        i0 = int(t0 / bin_sec)
        flux_slice = flux[i0:i0 + len(flash_grid)]
        m = min(len(flash_grid), len(flux_slice))
        f_lag, f_sc, f_r = pearson_lag(flash_grid[:m], flux_slice[:m], bin_sec)
        m_lag, m_sc, m_r = pearson_lag(mot_grid[:m], flux_slice[:m], bin_sec)
        # coarse gross-offset check: 100 ms motion-energy vs audio envelope,
        # heavily smoothed, +-2 s search
        fpb = max(1, int(round(fps_guess * 0.1)))
        nb100 = len(motion) // fpb
        mot100 = motion[:nb100 * fpb].reshape(nb100, fpb).mean(axis=1).astype(np.float32)
        j0 = int(round(t0 / 0.1))
        rms_slice = rms100[j0:j0 + nb100]
        mm100 = min(len(mot100), len(rms_slice))
        mot_s = normalize_clip(smooth(mot100[:mm100], 5), 10, 90)
        rms_s = normalize_clip(smooth(rms_slice[:mm100], 5), 10, 90)
        c_lag, c_sc, c_r = pearson_lag(mot100[:mm100], rms_slice[:mm100],
                                       bin_sec=0.1, max_lag_sec=2.0)
        results.append((t0 + win / 2, f_lag, f_sc, f_r, m_lag, m_sc, m_r,
                        c_lag, c_sc, c_r))
        print(f"window @{t0:.0f}s: flash lag {f_lag:+.1f} ms (score {f_sc:.4f}, "
              f"ratio {f_r:.2f}); motion lag {m_lag:+.1f} ms (score {m_sc:.4f}, "
              f"ratio {m_r:.2f}); coarse lag {c_lag:+.1f} ms (score {c_sc:.4f}, "
              f"ratio {c_r:.2f})", flush=True)
        # --- sharp-event (clapperboard) check: strongest flash frames vs
        # nearest audio-flux peak within +-1.5 s
        if len(flash) > 10 and m > 300:
            thr = max(float(np.percentile(flash, 99.0)),
                      0.30 * float(np.max(flash)) if len(flash) else 0.0)
            cand = np.where(flash >= thr)[0]
            cand = cand[np.argsort(flash[cand])[::-1]]
            picked = []
            min_sep = int(fps_guess * 0.7)
            for ci in cand:
                if all(abs(int(ci) - p) >= min_sep for p in picked):
                    picked.append(int(ci))
                if len(picked) >= 40:
                    break
            fthr = float(np.percentile(flux_slice[:m], 90.0))
            half = int(1.5 / bin_sec)
            for ci in picked:
                tv = t0 + ci / fps_guess
                centre = int(round((tv - t0) / bin_sec))
                lo = max(0, centre - half)
                hi = min(m, centre + half + 1)
                if hi - lo < 5:
                    continue
                seg = flux_slice[lo:hi]
                pk = int(np.argmax(seg)) + lo
                if float(seg[pk - lo]) < fthr:
                    continue
                # parabolic refinement of the flux peak
                delta = 0.0
                if 0 < pk < m - 1:
                    aa, bb, cc = (float(flux_slice[pk - 1]), float(flux_slice[pk]),
                                  float(flux_slice[pk + 1]))
                    den = aa - 2 * bb + cc
                    if den != 0:
                        delta = float(np.clip(0.5 * (aa - cc) / den, -1.0, 1.0))
                ta = t0 + (pk + delta) * bin_sec
                event_deltas.append((ta - tv) * 1000.0)
            print(f"  events @ {t0:.0f}s: {len(picked)} flash peaks, "
                  f"cumulative deltas {len(event_deltas)}", flush=True)

    def pick(idx_lag, idx_sc, idx_r):
        v = [r for r in results if r[idx_sc] >= 0.15 and r[idx_r] >= 1.10]
        if len(v) < 3:
            v = [r for r in results if r[idx_sc] >= 0.10]
        lags = np.array([r[idx_lag] for r in v]) if v else np.zeros(0)
        med = float(np.median(lags)) if len(lags) else 0.0
        mad = float(np.median(np.abs(lags - med))) if len(lags) else 0.0
        return v, med, mad

    valid_f, med_f, mad_f = pick(1, 2, 3)
    valid_m, med_m, mad_m = pick(4, 5, 6)
    valid_c, med_c, mad_c = pick(7, 8, 9)

    ev = np.array(event_deltas, dtype=np.float64)
    ev_med = float(np.median(ev)) if len(ev) else 0.0
    ev_mad = float(np.median(np.abs(ev - ev_med))) if len(ev) else 0.0
    hist_lines = []
    if len(ev):
        bins = np.arange(-1500, 1600, 100)
        counts, _ = np.histogram(ev, bins=bins)
        hist_lines = [f"- {int(bins[i])}..{int(bins[i + 1])} ms: {'#' * int(c)} ({int(c)})"
                      for i, c in enumerate(counts) if c > 0]

    lines = [
        "## Audio-vs-video sync (flash/motion vs audio-onset correlation)",
        "",
        f"- Windows measured: {len(results)}",
        f"- Motion-energy signal: median lag **{med_m:+.1f} ms** (MAD {mad_m:.1f} ms, "
        f"{len(valid_m)} windows used)",
        f"- Flash signal: median lag **{med_f:+.1f} ms** (MAD {mad_f:.1f} ms, "
        f"{len(valid_f)} windows used)",
        f"- Coarse envelope (100 ms, gross-offset check): median lag "
        f"**{med_c:+.1f} ms** (MAD {mad_c:.1f} ms, {len(valid_c)} windows used)",
        f"- Sharp-event check: {len(ev)} flash events, median audio-minus-video "
        f"delta **{ev_med:+.1f} ms** (MAD {ev_mad:.1f} ms)",
        "- Convention: lag > 0 = audio later than video.",
        "- Note: flux onset detection has a small systematic bias "
        "(≈ +10..30 ms); treat |lag| < ~30 ms as in-sync.",
        "",
    ]
    for r in results:
        c, fl, fs_, fr, ml, ms_, mr, cl, cs_, cr = r
        lines.append(
            f"- centre {c:.0f}s: flash {fl:+.1f} ms (score {fs_:.4f}, ratio {fr:.2f}); "
            f"motion {ml:+.1f} ms (score {ms_:.4f}, ratio {mr:.2f}); "
            f"coarse {cl:+.1f} ms (score {cs_:.4f}, ratio {cr:.2f})")
    if hist_lines:
        lines.append("- Event delta histogram (audio peak - video flash, ms):")
        lines += hist_lines
    lines.append("")
    report = "\n".join(lines)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(report)
    with open(args.env_out, "w") as f:
        f.write(f"AVSYNC_LAG_MS={med_m:.1f}\n")
        f.write(f"AVSYNC_MAD_MS={mad_m:.1f}\n")
        f.write(f"AVSYNC_WINDOWS_USED={len(valid_m)}\n")
        f.write(f"AVSYNC_WINDOWS_TOTAL={len(results)}\n")
        f.write(f"AVSYNC_FLASH_LAG_MS={med_f:.1f}\n")
        f.write(f"AVSYNC_FLASH_MAD_MS={mad_f:.1f}\n")
        f.write(f"AVSYNC_COARSE_LAG_MS={med_c:.1f}\n")
        f.write(f"AVSYNC_COARSE_MAD_MS={mad_c:.1f}\n")
        f.write(f"AVSYNC_EVENT_LAG_MS={ev_med:.1f}\n")
        f.write(f"AVSYNC_EVENT_MAD_MS={ev_mad:.1f}\n")
        f.write(f"AVSYNC_EVENT_COUNT={len(ev)}\n")
    print(report, flush=True)
    return 0


# ----------------------------------------------------------------- audiolag --
def rms_envelope_file(path, sr, ch, bin_sec=0.01):
    mm = np.memmap(path, dtype="<i2", mode="r")
    n_frames = len(mm) // ch
    spb = int(round(sr * bin_sec))
    n_bins = n_frames // spb
    env = np.zeros(n_bins, dtype=np.float64)
    chunk_bins = 1000  # 10 s per chunk
    for b0 in range(0, n_bins, chunk_bins):
        b1 = min(b0 + chunk_bins, n_bins)
        x = mm[b0 * spb * ch:b1 * spb * ch].reshape(-1, ch)
        x = x.astype(np.float32).mean(axis=1) / 32768.0
        x = x.reshape(b1 - b0, spb)
        env[b0:b1] = np.sqrt(np.mean(x.astype(np.float64) ** 2, axis=1))
    return env.astype(np.float32)


def cmd_audiolag(args):
    sr, ch = args.sample_rate, args.channels
    bin_sec = 0.01
    e_old = rms_envelope_file(args.old, sr, ch, bin_sec)
    e_new = rms_envelope_file(args.new, sr, ch, bin_sec)
    e_old = normalize_clip(smooth(e_old, 5).astype(np.float32), 10, 90)
    e_new = normalize_clip(smooth(e_new, 5).astype(np.float32), 10, 90)
    m = min(len(e_old), len(e_new))
    e_old, e_new = e_old[:m], e_new[:m]
    # coarse +-3 s at 100 ms, then fine +-0.3 s at 10 ms
    step = int(round(0.1 / bin_sec))
    o_c = block_reduce(e_old, step, "max")
    n_c = block_reduce(e_new, step, "max")
    max_lag = int(round(3.0 / 0.1))
    lags = np.arange(-max_lag, max_lag + 1)
    scores = cosine_scores(o_c, n_c, lags)
    i = int(np.argmax(scores))
    lag_c = int(lags[i])
    second = 0.0
    for j, s in enumerate(scores):
        if abs(int(lags[j]) - lag_c) > 10:
            second = max(second, float(s))
    off_ms, sc = refine(e_old, e_new, bin_sec, lag_c * step, half_sec=0.3)
    ratio = (sc / second) if second > 0 else float("inf")
    print(f"audiolag: new audio lag vs old = {off_ms:+.1f} ms "
          f"(score {sc:.4f}, second {second:.4f}, ratio {ratio:.2f})", flush=True)
    lines = [
        "## Old-vs-new audio lag (re-encode delay check)",
        "",
        f"- Lag of new audio vs old (positive = new is later): "
        f"**{off_ms:+.1f} ms** (score {sc:.4f}, competing {second:.4f}, "
        f"ratio {ratio:.2f})",
        "",
    ]
    report = "\n".join(lines)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(report)
    with open(args.env_out, "w") as f:
        f.write(f"AUDIOLAG_MS={off_ms:.1f}\n")
        f.write(f"AUDIOLAG_SCORE={sc:.4f}\n")
        f.write(f"AUDIOLAG_RATIO={ratio:.2f}\n")
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("packets")
    p.add_argument("tsv")
    p.add_argument("--report", default="PACKETS-REPORT.md")
    p.add_argument("--env-out", default="packets.env")
    p.set_defaults(fn=cmd_packets)

    p = sub.add_parser("avsync")
    p.add_argument("raw")
    p.add_argument("film")
    p.add_argument("--sample-rate", type=int, required=True)
    p.add_argument("--channels", type=int, required=True)
    p.add_argument("--fps", type=float, default=60.0)
    p.add_argument("--report", default="AVSYNC-REPORT.md")
    p.add_argument("--env-out", default="avsync.env")
    p.set_defaults(fn=cmd_avsync)

    p = sub.add_parser("audiolag")
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--sample-rate", type=int, required=True)
    p.add_argument("--channels", type=int, required=True)
    p.add_argument("--report", default="AUDIOLAG-REPORT.md")
    p.add_argument("--env-out", default="audiolag.env")
    p.set_defaults(fn=cmd_audiolag)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
