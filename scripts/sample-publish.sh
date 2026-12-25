#!/usr/bin/env bash
# Modes:
#  sample     -> encode first 15 minutes at $QUALITY (matrix job)
#  subtitles  -> extract full Persian SRT/WebVTT from the V7 film
#  publish    -> publish artifacts from the other jobs to release sample-v1
set -euo pipefail

MODE="${1:-}"
TAG="sample-v1"
PREFIX="Avengers.Doomsday.2026"
WORK="work"
SRC="$WORK/source.mkv"
OUT="out"
LOGDIR="$WORK/logs"
FILM="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"
ARTIFACT_DIR="${ARTIFACT_DIR:-artifacts}"

export GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
STEP="init"
trap 'code=$?; echo "::error title=Sample publish failed::mode=${MODE} step=${STEP} exit=${code}"; exit "$code"' ERR

mkdir -p "$WORK" "$LOGDIR" "$OUT"

verify_and_assemble() {
  STEP="verify part sizes"
  local parts=("$FILM.part000" "$FILM.part001" "$FILM.part002")
  local expected_sizes=(1887436800 1887436800 295860755)
  local i f size
  for i in 0 1 2; do
    f="${parts[$i]}"
    test -f "$f" || { echo "Missing part: $f" >&2; exit 1; }
    size="$(stat -c%s "$f")"
    if [ "$size" != "${expected_sizes[$i]}" ]; then
      echo "Unexpected size for $f: $size (expected ${expected_sizes[$i]})" >&2
      exit 1
    fi
  done

  STEP="assemble and verify source"
  cat "${parts[@]}" > "$SRC"
  rm -f "${parts[@]}"
  local actual_sha expected_sha
  actual_sha="$(sha256sum "$SRC" | awk '{print $1}')"
  gh release download v7 --pattern sha256.txt --dir "$WORK/expected"
  expected_sha="$(awk 'NR==1{print $1}' "$WORK/expected/sha256.txt")"
  echo "source sha256=$actual_sha expected=$expected_sha"
  if [ -z "$expected_sha" ] || [ "$actual_sha" != "$expected_sha" ]; then
    echo "::error title=Source SHA256 mismatch::actual=${actual_sha} expected=${expected_sha}"
    exit 1
  fi

  STEP="probe source"
  ffprobe -hide_banner -v error -show_format -show_streams "$SRC" > "$LOGDIR/ffprobe.txt" 2>&1 || true
  SUB_COUNT="$(ffprobe -v error -select_streams s -show_entries stream=index -of csv=p=0 "$SRC" 2>/dev/null | grep -c . || true)"
  if [ -z "${SUB_COUNT:-}" ]; then SUB_COUNT=0; fi
  echo "subtitle streams: $SUB_COUNT"
}

case "$MODE" in
  sample)
    : "${QUALITY:?QUALITY is required}"
    : "${WIDTH:?WIDTH is required}"
    : "${HEIGHT:?HEIGHT is required}"
    : "${CRF:?CRF is required}"
    : "${MAXRATE:?MAXRATE is required}"
    : "${BUFSIZE:?BUFSIZE is required}"
    : "${LEVEL:?LEVEL is required}"
    : "${AUDIO_K:?AUDIO_K is required}"
    PRESET="${PRESET:-veryfast}"
    verify_and_assemble
    STEP="encode ${QUALITY} sample"
    OUT_FILE="$OUT/${PREFIX}.SAMPLE.15min.${QUALITY}.H264.AAC.MarvelVerse.mp4"
    SECONDS_LIMIT=900
    cmd=(
      ffmpeg -hide_banner -y -t "$SECONDS_LIMIT" -i "$SRC"
      -vf "fps=30,scale=${WIDTH}:${HEIGHT}:flags=lanczos,format=yuv420p"
      -map 0:v:0 -map 0:a:0
    )
    if [ "$SUB_COUNT" -gt 0 ]; then
      cmd+=(-map 0:s:0)
    fi
    cmd+=(
      -c:v libx264 -preset "$PRESET" -tune film -profile:v high -level "$LEVEL"
      -crf "$CRF" -maxrate "$MAXRATE" -bufsize "$BUFSIZE"
      -c:a aac -b:a "${AUDIO_K}k" -ac 2 -ar 48000
    )
    if [ "$SUB_COUNT" -gt 0 ]; then
      cmd+=(-c:s mov_text -metadata:s:s:0 language=per -metadata:s:s:0 title="فارسی")
    fi
    cmd+=(-movflags +faststart -video_track_timescale 90000 "$OUT_FILE")
    if ! "${cmd[@]}" > "$LOGDIR/sample-${QUALITY}.log" 2>&1; then
      echo "::error title=Sample encode failed ${QUALITY}::$(tail -n 5 "$LOGDIR/sample-${QUALITY}.log" 2>/dev/null | tr '\n' ' ' | cut -c1-700)"
      tail -n 80 "$LOGDIR/sample-${QUALITY}.log" >&2 || true
      exit 1
    fi
    STEP="verify ${QUALITY} sample"
    ffprobe -v error -show_entries stream=codec_type,codec_name -show_entries format=duration,size -of default=noprint_wrappers=1 "$OUT_FILE" > "$LOGDIR/sample-${QUALITY}-probe.txt"
    cat "$LOGDIR/sample-${QUALITY}-probe.txt"
    grep -q "codec_name=h264" "$LOGDIR/sample-${QUALITY}-probe.txt"
    grep -q "codec_name=aac" "$LOGDIR/sample-${QUALITY}-probe.txt"
    duration="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$OUT_FILE")"
    echo "sample duration=$duration"
    awk -v d="$duration" 'BEGIN{exit !(d>850 && d<910)}'
    ls -lh "$OUT_FILE"
    ;;

  subtitles)
    verify_and_assemble
    if [ "$SUB_COUNT" -le 0 ]; then
      echo "::error title=No subtitle stream::The V7 film has no subtitle stream to extract."
      exit 1
    fi
    STEP="extract subtitles"
    SRT_FILE="$OUT/${PREFIX}.Farsi.External.srt"
    VTT_FILE="$OUT/${PREFIX}.Farsi.External.vtt"
    ffmpeg -hide_banner -y -i "$SRC" -map 0:s:0 -c:s srt "$SRT_FILE" > "$LOGDIR/extract-srt.log" 2>&1
    ffmpeg -hide_banner -y -i "$SRC" -map 0:s:0 -c:s webvtt "$VTT_FILE" > "$LOGDIR/extract-vtt.log" 2>&1
    test -s "$SRT_FILE"
    test -s "$VTT_FILE"
    ls -lh "$SRT_FILE" "$VTT_FILE"
    head -n 20 "$SRT_FILE" || true
    head -n 20 "$VTT_FILE" || true
    ;;

  publish)
    STEP="collect artifacts"
    RELDIR="$WORK/release"
    mkdir -p "$RELDIR"
    cp "$ARTIFACT_DIR"/*.mp4 "$RELDIR"/
    cp "$ARTIFACT_DIR"/*.srt "$RELDIR"/
    cp "$ARTIFACT_DIR"/*.vtt "$RELDIR"/
    ls -lh "$RELDIR"
    STEP="checksums and notes"
    (cd "$RELDIR" && sha256sum *.mp4 *.srt *.vtt > STREAM-SHA256.txt)
    cat > "$WORK/release-notes.md" <<EOF
# Avengers: Doomsday — 15-minute sample + Persian subtitles

## Online sample (first 15 minutes only)
Browser-friendly MP4 samples (H.264 + AAC, faststart) in 720p / 480p / 360p.

## Persian subtitles (full film)
- Embedded: use the subtitle track inside the V7 MKV downloads or the MP4 downloads.
- External: download the SRT/WebVTT here and load it in your player, or place the SRT next to the video file with the same base name.

For the complete film in the highest quality, use the v7 release (1080p60 AV1, 3 parts).
EOF
    STEP="publish release"
    if gh release view "$TAG" >/dev/null 2>&1; then
      gh release upload "$TAG" "$RELDIR"/* --clobber
      gh release edit "$TAG" --title "Avengers: Doomsday — 15-min sample + Persian subtitles" --notes-file "$WORK/release-notes.md" --latest=false
    else
      gh release create "$TAG" "$RELDIR"/* \
        --title "Avengers: Doomsday — 15-min sample + Persian subtitles" \
        --notes-file "$WORK/release-notes.md" \
        --latest=false
    fi
    echo "Published $TAG"
    ;;

  *)
    echo "Usage: $0 sample|subtitles|publish" >&2
    exit 2
    ;;
esac
