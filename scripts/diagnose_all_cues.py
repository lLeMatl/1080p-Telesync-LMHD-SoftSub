#!/usr/bin/env python3
"""Exhaustive per-cue sync diagnosis against Silero speech segments.

Usage: diagnose_all_cues.py AUDIO.wav LABEL:SRT [LABEL2:SRT2 ...]
(AUDIO.wav must be 16 kHz mono.)

Classification per cue (start s):
- EARLY: cue starts in silence and the next speech segment starts
  more than 0.75 s after the cue (subtitle appears before speech).
- LATE: cue starts inside a speech segment that began more than
  1.5 s earlier, after a >0.8 s gap since the previous cue
  (speech started noticeably before the subtitle appeared).
- OK: everything else (including continuation cues inside speech).
Also counts EARLY50 with a 0.5 s threshold.

Prints notices: summary counts, per-10-minute block counts, worst
early/late cues, first 20 cues, and the cue containing the searched
phrase (default: the New Orleans line). Report only; writes nothing.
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

SEARCH_PHRASE = "بچه بودم"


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


def classify(cues, segs):
    starts = np.array([s for s, _e in segs])
    ends = np.array([e for _s, e in segs])
    rows = []
    for i, (s, e, body) in enumerate(cues):
        ins = int(np.searchsorted(starts, s))
        containing = None
        if ins > 0 and starts[ins - 1] <= s <= ends[ins - 1]:
            containing = ins - 1
        next_start = float(starts[ins]) if ins < len(starts) else None
        prev_end = cues[i - 1][1] if i > 0 else 0.0
        gap = s - prev_end
        delta_next = None
        since_start = None
        cat = "OK"
        if containing is not None:
            since_start = float(s - starts[containing])
            if since_start > 1.5 and gap > 0.8:
                cat = "LATE"
        elif next_start is not None:
            delta_next = float(next_start - s)
            if delta_next > 5.0:
                cat = "BLIND"
            elif delta_next > 0.75:
                cat = "EARLY"
        rows.append({
            "idx": i + 1, "start": s, "end": e, "cat": cat,
            "delta_next": delta_next, "since_start": since_start,
            "text": body.replace("\n", " ")[:40],
        })
    return rows


def report(label, rows):
    total = len(rows)
    early = [r for r in rows if r["cat"] == "EARLY"]
    late = [r for r in rows if r["cat"] == "LATE"]
    early50 = [r for r in rows if r["delta_next"] is not None and 0.5 < r["delta_next"] <= 5.0]
    blind = [r for r in rows if r["cat"] == "BLIND"]
    ok = total - len(early) - len(late) - len(blind)
    print(f"::notice title=all-summary-{label}::total={total} early={len(early)} "
          f"early50={len(early50)} late={len(late)} blind={len(blind)} ok={ok}")
    blocks = []
    for b in range(0, 8500, 600):
        inb = [r for r in rows if b <= r["start"] < b + 600]
        ne = sum(1 for r in inb if r["cat"] == "EARLY")
        nl = sum(1 for r in inb if r["cat"] == "LATE")
        if inb:
            blocks.append(f"m{b//60}:E{ne}/L{nl}/{len(inb)}")
    print(f"::notice title=all-blocks-{label}::" + " ".join(blocks)[:1700])
    worst_e = sorted(early, key=lambda r: -r["delta_next"])[:18]
    print(f"::notice title=all-worst-early-{label}::" + " | ".join(
        f"#{r['idx']}@{fmt_t(r['start'])} +{r['delta_next']:.2f}s {r['text']}" for r in worst_e)[:1750])
    worst_l = sorted(late, key=lambda r: -r["since_start"])[:12]
    print(f"::notice title=all-worst-late-{label}::" + " | ".join(
        f"#{r['idx']}@{fmt_t(r['start'])} -{r['since_start']:.2f}s {r['text']}" for r in worst_l)[:1500])
    first20 = []
    for r in rows[:20]:
        d = r["delta_next"] if r["delta_next"] is not None else r["since_start"]
        first20.append(f"#{r['idx']}@{fmt_t(r['start'])}[{r['cat']}]"
                       f"{('%.2f' % d) if d is not None else '--'} {r['text'][:30]}")
    print(f"::notice title=all-first20-{label}::" + " | ".join(first20)[:1750])
    for r in rows:
        if SEARCH_PHRASE in r["text"]:
            print(f"::notice title=all-phrase-{label}::#{r['idx']}@{fmt_t(r['start'])} "
                  f"cat={r['cat']} delta_next={r['delta_next']} since_start={r['since_start']} {r['text']}")
            break


def main():
    wav_path = sys.argv[1]
    pairs = []
    for arg in sys.argv[2:]:
        label, srt = arg.split(":", 1)
        pairs.append((label, srt))
    x = read_wav16(wav_path)
    segs = speech_segments(x)
    print(f"::notice title=all-data::segments={len(segs)}")
    for label, srt in pairs:
        cues = parse_srt(srt)
        rows = classify(cues, segs)
        report(label, rows)
        print(f"{label} early={sum(1 for r in rows if r['cat']=='EARLY')} "
              f"late={sum(1 for r in rows if r['cat']=='LATE')} total={len(rows)}")


if __name__ == "__main__":
    main()
