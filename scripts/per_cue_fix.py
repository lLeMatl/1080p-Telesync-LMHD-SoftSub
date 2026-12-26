#!/usr/bin/env python3
"""Per-cue onset alignment of a subtitle against Silero speech segments.

Usage: per_cue_fix.py AUDIO.wav IN.srt OUT.srt
(AUDIO.wav must be 16 kHz mono.)

Rules (conservative, evidence-based):
- EARLY cue (starts in silence, next speech segment starts 0.40-5.0 s
  later): move the whole cue so it starts 0.08 s before that segment.
- LATE cue (starts >1.5 s into a speech segment that began after the
  previous cue ended, with a >0.8 s gap): move the whole cue back to
  the segment start (+0.02 s).
- Blind cues (next segment >5 s away: VAD found no speech near the
  cue): left unchanged, counted. EXCEPT cues before the first detected
  segment (intro): they receive one regional shift equal to the median
  early-cue delay measured in the first 180 s (clamped to [0.5, 2.0] s).
- All other cues unchanged.
Post-pass: minimum duration 0.4 s; an end that would overlap the next
cue is clamped to next_start-0.04 when that keeps >=0.6 s duration.

Prints ::notice lines with counts, the intro shift, the first 20 cues
(old -> new) and the New Orleans phrase cue. Writes OUT.srt.
Requires torch/torchaudio/numpy/packaging and /tmp/silero-vad clone.
"""
import os
import sys

import numpy as np
import torch

sys.path.insert(0, "/tmp/silero-vad/src")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from correct_subtitle import fmt, parse_srt  # noqa: E402
from measure_silero_sync import read_wav16  # noqa: E402
from silero_vad.utils_vad import get_speech_timestamps  # noqa: E402

SEARCH_PHRASE = "بچه بودم"
EARLY_MIN = 0.40
EARLY_MAX = 5.0
LEAD = 0.08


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
    wav_path, in_path, out_path = sys.argv[1:4]
    x = read_wav16(wav_path)
    segs = speech_segments(x)
    starts = np.array([s for s, _e in segs])
    ends = np.array([e for _s, e in segs])
    cues = parse_srt(in_path)
    n = len(cues)
    new_s = [s for s, _e, _b in cues]
    new_e = [e for _s, e, _b in cues]
    cats = ["OK"] * n
    deltas = [0.0] * n
    early_deltas_180 = []

    for i, (s, e, _body) in enumerate(cues):
        ins = int(np.searchsorted(starts, s))
        containing = None
        if ins > 0 and starts[ins - 1] <= s <= ends[ins - 1]:
            containing = ins - 1
        prev_end = cues[i - 1][1] if i > 0 else 0.0
        if containing is not None:
            since = float(s - starts[containing])
            seg_start = float(starts[containing])
            if since > 1.5 and (s - prev_end) > 0.8 and seg_start >= prev_end - 0.3:
                d = (seg_start + 0.02) - s
                deltas[i] = d
                new_s[i] = s + d
                new_e[i] = e + d
                cats[i] = "LATEFIX"
        elif ins < len(starts):
            dn = float(starts[ins] - s)
            if EARLY_MIN <= dn <= EARLY_MAX:
                d = dn - LEAD
                deltas[i] = d
                new_s[i] = s + d
                new_e[i] = e + d
                cats[i] = "EARLYFIX"
                if s < 180:
                    early_deltas_180.append(dn)
            elif dn > EARLY_MAX:
                cats[i] = "BLIND"
        else:
            cats[i] = "BLIND"

    # Intro regional shift for cues before the first detected segment.
    intro_shift = 0.0
    intro_idx = []
    if len(starts) and early_deltas_180:
        intro_shift = float(np.clip(np.median(early_deltas_180), 0.5, 2.0))
        first_seg = float(starts[0])
        for i, (s, _e, _b) in enumerate(cues):
            if s < first_seg and cats[i] == "BLIND":
                new_s[i] = s + intro_shift
                new_e[i] = _e + intro_shift
                deltas[i] = intro_shift
                cats[i] = "INTROFIX"
                intro_idx.append(i + 1)

    # Blind-regional pass: VAD-blind cues inherit the median applied
    # shift of nearby (+/-180 s) fixed cues when those shifts agree
    # tightly (IQR <= 0.5 s, at least 5 neighbours, shift >= 0.15 s).
    fixed_cats = ("EARLYFIX", "LATEFIX", "INTROFIX")
    starts_arr = [c[0] for c in cues]
    for i, (s, e, _b) in enumerate(cues):
        if cats[i] != "BLIND":
            continue
        neigh = [deltas[j] for j in range(n)
                 if cats[j] in fixed_cats and abs(starts_arr[j] - s) <= 180.0]
        if len(neigh) < 5:
            continue
        arr = np.array(neigh)
        med = float(np.median(arr))
        iqr = float(np.percentile(arr, 75) - np.percentile(arr, 25))
        if iqr <= 0.5:
            shift = float(np.clip(med, -2.0, 2.0))
            if abs(shift) >= 0.15:
                new_s[i] = s + shift
                new_e[i] = e + shift
                deltas[i] = shift
                cats[i] = "BLINDREG"

    # Post-pass: duration floor and next-cue overlap clamp.
    for i in range(n):
        if new_e[i] < new_s[i] + 0.4:
            new_e[i] = new_s[i] + 0.4
    for i in range(n - 1):
        if new_e[i] > new_s[i + 1]:
            clamped = new_s[i + 1] - 0.04
            if clamped >= new_s[i] + 0.6:
                new_e[i] = clamped

    with open(out_path, "w", encoding="utf-8") as f:
        for i, (_s, _e, body) in enumerate(cues):
            f.write(f"{i+1}\n{fmt(new_s[i])} --> {fmt(new_e[i])}\n{body}\n\n")

    counts = {c: cats.count(c) for c in set(cats)}
    print(f"::notice title=percue-summary::total={n} counts={counts} "
          f"segments={len(segs)} first_segment={fmt_t(float(starts[0])) if len(starts) else 'none'}")
    print(f"::notice title=percue-intro::intro_shift={intro_shift:.2f} cues={intro_idx}")
    first = []
    for i in range(min(20, n)):
        first.append(f"#{i+1}[{cats[i]}] {fmt_t(cues[i][0])}->{fmt_t(new_s[i])} ({deltas[i]:+.2f})")
    print(f"::notice title=percue-first20::" + " | ".join(first)[:1750])
    for i, (_s, _e, body) in enumerate(cues):
        if SEARCH_PHRASE in body:
            print(f"::notice title=percue-phrase::#{i+1} {fmt_t(cues[i][0])} -> {fmt_t(new_s[i])} "
                  f"cat={cats[i]} delta={deltas[i]:+.2f}")
            break
    fixed = sum(1 for c in cats if c.endswith("FIX") or c == "BLINDREG")
    print(f"PERCUE total={n} fixed={fixed} cats={counts} intro_shift={intro_shift:.2f}")


if __name__ == "__main__":
    main()
