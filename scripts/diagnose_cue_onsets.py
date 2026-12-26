#!/usr/bin/env python3
"""Per-cue speech-onset diagnosis with Silero VAD.

Usage: diagnose_cue_onsets.py AUDIO.wav LABEL:SRT [LABEL2:SRT2 ...]
(AUDIO.wav must be 16 kHz mono.)

For every subtitle cue, finds the Silero speech segment whose start is
nearest to the cue start (within +/-5 s) and reports
delta = speech_start - cue_start (positive: speech later, cue early).
Prints: first speech segments, first 15 cues per file, 60 s bucket
medians of delta, and an overall summary. Emits ::notice lines.
Requires torch/torchaudio/numpy/packaging and /tmp/silero-vad clone.
"""
import os
import sys

import numpy as np
import torch

sys.path.insert(0, "/tmp/silero-vad/src")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from correct_subtitle import parse_srt  # noqa: E402
from measure_silero_sync import read_wav16  # noqa: E402
from silero_vad.utils_vad import get_speech_timestamps  # noqa: E402


def speech_segments(x, sr=16000):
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
    return [(float(s["start"]), float(s["end"])) for s in segs]


def fmt_t(sec):
    return f"{int(sec // 60)}:{sec % 60:05.2f}"


def main():
    wav_path = sys.argv[1]
    pairs = []
    for arg in sys.argv[2:]:
        label, srt = arg.split(":", 1)
        pairs.append((label, srt))
    x = read_wav16(wav_path)
    segs = speech_segments(x)
    starts = np.array([s for s, _e in segs])
    intro = ";".join(f"{fmt_t(s)}-{fmt_t(e)}" for s, e in segs[:14])
    print(f"::notice title=onset-segments::total={len(segs)} first14={intro}")
    early = ";".join(f"{fmt_t(s)}" for s, _e in segs if s < 40.0)
    print(f"::notice title=onset-segstarts-40s::{early}")

    for label, srt in pairs:
        cues = parse_srt(srt)
        deltas = []
        rows = []
        for i, (s, e, body) in enumerate(cues):
            j = int(np.searchsorted(starts, s))
            best = None
            for k in (j - 1, j):
                if 0 <= k < len(starts):
                    d = float(starts[k] - s)
                    if best is None or abs(d) < abs(best):
                        best = d
            if best is not None and abs(best) <= 5.0:
                deltas.append((s, best))
                rows.append((i + 1, s, best, body))
            else:
                rows.append((i + 1, s, None, body))
        first15 = []
        for idx, s, d, body in rows[:15]:
            txt = body.replace("\n", " ")[:36]
            first15.append(f"#{idx} cue@{fmt_t(s)} delta={('%.2f' % d) if d is not None else 'none'} {txt}")
        print(f"::notice title=onset-first15-{label}::" + " | ".join(first15)[:1700])
        buckets = []
        for b in range(0, 8500, 60):
            vals = [d for s, d in deltas if b <= s < b + 60 and abs(d) <= 4.0]
            if len(vals) >= 3:
                buckets.append(f"b{b}s={float(np.median(vals)):.2f}(n={len(vals)})")
        step = max(1, len(buckets) // 16)
        print(f"::notice title=onset-buckets-{label}::" + ";".join(buckets[::step])[:1700])
        if deltas:
            arr = np.array([d for _s, d in deltas if abs(d) <= 4.0])
            print(f"::notice title=onset-summary-{label}::cues_with_seg={len(deltas)}/{len(cues)} "
                  f"median_delta={float(np.median(arr)):.2f} "
                  f"frac_abs_gt_0.5={float((np.abs(arr) > 0.5).mean()):.2f} "
                  f"frac_abs_gt_1={float((np.abs(arr) > 1.0).mean()):.2f} "
                  f"first60s_median="
                  f"{float(np.median([d for s, d in deltas if s < 60 and abs(d) <= 4.0])) if any(s < 60 and abs(d) <= 4.0 for s, d in deltas) else 'none'}")
        print(f"{label} first_cue_delta={(rows[0][2] if rows and rows[0][2] is not None else 'none')}")


if __name__ == "__main__":
    main()
