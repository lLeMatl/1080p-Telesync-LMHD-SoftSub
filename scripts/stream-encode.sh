#!/usr/bin/env bash
# Build browser-friendly streaming MP4s (H.264 + AAC, faststart) from the V7 film
# parts stored in the repo root via Git LFS, and publish them to release stream-v1.
set -euo pipefail

TAG="stream-v1"
PREFIX="Avengers.Doomsday.2026"
WORK="work"
SRC="$WORK/source.mkv"
RELDIR="$WORK/release"
LOGDIR="$WORK/logs"
FILM="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"

export GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
STEP="init"
trap 'code=$?; echo "::error title=Stream encode failed::step=${STEP} exit=${code}"; summary "FAILED during step: ${STEP} (exit ${code})"; exit "$code"' ERR

mkdir -p "$RELDIR" "$LOGDIR"

summary() {
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    printf '%s\n' "$*" >> "$GITHUB_STEP_SUMMARY"
  fi
  printf '%s\n' "$*"
}

parts=("$FILM.part000" "$FILM.part001" "$FILM.part002")
expected_sizes=(1887436800 1887436800 295860755)

STEP="verify part sizes"
echo "== Verifying LFS film parts =="
for i in 0 1 2; do
  f="${parts[$i]}"
  test -f "$f" || { echo "Missing part: $f" >&2; exit 1; }
  size="$(stat -c%s "$f")"
  if [ "$size" != "${expected_sizes[$i]}" ]; then
    echo "Unexpected size for $f: $size (expected ${expected_sizes[$i]})" >&2
    exit 1
  fi
  echo "$f  $size bytes OK"
done

STEP="assemble and verify source"
echo "== Assembling source MKV =="
cat "${parts[@]}" > "$SRC"
rm -f "${parts[@]}"
actual_sha="$(sha256sum "$SRC" | awk '{print $1}')"
echo "source sha256=$actual_sha"
summary "- Source SHA256: $actual_sha"
gh release download v7 --pattern sha256.txt --dir "$WORK/expected"
EXPECTED_SHA="$(awk 'NR==1{print $1}' "$WORK/expected/sha256.txt")"
echo "expected sha256=$EXPECTED_SHA"
if [ -z "$EXPECTED_SHA" ] || [ "$actual_sha" != "$EXPECTED_SHA" ]; then
  echo "::error title=Source SHA256 mismatch::actual=${actual_sha} expected=${EXPECTED_SHA}"
  echo "Source SHA256 mismatch (expected $EXPECTED_SHA)" >&2
  exit 1
fi

STEP="probe source"
ffprobe -hide_banner -v error -show_format -show_streams "$SRC" > "$LOGDIR/ffprobe.txt" 2>&1 || true
cat "$LOGDIR/ffprobe.txt" || true

SUB_COUNT="$(ffprobe -v error -select_streams s -show_entries stream=index -of csv=p=0 "$SRC" 2>/dev/null | grep -c . || true)"
if [ -z "${SUB_COUNT:-}" ]; then SUB_COUNT=0; fi
echo "subtitle streams: $SUB_COUNT"

encode_one() {
  local quality="$1" width="$2" height="$3" crf="$4" maxrate="$5" bufsize="$6" level="$7" audio_k="$8"
  STEP="encode $quality"
  local out="$RELDIR/${PREFIX}.${quality}.H264.AAC.MarvelVerse.mp4"
  local log="$LOGDIR/encode-${quality}.log"
  echo "== Encoding $quality (${width}x${height}) -> $out =="
  local cmd=(
    ffmpeg -hide_banner -y -i "$SRC"
    -vf "fps=30,scale=${width}:${height}:flags=lanczos,format=yuv420p"
    -map 0:v:0 -map 0:a:0
  )
  if [ "$SUB_COUNT" -gt 0 ]; then
    cmd+=(-map 0:s:0)
  fi
  cmd+=(
    -c:v libx264 -preset veryfast -tune film -profile:v high -level "$level"
    -crf "$crf" -maxrate "$maxrate" -bufsize "$bufsize"
    -c:a aac -b:a "${audio_k}k" -ac 2 -ar 48000
  )
  if [ "$SUB_COUNT" -gt 0 ]; then
    cmd+=(-c:s mov_text -metadata:s:s:0 language=per -metadata:s:s:0 title="فارسی")
  fi
  cmd+=(-movflags +faststart -video_track_timescale 90000 "$out")
  if ! "${cmd[@]}" > "$log" 2>&1; then
    echo "Encode failed for $quality; last log lines:" >&2
    tail -n 80 "$log" >&2 || true
    echo "::error title=Encode failed $quality::$(tail -n 3 "$log" 2>/dev/null | tr '\n' ' ' | cut -c1-500)"
    exit 1
  fi
  tail -n 5 "$log" || true
  ffprobe -v error -show_entries format=size,duration -of default=noprint_wrappers=1 "$out" || true
  ls -lh "$out"
  summary "- $quality: $(basename "$out") ($(stat -c%s "$out") bytes)"
}

summary "## Stream encode"
summary ""

STEP="smoke test (6 seconds)"
SMOKE="$WORK/smoke-720.mp4"
smoke_cmd=(
  ffmpeg -hide_banner -y -t 6 -i "$SRC"
  -vf "fps=30,scale=1280:720:flags=lanczos,format=yuv420p"
  -map 0:v:0 -map 0:a:0
)
if [ "$SUB_COUNT" -gt 0 ]; then
  smoke_cmd+=(-map 0:s:0)
fi
smoke_cmd+=(
  -c:v libx264 -preset veryfast -tune film -profile:v high -level 4.1
  -crf 23 -maxrate 1500k -bufsize 3000k
  -c:a aac -b:a 160k -ac 2 -ar 48000
)
if [ "$SUB_COUNT" -gt 0 ]; then
  smoke_cmd+=(-c:s mov_text -metadata:s:s:0 language=per -metadata:s:s:0 title="فارسی")
fi
smoke_cmd+=(-movflags +faststart "$SMOKE")
if ! "${smoke_cmd[@]}" > "$LOGDIR/smoke.log" 2>&1; then
  echo "::error title=Smoke test failed::$(tail -n 5 "$LOGDIR/smoke.log" 2>/dev/null | tr '\n' ' ' | cut -c1-700)"
  tail -n 80 "$LOGDIR/smoke.log" >&2 || true
  exit 1
fi
ffprobe -v error -show_entries stream=codec_type,codec_name -of csv=p=0 "$SMOKE" > "$LOGDIR/smoke-probe.txt" || true
grep -q "video,h264" "$LOGDIR/smoke-probe.txt" && grep -q "audio,aac" "$LOGDIR/smoke-probe.txt"
rm -f "$SMOKE"
summary "- Smoke test: OK (H.264 video + AAC audio)"

encode_one "720p" 1280 720 23 1500k 3000k 4.1 160
encode_one "480p" 854 480 26 800k 1600k 3.1 128
encode_one "360p" 640 360 28 450k 900k 3.0 96

if [ "$SUB_COUNT" -gt 0 ]; then
  VTT="$RELDIR/${PREFIX}.Farsi.WebVTT.vtt"
  if ffmpeg -hide_banner -y -i "$SRC" -map 0:s:0 -c:s webvtt "$VTT" > "$LOGDIR/vtt.log" 2>&1 && [ -s "$VTT" ]; then
    echo "WebVTT subtitle created: $VTT ($(stat -c%s "$VTT") bytes)"
    summary "- WebVTT: $(basename "$VTT") ($(stat -c%s "$VTT") bytes)"
  else
    echo "WebVTT conversion failed or empty; continuing without standalone VTT." >&2
    tail -n 40 "$LOGDIR/vtt.log" >&2 || true
    rm -f "$VTT"
  fi
fi

rm -f "$SRC"

echo "== Checksums and release notes =="
(cd "$RELDIR" && sha256sum *.mp4 *.vtt 2>/dev/null > STREAM-SHA256.txt || sha256sum *.mp4 > STREAM-SHA256.txt)
cat > "$WORK/release-notes.md" <<EOF
# Avengers: Doomsday — Online streaming versions

Browser-friendly MP4 streams (H.264 + AAC, faststart) transcoded from the verified V7 AV1 film.

- 720p — balanced quality, recommended on good connections
- 480p — for slower connections
- 360p — lowest bandwidth

Persian subtitles are embedded in the MP4 files when available and also provided as WebVTT where present.

For the full-quality downloadable V7 (1080p60 AV1, MKV parts), use the v7 release.
EOF
cat "$RELDIR/STREAM-SHA256.txt"

echo "== Publishing release $TAG =="
export GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
if gh release view "$TAG" >/dev/null 2>&1; then
  gh release upload "$TAG" "$RELDIR"/* --clobber
  gh release edit "$TAG" --title "Avengers: Doomsday — Online Streaming (H.264)" --notes-file "$WORK/release-notes.md" --latest=false
else
  gh release create "$TAG" "$RELDIR"/* \
    --title "Avengers: Doomsday — Online Streaming (H.264)" \
    --notes-file "$WORK/release-notes.md" \
    --latest=false
fi

summary ""
summary "Published release: $TAG"
summary "Assets are in $RELDIR"
echo "Done."
