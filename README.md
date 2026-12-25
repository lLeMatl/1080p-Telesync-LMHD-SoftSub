# 1080p-Telesync-LMHD-SoftSub

## AV1 compressed version (recommended)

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
