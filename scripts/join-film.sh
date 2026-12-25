#!/usr/bin/env bash
# Join the three LFS film parts into one complete MKV (single download),
# extract the embedded Persian subtitle as same-origin SRT/WebVTT assets,
# and push both back to the branch.
set -euo pipefail

FILM="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"
WORK="work"
SUBDIR="assets/subtitles"
SRT_FILE="$SUBDIR/Avengers.Doomsday.2026.Farsi.srt"
VTT_FILE="$SUBDIR/Avengers.Doomsday.2026.Farsi.vtt"

export GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
STEP="init"
trap 'code=$?; echo "::error title=Join film failed::step=${STEP} exit=${code}"; exit "$code"' ERR

mkdir -p "$WORK" "$SUBDIR"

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

STEP="join parts"
cat "${parts[@]}" > "$FILM"
rm -f "${parts[@]}"
ls -lh "$FILM"

STEP="verify joined hash"
actual_sha="$(sha256sum "$FILM" | awk '{print $1}')"
gh release download v7 --pattern sha256.txt --dir "$WORK/expected"
expected_sha="$(awk 'NR==1{print $1}' "$WORK/expected/sha256.txt")"
echo "joined sha256=$actual_sha expected=$expected_sha"
if [ -z "$expected_sha" ] || [ "$actual_sha" != "$expected_sha" ]; then
  echo "::error title=Joined SHA256 mismatch::actual=${actual_sha} expected=${expected_sha}"
  exit 1
fi

STEP="extract subtitles"
SUB_COUNT="$(ffprobe -v error -select_streams s -show_entries stream=index -of csv=p=0 "$FILM" 2>/dev/null | grep -c . || true)"
if [ -z "${SUB_COUNT:-}" ] || [ "$SUB_COUNT" -le 0 ]; then
  echo "::error title=No subtitle stream::Joined film has no subtitle stream to extract."
  exit 1
fi
ffmpeg -hide_banner -y -i "$FILM" -map 0:s:0 -c:s srt "$SRT_FILE"
ffmpeg -hide_banner -y -i "$FILM" -map 0:s:0 -c:s webvtt "$VTT_FILE"
test -s "$SRT_FILE"
test -s "$VTT_FILE"
cue_count="$(grep -c -- '-->' "$VTT_FILE" || true)"
echo "vtt cues: $cue_count"
if [ "${cue_count:-0}" -le 0 ]; then
  echo "::error title=Empty WebVTT::No cues were extracted."
  exit 1
fi
ls -lh "$SRT_FILE" "$VTT_FILE"

STEP="track joined film with Git LFS"
printf '*.mkv filter=lfs diff=lfs merge=lfs -text\n' > .gitattributes
git lfs install --local
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

STEP="stage and commit"
git add .gitattributes
git add "$FILM" "$SUBDIR"
git add -A -- "${parts[@]}"
git status --short
git commit -q -m "Join film parts into single MKV and add Persian subtitle assets"

STEP="push LFS objects"
echo "LFS objects to upload:"
git lfs ls-files || true
if ! git lfs push origin "HEAD:${GITHUB_REF_NAME}" > "$WORK/lfs-push.log" 2>&1; then
  echo "::error title=LFS push failed::$(tail -n 5 "$WORK/lfs-push.log" 2>/dev/null | tr '\n' ' ' | cut -c1-800)"
  cat "$WORK/lfs-push.log" >&2 || true
  exit 1
fi
cat "$WORK/lfs-push.log" || true

STEP="push to branch"
if ! git push origin "HEAD:${GITHUB_REF_NAME}" > "$WORK/git-push.log" 2>&1; then
  echo "::error title=Git push failed::$(tail -n 5 "$WORK/git-push.log" 2>/dev/null | tr '\n' ' ' | cut -c1-800)"
  cat "$WORK/git-push.log" >&2 || true
  exit 1
fi
cat "$WORK/git-push.log" || true
echo "Pushed joined film + subtitle assets to ${GITHUB_REF_NAME}"
