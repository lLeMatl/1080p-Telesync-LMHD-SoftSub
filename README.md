# 1080p-Telesync-LMHD-SoftSub

## V7 — consolidated final release (Latest)

Everything merged into one definitive version — the file to download:

- **Size reduced:** 7.70 GB HEVC → **4.02 GB** SVT-AV1 (preset 4, CRF 15, VMAF 97.01)
- **Subtitle synced + cleaned:** drift correction `×1.001067 − 1192 ms`
  (residual ≈ 0), 12 credit/ad cues removed
- **Audio improved:** loudness −44.07 → **−14.02 LUFS**, true peak −1.32 dBTP
- **A/V sync verified:** flawless frame timing (0 gaps in 508,983 frames),
  sync preserved within ~1 ms — no shift needed

The film parts are bit-identical to `av1-audiofix-51760797436` (hash-verified),
republished as V7 with [`V7-REPORT.md`](https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/releases/tag/v7)
documenting the full chain. (A further size-reduction test was abandoned at
the user's request and is not included.)

- Release: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/releases/tag/v7
- Assets: film in 3 parts + `V7-REPORT.md` + `sha256.txt` / `sha256-parts.txt`

## Picture timing & A/V sync QC — verified, no correction needed

The current film (below) was measured for frame lag/judder/dropped or
duplicated frames and for audio-vs-picture synchronization, using packet-level
timing analysis, sampled cadence detection, and four independent content
sync methods (luma-flash, motion-energy, coarse envelope and sharp-event
correlation in the six loudest 90 s windows; all validated on synthetic
known-offset tests). Findings:

- **Frame timing flawless:** 508,983 video packets over 8483.0 s; mean frame
  duration 16.667 ms (60.000 fps); **0 gaps, 0 short intervals, 0 zero
  deltas** — no dropped/duplicated frames anywhere. The 16/17 ms alternation
  is Matroska's 1 ms timestamp quantization, not jitter.
- **Cadence:** every sampled clip shows the identical pattern — clean 24 fps
  frames duplicated frame-for-frame into the 60 fps container (no blended
  frames). That is the source master's presentation rate (mild pulldown
  judder on slow pans is inherent to it, and identical in the original
  release); nothing was dropped or repeated by the encodes.
- **A/V sync preserved within ~1 ms:** the loudness re-encode delayed the
  audio *content* by +20.0 ms (measured, correlation 0.998), but the muxer
  compensates with −21 ms of container start offset
  (audio_start − video_start: −21.0 ms before → −42.0 ms after), so net
  presentation timing vs picture changed by ≈ −1 ms. All earlier releases
  stream-copied the master audio untouched, and the corrected subtitles
  verify against the speech at ≈ −20 ms median residual.
- **No constant A/V offset:** the flash/motion/coarse/event correlations show
  no consistent lag (near-chance scores, flat event histogram) — a fixed
  offset ≥ 200 ms would have produced a clear cluster. No timestamp shift
  was applied; the release below remains the current, verified version.

Pipeline: `.github/workflows/avq-fix.yml` + `scripts/avq-fix.sh`,
`scripts/avq_analyze.py` (measurement runs linked from issues #13–#17).

## AV1 version with synced subtitle + enhanced audio

Same film as below with the subtitle additionally **loudness-normalized and
re-encoded** (video and subtitle streams copied untouched — subtitle stream
hash verified identical). The source track is a clean studio AAC stereo mix
(no hiss, rumble, clipping or DC measured), but it was mastered ~30 dB below
standard loudness. Measured before → after:

| | Before | After |
|---|---|---|
| Integrated loudness | −44.07 LUFS | **−14.02 LUFS** (streaming standard) |
| True peak | −28.66 dBTP | −1.32 dBTP (ceiling −1.5 applied) |
| Loudness range (dynamics) | 4.40 LU | 4.40 LU (preserved) |
| Codec | AAC LC stereo 48 kHz | AAC LC stereo 48 kHz @ 320 kbit/s |

Processing: two-pass `loudnorm` to −14 LUFS / TP −1.5 dBTP (dynamic mode —
linear headroom was ~2.9 dB short), sample rate and channel layout preserved.
No denoising/high-pass was applied because the measurements showed none was
needed (quiet-passage HF −96 dBFS, sub-bass −77 dBFS, 0 clipped samples) —
removing "noise" that isn't there would only dull music and SFX. Full
measurements in the release's `AUDIO-FIX-REPORT.md`.

Pipeline: `.github/workflows/audio-fix.yml` + `scripts/audio-fix.sh`,
`scripts/audio_analyze.py`.

- Release: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/releases/tag/av1-audiofix-51760797436
- Run: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/actions/runs/51760797436
- Assets: film in 3 parts + `sha256.txt` / `sha256-parts.txt` +
  `AUDIO-FIX-REPORT.md` (the cleaned .srt is in the subtitle-fix release below).

## AV1 version with precisely re-synced + cleaned subtitle

Same AV1 film as below, but the Persian subtitle was **measured against the
actual audio (Whisper ASR speech timing + speech-band envelope correlation)**
and corrected, and every channel/author credit was removed. Video and audio
are stream-copied bit-for-bit; only the subtitle track changed.

Diagnosis (offset(t) = subtitle_time − speech_time):

- The embedded subtitle had a **linear drift**: `offset(t) ≈ −0.001067·t + 1.192 s`
  — about **1.2 s late** at the start, drifting to about **7.9 s early** at the
  end (total drift ≈ −9.1 s over the film).
- Correction applied: `new_time = old_time × 1.001067 − 1192 ms`
  (scale + shift), plus removal of the credit cues below.
- **Verification** (re-measured on the corrected subtitle): residual drift
  **0 ms**, residual intercept **−4 ms**, median window offset **−20 ms** —
  i.e. in sync everywhere within measurement noise.
- Cleaning: **12 credit/ad cues removed whole** (1546 → 1534 cues): the
  EmpireBestTV intro/outro cards, the `NESTED` intro, the
  «برگردان به پارسی: مرتضی راکی / @NestedSubtitle» translator cards (×5) and the
  mid-film «مارول‌ورس … t.me/MarvelVerse» ads (×2). No dialogue line was touched;
  surviving cues keep their (retimed) timestamps. Full log in the release's
  `REPORT.md`.

Pipeline: `.github/workflows/subtitle-sync.yml` + `scripts/subtitle-sync.sh`,
`scripts/subtitle_analyze.py`, `scripts/subtitle_asr.py`, `scripts/subtitle_apply.py`.

- Release: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/releases/tag/av1-subsfix-51757466053
- Run: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/actions/runs/51757466053
- Assets: film in 3 parts + standalone cleaned subtitle
  `Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.AV1.fa.srt` + `sha256.txt`
  / `sha256-parts.txt` + `REPORT.md`. Reassemble the parts with `cat` in order
  (same commands as for the AV1 release below), then verify with `sha256sum`
  against the release's `sha256.txt`.

## AV1 compressed version

`Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv`

Re-encoded with **ab-av1** (CRF search with VMAF scoring) driving **SVT-AV1**,
using the **FFmpeg Video Editor Skill** (`bryanwhl/ffmpeg-video-editor`) for
probing (`scripts/probe.sh`) and concatenation (`scripts/concat.sh`).
Pipeline: `.github/workflows/compress-av1.yml` + `scripts/av1-pipeline.sh`.

| | Source (HEVC) | Final (AV1) |
|---|---|---|
| Size | 7,704,463,283 bytes (7,347.55 MiB) | **4,019,535,922 bytes (3,833.33 MiB)** |
| Saving | — | **3,684,927,361 bytes (−47.83 %)** |
| Video | HEVC Main10, 1920×1080@60, yuv420p10le, bt709 | AV1 (SVT-AV1 preset 4, **CRF 15**), same res/fps/bit-depth/colour |
| Audio | AAC ×1 | stream-copied bit-for-bit |
| Subtitles | SRT ×1 (soft) | stream-copied bit-for-bit |
| Duration | 8483.071 s | 8483.071 s (diff 0.000 s) |

Quality settings were found by `ab-av1 crf-search --thorough` targeting
**VMAF 97** (achieved sample mean **97.01** across 9 samples spread over the
whole film). No scaling, cropping, denoising or frame-rate change was applied,
so the reduction comes only from AV1's compression efficiency. Encoded as
7 parallel segments on GitHub Actions runners (one run), concatenated
losslessly (stream copy), then verified (probe + decode spot-checks at
start/middle/end, duration match).

- Release: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/releases/tag/av1-51690167692-r1
- Encode run: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/actions/runs/51690167692
- SHA256 (reassembled file): `b6a508f67f0a4c9abf1dccf5c0443183df2a3d98f6d8294ab6e8fc50c6606477`

The file is split into 3 parts for GitHub's 2 GiB per-asset limit.
Reassemble in order:

```bash
cat Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv.part000 \
    Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv.part001 \
    Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv.part002 \
  > Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv
sha256sum Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv
# expect: b6a508f67f0a4c9abf1dccf5c0443183df2a3d98f6d8294ab6e8fc50c6606477
```

Windows (cmd):

```bat
copy /b Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv.part000+Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv.part001+Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv.part002 Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv
```

A backup copy is also the workflow artifact
`Avengers-Doomsday-2026-AV1-recovered` on run 51707531394 (7-day retention).

## Original version (HEVC, 7.7 GB)

`Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv`
(HEVC Main10, 1920×1080@60, 8483 s, AAC + SRT soft subtitles)

- Release: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/releases/tag/dl-20261224231058-51682978778
- Run: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/actions/runs/51682978778
- Size: 7,704,463,283 bytes
- SHA256: `94e17e30159aedcb81e25367ed7c815e9ea4e2ff54274846be47e7cd940de8e2`

Split into 5 parts (`...mkv.part000` … `...mkv.part004`) for the same
2 GiB limit; reassemble with `cat` (Linux) / `copy /b` (Windows) in order.
