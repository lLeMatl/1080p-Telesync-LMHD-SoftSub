#!/usr/bin/env python3
"""Measure subtitle-vs-speech offset using Silero neural VAD.

Usage: measure_silero_sync.py AUDIO.wav LABEL:SRT [LABEL2:SRT2 ...]
(AUDIO.wav must be 16 kHz mono; LABEL has no ':' or '/'.)

- Runs Silero VAD once over the WAV (local clone at /tmp/silero-vad)
  and builds a binary speech-activity envelope at 10 ms resolution.
- For each subtitle file, per 60 s bucket finds the lag (+/-10 s)
  maximising correlation between speech activity and subtitle
  activity. Positive lag = speech later than subtitles (subs early).
- Emits ::notice lines per label and KEY=VALUE stdout lines.

Requires: torch (CPU), torchaudio, numpy, packaging, and a local
snakers4/silero-vad clone at /tmp/silero-vad.
"""
import os
import sys
import wave

import numpy as np
import torch

sys.path.insert(0, "/tmp/silero-vad/src")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from correct_subtitle import parse_srt  # noqa: E402
from silero_vad.utils_vad import get_speech_timestamps  # noqa: E402

FRAME_MS = 10
BUCKET_FRAMES = 60 * 100
MAX_LAG_FRAMES = 1000
LAG_STEP = 2


def read_wav16(path):
    with wave.open(path, "rb") as w:
        n, ch, sw, sr = w.getnframes(), w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(n)
    if sr != 16000:
        raise ValueError(f"expected 16000 Hz wav, got {sr}")
    if sw == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sw == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"unsupported sample width {sw}")
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x


def speech_activity(x, sr=16000):
    loaded = torch.hub.load("/tmp/silero-vad", "silero_vad", source="local",
                            force_reload=False, onnx=False)
    model = loaded[0] if isinstance(loaded, tuple) else loaded
    if hasattr(model, "reset_states"):
        model.reset_states()
    wav_t = torch.from_numpy(np.ascontiguousarray(x, dtype=np.float32))
    segs = get_speech_timestamps(
        wav_t, model, sampling_rate=sr, threshold=0.5,
        min_speech_duration_ms=100, min_silence_duration_ms=100,
        speech_pad_ms=30, return_seconds=True,
    )
    nf = int(len(x) / sr * 100)
    act = np.zeros(nf, dtype=np.float64)
    for sg in segs:
        a = max(0, int(sg["start"] * 100))
        b = min(nf, int(sg["end"] * 100))
        if b > a:
            act[a:b] = 1.0
    return act, segs


def subtitle_activity(cues, nf):
    act = np.zeros(nf, dtype=np.float64)
    for s, e, _t in cues:
        a = max(0, int(s * 100))
        b = min(nf, int(e * 100))
        if b > a:
            act[a:b] = 1.0
    return act


def score_pair(speech, cues):
    nf = len(speech)
    act = subtitle_activity(cues, nf)
    lags, corrs, notes = [], [], []
    for start in range(0, nf, BUCKET_FRAMES):
        end = min(nf, start + BUCKET_FRAMES)
        seg_act = act[start:end]
        if seg_act.sum() < 50:
            continue
        pad_l = max(0, start - MAX_LAG_FRAMES)
        pad_r = min(nf, end + MAX_LAG_FRAMES)
        pad = speech[pad_l:pad_r]
        off = start - pad_l
        L = end - start
        if pad[off:off + L].std() < 1e-9 or seg_act.std() < 1e-9:
            continue
        a_z = (seg_act - seg_act.mean()) / (seg_act.std() + 1e-12)
        best_lag, best_corr = 0, -2.0
        for lag in range(-MAX_LAG_FRAMES, MAX_LAG_FRAMES + 1, LAG_STEP):
            sseg = pad[off + lag:off + lag + L]
            if len(sseg) < L:
                continue
            s_z = (sseg - sseg.mean()) / (sseg.std() + 1e-12)
            c = float(np.dot(a_z, s_z) / L)
            if c > best_corr:
                best_corr, best_lag = c, lag
        lags.append(best_lag * FRAME_MS / 1000.0)
        corrs.append(best_corr)
        notes.append(f"b{start//100}s={best_corr:.2f}@{best_lag * FRAME_MS / 1000.0:.2f}")
    return lags, corrs, notes


def main():
    wav_path = sys.argv[1]
    pairs = []
    for arg in sys.argv[2:]:
        label, srt = arg.split(":", 1)
        pairs.append((label, srt))
    x = read_wav16(wav_path)
    speech, segs = speech_activity(x)
    speech_secs = float(speech.sum() / 100.0)
    print(f"::notice title=psync-data::wav={os.path.basename(wav_path)} "
          f"speech_segments={len(segs)} speech_seconds={speech_secs:.1f} frames={len(speech)}")
    for label, srt in pairs:
        cues = parse_srt(srt)
        lags, corrs, notes = score_pair(speech, cues)
        if not lags:
            print(f"::notice title=psync-{label}::no buckets cues={len(cues)}")
            print(f"{label.upper()} cues={len(cues)} mean_corr=0.000 median_lag=0.000 median_abs_lag=99.000")
            continue
        try:
            with open(f"{label}_buckets.csv", "w", encoding="utf-8") as fh:
                fh.write("start,lag,corr\n")
                starts = [int(n.split("=")[0][1:-1]) for n in notes]
                for st, lg, cr in zip(starts, lags, corrs):
                    fh.write(f"{st},{lg:.3f},{cr:.4f}\n")
        except Exception:
            pass
        lags_arr = np.array(lags)
        mean_corr = float(np.mean(corrs))
        med_lag = float(np.median(lags_arr))
        med_abs = float(np.median(np.abs(lags_arr)))
        step = max(1, len(notes) // 14)
        print(f"::notice title=psync-fit-{label}::cues={len(cues)} buckets={len(lags)} "
              f"mean_corr={mean_corr:.3f} median_lag={med_lag:.3f} median_abs_lag={med_abs:.3f}")
        print(f"::notice title=psync-buckets-{label}::" + ";".join(notes[::step])[:1400])
        print(f"{label.upper()} cues={len(cues)} mean_corr={mean_corr:.3f} "
              f"median_lag={med_lag:.3f} median_abs_lag={med_abs:.3f}")


if __name__ == "__main__":
    main()
