#!/usr/bin/env bash
# Publish the consolidated final film as release "v7".
#
# V7 = everything merged into one definitive version:
#   * AV1-compressed video (~4 GB, was 7.7 GB HEVC)
#   * Persian subtitle re-synced (drift correction) + credit cues removed
#   * audio loudness-enhanced (-44.07 -> -14.02 LUFS)
#   * A/V sync QC verified (frame timing flawless; sync preserved ~1 ms)
#
# The film bitstream is IDENTICAL to release av1-audiofix-51760797436
# (parts are downloaded, hash-verified, and re-uploaded under the v7 tag
# with a V7-REPORT.md documenting the whole chain). The size-reduction
# test was abandoned at the user's request; nothing from it is included.
set -eEuo pipefail
trap 'echo "::error::v7-publish failed rc=$? line=$LINENO cmd=$BASH_COMMAND"' ERR

REPO_SLUG="${GITHUB_REPOSITORY:-lLeMatl/1080p-Telesync-LMHD-SoftSub}"
SRC_TAG="av1-audiofix-51760797436"
FILM_NAME="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"

log() { echo "[v7] $*"; }

download_parts() {
  log "downloading film parts from release $SRC_TAG ..."
  local i
  for i in 000 001 002; do
    local asset="${FILM_NAME}.part${i}"
    local url="https://github.com/${REPO_SLUG}/releases/download/${SRC_TAG}/${asset}"
    log "  $asset"
    curl -fL --retry 5 --retry-delay 5 -o "$asset" "$url"
  done
  curl -fL --retry 3 -o sha256.txt \
    "https://github.com/${REPO_SLUG}/releases/download/${SRC_TAG}/sha256.txt"
  ls -lh "${FILM_NAME}.part"*
  log "verifying concatenated SHA256 ..."
  cat "${FILM_NAME}.part"* > "${FILM_NAME}.verify"
  local expected got
  expected=$(awk '{print $1}' sha256.txt | head -1)
  got=$(sha256sum "${FILM_NAME}.verify" | cut -d' ' -f1)
  echo "expected: $expected"
  echo "actual  : $got"
  [ "$got" = "$expected" ] || { echo "ERROR: film SHA256 mismatch" >&2; return 1; }
  rm -f "${FILM_NAME}.verify"
  sha256sum "${FILM_NAME}.part"* > sha256-parts.txt
  cat sha256-parts.txt
  log "hash verified OK"
}

write_report() {
  cat > V7-REPORT.md <<'EOF'
# V7 — consolidated final release

One definitive version containing every fix applied to the source film
`Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv` (7,704,463,283 B HEVC):

## 1. Size reduced (AV1 compression)
- SVT-AV1 preset 4, CRF 15 (ab-av1 thorough search, VMAF target 97 → achieved 97.01)
- 7.70 GB → **4.02 GB (−47.8%)**, 1920×1080, 60 fps, 10-bit
- Previous release: `av1-51690167692-r1`

## 2. Subtitle synced + cleaned
- Diagnosis: linear drift `offset(t) ≈ −0.001067·t + 1.192 s`
  (≈1.2 s late at start → ≈7.9 s early at end, ≈−9.1 s total drift)
- Correction: `new_time = old_time × 1.001067 − 1192 ms`, measured against the
  audio (Whisper ASR speech timing + speech-band envelope correlation)
- Verification: residual drift 0 ms, intercept −4 ms, median offset −20 ms
- Cleaning: 12 credit/ad cues removed whole (1546 → 1534 cues); no dialogue touched
- Previous release: `av1-subsfix-51757466053`

## 3. Audio improved (loudness)
- Source was a clean studio AAC stereo mix (no hiss/rumble/clipping/DC measured)
  but mastered ~30 dB below standard
- Two-pass `loudnorm`: −44.07 LUFS / −28.66 dBTP → **−14.02 LUFS / −1.32 dBTP**,
  dynamics (LRA 4.40 LU) preserved, AAC re-encoded at 320 kbit/s
- Previous release: `av1-audiofix-51760797436`

## 4. A/V sync verified (no correction needed)
- Frame timing: 508,983 video packets, mean 16.667 ms, **0 gaps / 0 short /
  0 zero deltas** over the whole film — no dropped or duplicated frames
- Cadence: clean 24 fps frames duplicated into the 60 fps container
  (source presentation rate), uniform in every sampled clip
- Sync: the loudnorm re-encode delayed audio content +20.0 ms, compensated by
  −21 ms container start offset → net presentation shift ≈ −1 ms.
  Subtitles verify against speech at ≈ −20 ms median residual.
  Four independent content-correlation methods found no constant A/V offset.
- No timestamp shift was applied (not needed)

## This release
The film parts are bit-identical to `av1-audiofix-51760797436`
(SHA256 in `sha256.txt` / `sha256-parts.txt`), republished as the single
consolidated **V7**. A further size-reduction test (preset 3 + film grain)
was evaluated and abandoned at the user's request — it is not included.

Reassemble: `cat Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv.part* > Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv`
EOF
  cat V7-REPORT.md
}

publish() {
  local tag="v7"
  local assets=("${FILM_NAME}.part"* sha256.txt sha256-parts.txt V7-REPORT.md)
  ls -lh "${assets[@]}"
  local exists=0
  if gh release view "$tag" >/dev/null 2>&1; then exists=1; fi
  local gh_rc=0
  set +e
  if [ "$exists" -eq 1 ]; then
    gh release upload "$tag" "${assets[@]}" --clobber > gh-publish.log 2>&1
  else
    gh release create "$tag" "${assets[@]}" \
      --target "${GITHUB_SHA:-}" \
      --title "V7 — Final consolidated: AV1 compressed + subtitle synced/cleaned + audio enhanced + A/V sync verified" \
      --notes-file V7-REPORT.md > gh-publish.log 2>&1
  fi
  gh_rc=$?
  set -e
  cat gh-publish.log || true
  if [ "$gh_rc" -ne 0 ]; then
    local tail_msg
    tail_msg=$(tail -n 20 gh-publish.log 2>/dev/null | tr '\n' ' ' | cut -c1-900)
    echo "::error::PUBLISH_FAILED rc=$gh_rc tag=$tag :: $tail_msg"
    return "$gh_rc"
  fi
  gh release view "$tag" --json url,tagName,assets \
    --jq '{url, tagName, assets: [.assets[] | {name, size}]}' | tee release-info.json
  gh release view "$tag" --json url -q .url > release-url.txt
  cat release-url.txt
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    download-parts) shift; download_parts "$@" ;;
    write-report) shift; write_report "$@" ;;
    publish) shift; publish "$@" ;;
    *) echo "usage: v7-publish.sh <download-parts|write-report|publish>" >&2; exit 2 ;;
  esac
}

main "$@"
