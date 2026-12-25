#!/usr/bin/env python3
"""Audio track quality measurement on raw s16le PCM (native rate/channels).

Measures, without modifying anything:
  * per-channel peak / RMS / clipping count / DC offset
  * per-second RMS percentiles (noise floor of the quietest passages)
  * per-band levels (sub-bass, low, speech, presence, HF) per second,
    and the HF ("hiss") / sub ("rumble") levels during the quietest seconds

Usage:
  audio_analyze.py audio.rawdata --sample-rate 48000 --channels 2
                   [--report AUDIO-STATS.md] [--env-out audio-stats.env]
"""
import argparse
import sys

import numpy as np

BANDS = (
    ("sub", 0, 40),
    ("low", 40, 300),
    ("speech", 300, 3400),
    ("presence", 3400, 8000),
    ("hf", 8000, 16000),
)


def band_levels_db(mono_f32, sr, window):
    """RMS level (dBFS) per band for one 1-second mono block."""
    n = len(mono_f32)
    spec = np.fft.rfft(mono_f32 * window)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float64)
    s2 = float(np.sum(window.astype(np.float64) ** 2))
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    out = {}
    for name, lo, hi in BANDS:
        hi_c = min(hi, sr / 2.0)
        if hi_c <= lo:
            out[name] = -120.0
            continue
        m = (freqs >= lo) & (freqs < hi_c)
        if not np.any(m):
            out[name] = -120.0
            continue
        bp = 2.0 * float(power[m].sum()) / (n * s2)
        out[name] = 10.0 * np.log10(bp + 1e-12)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("--sample-rate", type=int, required=True)
    ap.add_argument("--channels", type=int, required=True)
    ap.add_argument("--report", default="AUDIO-STATS.md")
    ap.add_argument("--env-out", default="audio-stats.env")
    args = ap.parse_args()

    sr, ch = args.sample_rate, args.channels
    mm = np.memmap(args.raw, dtype="<i2", mode="r")
    n_frames = len(mm) // ch
    duration = n_frames / sr
    print(f"pcm: {n_frames} frames, {duration:.1f}s @ {sr} Hz x {ch} ch", flush=True)

    clip_counts = np.zeros(ch, dtype=np.int64)
    peak = np.zeros(ch, dtype=np.float64)
    sumsq = np.zeros(ch, dtype=np.float64)
    sum_dc = np.zeros(ch, dtype=np.float64)
    total = 0
    sec_rms_db = []
    sec_bands = {name: [] for name, _, _ in BANDS}
    window_1s = np.hanning(sr).astype(np.float32) if sr <= 1 << 20 else None

    chunk_frames = sr * 30
    pos = 0
    while pos < n_frames:
        end = min(pos + chunk_frames, n_frames)
        x = mm[pos * ch:end * ch].reshape(-1, ch).astype(np.float32) / 32768.0
        clip_counts += np.sum(np.abs(x) >= 32767.0 / 32768.0, axis=0)
        peak = np.maximum(peak, np.max(np.abs(x), axis=0))
        sumsq += np.sum(x.astype(np.float64) ** 2, axis=0)
        sum_dc += np.sum(x.astype(np.float64), axis=0)
        total += len(x)
        mono = x.mean(axis=1)
        # per-second breakdown inside this chunk
        for s0 in range(0, len(mono) - sr + 1, sr):
            blk = mono[s0:s0 + sr]
            rms = float(np.sqrt(np.mean(blk.astype(np.float64) ** 2)))
            sec_rms_db.append(20.0 * np.log10(rms + 1e-12))
            lv = band_levels_db(blk, sr, window_1s)
            for name, _, _ in BANDS:
                sec_bands[name].append(lv[name])
        pos = end

    sec_rms_db = np.array(sec_rms_db, dtype=np.float64)
    rms_db_ch = 10.0 * np.log10(sumsq / max(total, 1) + 1e-20)
    peak_db_ch = 20.0 * np.log10(peak + 1e-12)
    dc_ch = sum_dc / max(total, 1)

    pct = {p: float(np.percentile(sec_rms_db, p)) for p in (5, 10, 25, 50, 75, 90, 99)}
    # quietest 5% of seconds (by broadband RMS)
    thr = pct[5]
    quiet_idx = np.where(sec_rms_db <= thr)[0]
    def quiet_med(band):
        vals = np.array(sec_bands[band], dtype=np.float64)
        v = vals[quiet_idx] if len(quiet_idx) else vals
        v = v[v > -119]
        return float(np.median(v)) if len(v) else -120.0

    hf_quiet = quiet_med("hf")
    sub_quiet = quiet_med("sub")
    speech_quiet = quiet_med("speech")
    bands_all = {name: np.array(v, dtype=np.float64) for name, v in sec_bands.items()}

    lines = [
        "# Audio PCM statistics",
        "",
        f"- Duration: {duration:.1f} s @ {sr} Hz, {ch} channel(s)",
        "",
        "## Per-channel",
        "",
        "| ch | peak dBFS | RMS dBFS | clipped samples | DC offset |",
        "|---|---|---|---|---|",
    ]
    for i in range(ch):
        lines.append(f"| {i+1} | {peak_db_ch[i]:.2f} | {rms_db_ch[i]:.2f} | "
                     f"{int(clip_counts[i])} | {dc_ch[i]:+.6f} |")
    lines += [
        "",
        "## Per-second RMS (mono mixdown, dBFS)",
        "",
        f"- p5 (quietest): {pct[5]:.1f}  p10: {pct[10]:.1f}  p25: {pct[25]:.1f}  "
        f"p50: {pct[50]:.1f}  p90: {pct[90]:.1f}  p99: {pct[99]:.1f}",
        f"- Quietest-5% seconds: {len(quiet_idx)} of {len(sec_rms_db)}",
        "",
        "## Band levels during quietest seconds (median, dBFS)",
        "",
        f"- sub (<40 Hz, rumble): {sub_quiet:.1f}",
        f"- low (40-300 Hz): {quiet_med('low'):.1f}",
        f"- speech (300-3400 Hz): {speech_quiet:.1f}",
        f"- presence (3.4-8 kHz): {quiet_med('presence'):.1f}",
        f"- hf (8-16 kHz, hiss): {hf_quiet:.1f}",
        "",
        "## Band levels overall (median per-second, dBFS)",
        "",
    ]
    for name, _, _ in BANDS:
        v = bands_all[name]
        v = v[v > -119]
        lines.append(f"- {name}: {float(np.median(v)) if len(v) else -120.0:.1f}")
    lines.append("")

    report = "\n".join(lines)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(report)
    with open(args.env_out, "w", encoding="utf-8") as f:
        f.write(f"CHANNELS={ch}\n")
        f.write(f"SAMPLE_RATE={sr}\n")
        f.write(f"DURATION_SEC={duration:.3f}\n")
        f.write(f"CLIP_COUNT_TOTAL={int(clip_counts.sum())}\n")
        f.write(f"PEAK_DBFS_MAX={float(np.max(peak_db_ch)):.2f}\n")
        f.write(f"DC_MAX_ABS={float(np.max(np.abs(dc_ch))):.6f}\n")
        f.write(f"SEC_RMS_P5_DB={pct[5]:.2f}\n")
        f.write(f"SEC_RMS_P10_DB={pct[10]:.2f}\n")
        f.write(f"SEC_RMS_P50_DB={pct[50]:.2f}\n")
        f.write(f"QUIET_HF_DBFS={hf_quiet:.2f}\n")
        f.write(f"QUIET_SUB_DBFS={sub_quiet:.2f}\n")
        f.write(f"QUIET_SPEECH_DBFS={speech_quiet:.2f}\n")
        for i in range(ch):
            f.write(f"CH{i+1}_PEAK_DBFS={peak_db_ch[i]:.2f}\n")
            f.write(f"CH{i+1}_RMS_DBFS={rms_db_ch[i]:.2f}\n")
            f.write(f"CH{i+1}_CLIPS={int(clip_counts[i])}\n")
            f.write(f"CH{i+1}_DC={dc_ch[i]:+.6f}\n")
    print(report, flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
