#!/usr/bin/env bash
# Extract the embedded (final, synced) Persian subtitle from the V7 film
# parts as same-origin SRT/WebVTT assets and push them to the branch,
# so the sample player's live subtitle overlay works reliably.
set -euo pipefail

FILM="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"
WORK="work"
SRC="$WORK/source.mkv"
SUBDIR="assets/subtitles"
SRT_FILE="$SUBDIR/Avengers.Doomsday.2026.Farsi.srt"
VTT_FILE="$SUBDIR/Avengers.Doomsday.2026.Farsi.vtt"

export GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
STEP="init"
trap 'code=$?; echo "::error title=Subtitle extract failed::step=${STEP} exit=${code}"; exit "$code"' ERR

mkdir -p "$WORK" "$SUBDIR" "$(dirname "$WORK/push.log")"

parts=("$FILM.part000" "$FILM.part001" "$FILM.part002")
expected_sizes=(1887436800 1887436800 295860755)

STEP="verify part sizes"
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
cat "${parts[@]}" > "$SRC"
rm -f "${parts[@]}"
actual_sha="$(sha256sum "$SRC" | awk '{print $1}')"
gh release download v7 --pattern sha256.txt --dir "$WORK/expected"
expected_sha="$(awk 'NR==1{print $1}' "$WORK/expected/sha256.txt")"
echo "source sha256=$actual_sha expected=$expected_sha"
if [ -z "$expected_sha" ] || [ "$actual_sha" != "$expected_sha" ]; then
  echo "::error title=Source SHA256 mismatch::actual=${actual_sha} expected=${expected_sha}"
  exit 1
fi

STEP="extract subtitles"
SUB_COUNT="$(ffprobe -v error -select_streams s -show_entries stream=index -of csv=p=0 "$SRC" 2>/dev/null | grep -c . || true)"
if [ -z "${SUB_COUNT:-}" ] || [ "$SUB_COUNT" -le 0 ]; then
  echo "::error title=No subtitle stream::Film has no subtitle stream to extract."
  exit 1
fi
ffmpeg -hide_banner -y -i "$SRC" -map 0:s:0 -c:s srt "$SRT_FILE"
ffmpeg -hide_banner -y -i "$SRC" -map 0:s:0 -c:s webvtt "$VTT_FILE"
test -s "$SRT_FILE"
test -s "$VTT_FILE"
cue_count="$(grep -c -- '-->' "$VTT_FILE" || true)"
echo "vtt cues: $cue_count"
if [ "${cue_count:-0}" -le 0 ]; then
  echo "::error title=Empty WebVTT::No cues were extracted."
  exit 1
fi
ls -lh "$SRT_FILE" "$VTT_FILE"
head -n 12 "$VTT_FILE" || true

STEP="commit subtitle assets"
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add "$SUBDIR"
git status --short
git commit -q -m "Add Persian subtitle assets for live sample subtitles"

STEP="push to branch"
if ! git push origin "HEAD:${GITHUB_REF_NAME}" > "$WORK/git-push.log" 2>&1; then
  echo "::error title=Git push failed::$(tail -n 5 "$WORK/git-push.log" 2>/dev/null | tr '\n' ' ' | cut -c1-800)"
  cat "$WORK/git-push.log" >&2 || true
  exit 1
fi
cat "$WORK/git-push.log" || true
echo "Pushed subtitle assets to ${GITHUB_REF_NAME}"
