#!/usr/bin/env python3
"""Score how well subtitle timings align with speech onsets in a WAV.

Usage: score_sync.py AUDIO.wav SUBS.srt LABEL

Method (per 60s bucket, lag search +/-10s):
- Audio onset flux from the log-energy envelope of 10ms frames.
- Binary subtitle-activity envelope from cue timings.
- For each bucket find the lag maximising correlation between the
  subtitle activity and the (shifted) onset flux. Positive lag means
  speech happens LATER than the subtitles at that point (subs early).

Reports mean best-correlation, median best lag and a combined score
(mean_corr - 0.05 * median_abs_lag_sec; higher is better). Emits
::notice lines and a final KEY=VALUE line on stdout for shell parsing.
"""
import os
import sys
import wave

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from correct_subtitle import parse_srt  # noqa: E402

FRAME_MS = 10
BUCKET_FRAMES = 60 * 100  # 60 s at 10 ms frames
MAX_LAG_FRAMES = 1000     # +/-10 s
LAG_STEP = 2              # 20 ms resolution


def read_wav(path):
    with wave.open(path, "rb") as w:
        n, ch, sw, sr = w.getnframes(), w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(n)
    if sw == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    elif sw == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2147483648.0
    elif sw == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
    else:
        raise ValueError(f"unsupported sample width {sw}")
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def onset_flux(x, sr):
    fl = max(1, int(sr * FRAME_MS / 1000))
    n = len(x) // fl
    frames = x[: n * fl].reshape(n, fl)
    rms = np.sqrt((frames ** 2).mean(axis=1) + 1e-12)
    env = np.log10(rms + 1e-6)
    env = np.convolve(env, np.ones(3) / 3.0, mode="same")
    flux = np.clip(np.diff(env, prepend=env[0]), 0, None)
    flux = np.convolve(flux, np.ones(3) / 3.0, mode="same")
    return flux


def main():
    wav_path, srt_path, label = sys.argv[1:4]
    x, sr = read_wav(wav_path)
    flux = onset_flux(x, sr)
    cues = parse_srt(srt_path)
    nf = len(flux)
    act = np.zeros(nf, dtype=np.float64)
    for s, e, _t in cues:
        a = max(0, int(s * 100))
        b = min(nf, int(e * 100))
        if b > a:
            act[a:b] = 1.0

    lags, corrs, bucket_notes = [], [], []
    for start in range(0, nf, BUCKET_FRAMES):
        end = min(nf, start + BUCKET_FRAMES)
        seg_act = act[start:end]
        if seg_act.sum() < 50:  # <0.5s of subtitles in this minute
            continue
        pad_l = max(0, start - MAX_LAG_FRAMES)
        pad_r = min(nf, end + MAX_LAG_FRAMES)
        seg_flux_pad = flux[pad_l:pad_r]
        off = start - pad_l  # index of bucket start inside padded flux
        seg_flux = seg_flux_pad[off:off + (end - start)]
        if seg_flux.std() < 1e-9 or seg_act.std() < 1e-9:
            continue
        a_z = (seg_act - seg_act.mean()) / (seg_act.std() + 1e-12)
        best_lag, best_corr = 0, -2.0
        L = end - start
        for lag in range(-MAX_LAG_FRAMES, MAX_LAG_FRAMES + 1, LAG_STEP):
            fseg = seg_flux_pad[off + lag:off + lag + L]
            if len(fseg) < L:
                continue
            f_z = (fseg - fseg.mean()) / (fseg.std() + 1e-12)
            c = float(np.dot(a_z, f_z) / L)
            if c > best_corr:
                best_corr, best_lag = c, lag
        lags.append(best_lag * FRAME_MS / 1000.0)
        corrs.append(best_corr)
        bucket_notes.append(f"b{start//100}s={best_corr:.2f}@{best_lag * FRAME_MS / 1000.0:.2f}")

    print(f"::notice title=score-data-{label}::frames={nf} cues={len(cues)} buckets={len(lags)}")
    if not lags:
        print(f"::notice title=score-fit-{label}::no buckets")
        print(f"total={len(cues)} mean_corr=0.000 median_lag=0.000 median_abs_lag=99.000 combined=-9.000")
        return
    lags_arr = np.array(lags)
    mean_corr = float(np.mean(corrs))
    med_lag = float(np.median(lags_arr))
    med_abs = float(np.median(np.abs(lags_arr)))
    combined = mean_corr - 0.05 * med_abs
    step = max(1, len(bucket_notes) // 14)
    print(f"::notice title=score-fit-{label}::mean_corr={mean_corr:.3f} "
          f"median_lag={med_lag:.3f} median_abs_lag={med_abs:.3f} combined={combined:.3f}")
    print(f"::notice title=score-buckets-{label}::" + ";".join(bucket_notes[::step])[:1400])
    print(f"total={len(cues)} mean_corr={mean_corr:.3f} median_lag={med_lag:.3f} "
          f"median_abs_lag={med_abs:.3f} combined={combined:.3f}")


if __name__ == "__main__":
    main()
