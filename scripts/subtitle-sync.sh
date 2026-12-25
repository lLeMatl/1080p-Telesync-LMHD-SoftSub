#!/usr/bin/env bash
# Subtitle sync + cleaning pipeline (see subtitle_analyze.py / subtitle_apply.py).
# Works on the AV1 film from release av1-51690167692-r1.
set -eEuo pipefail
trap 'echo "::error::subtitle-sync failed rc=$? line=$LINENO cmd=$BASH_COMMAND"' ERR

REPO_SLUG="${GITHUB_REPOSITORY:-lLeMatl/1080p-Telesync-LMHD-SoftSub}"
AV1_TAG="av1-51690167692-r1"
FILM_NAME="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"
FILM_SHA256="b6a508f67f0a4c9abf1dccf5c0443183df2a3d98f6d8294ab6e8fc50c6606477"
FIXED_SRT_ASSET="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.AV1.fa.srt"
SKILL_DIR="/tmp/ffmpeg-video-editor"

log() { echo "[subtitle-sync] $*"; }

install_tools() {
  log "installing ffmpeg + python subtitle libraries + skill ..."
  sudo apt-get update -qq
  sudo apt-get install -y -qq ffmpeg curl jq ca-certificates >/dev/null
  hash -r
  if ! ffmpeg -hide_banner -encoders 2>/dev/null | grep -q copy; then :; fi
  pip3 install --break-system-packages -q pysubs2 numpy faster-whisper
  rm -rf "$SKILL_DIR"
  git clone --depth 1 -q https://github.com/bryanwhl/ffmpeg-video-editor.git "$SKILL_DIR"
  chmod +x "$SKILL_DIR"/scripts/*.sh
  ffmpeg -version | head -1
  python3 -c "import pysubs2, numpy, faster_whisper; print('pysubs2', pysubs2.__version__, '| numpy', numpy.__version__, '| faster-whisper OK')"
  df -h . | tail -1
}

download_film() {
  log "downloading AV1 film parts from release $AV1_TAG ..."
  local parts=()
  local i
  for i in 000 001 002; do
    local asset="${FILM_NAME}.part${i}"
    local url="https://github.com/${REPO_SLUG}/releases/download/${AV1_TAG}/${asset}"
    log "  $asset"
    curl -fL --retry 5 --retry-delay 5 -o "$asset" "$url"
    parts+=("$asset")
  done
  cat "${parts[@]}" > film-in.mkv
  rm -f "${parts[@]}"
  ls -lh film-in.mkv
  log "verifying SHA256 of reassembled film ..."
  local got
  got=$(sha256sum film-in.mkv | cut -d' ' -f1)
  echo "expected: $FILM_SHA256"
  echo "actual  : $got"
  [ "$got" = "$FILM_SHA256" ] || { echo "ERROR: film SHA256 mismatch" >&2; return 1; }
}

extract() {
  log "probing film with skill probe.sh ..."
  "$SKILL_DIR/scripts/probe.sh" -j film-in.mkv > film-probe.json
  "$SKILL_DIR/scripts/probe.sh" film-in.mkv > film-probe-summary.txt 2>/dev/null || true
  cat film-probe-summary.txt 2>/dev/null || true
  log "extracting subtitle -> subs-original.srt"
  ffmpeg -hide_banner -loglevel warning -y -i film-in.mkv -map 0:s:0 -c:s srt subs-original.srt
  ls -lh subs-original.srt
  log "extracting mono 8 kHz audio for sync analysis -> audio.raw"
  ffmpeg -hide_banner -loglevel warning -y -i film-in.mkv -map 0:a:0 -ac 1 -ar 8000 -f s16le audio.raw
  ls -lh audio.raw
  log "extracting mono 16 kHz audio for ASR -> audio16.raw"
  ffmpeg -hide_banner -loglevel warning -y -i film-in.mkv -map 0:a:0 -ac 1 -ar 16000 -f s16le audio16.raw
  ls -lh audio16.raw
}

inspect() {
  log "inspecting cues (first 30 / last 20) and credit-removal dry run ..."
  python3 - <<'PY' > INSPECT-CUES.md
import pysubs2
subs = pysubs2.load("subs-original.srt")
print(f"# Cue inspection - total cues: {len(subs.events)}")
print()
print("## First 30 cues")
for i, e in enumerate(subs.events[:30]):
    print(f"- #{i+1} [{e.start}ms --> {e.end}ms] {e.text!r}")
print()
print("## Last 20 cues")
for i, e in enumerate(subs.events[-20:]):
    print(f"- #{len(subs.events)-20+i+1} [{e.start}ms --> {e.end}ms] {e.text!r}")
PY
  python3 scripts/subtitle_apply.py subs-original.srt --dry-run --report INSPECT-CREDITS.md
  cat INSPECT-CUES.md
}

analyze() {
  log "running envelope-correlation sync analysis ..."
  python3 scripts/subtitle_analyze.py subs-original.srt audio.raw \
    --report SYNC-REPORT.md --env-out sync.env 2>&1 | tee analyze.log
  cat sync.env 2>/dev/null || true
}

asr() {
  local srt="${1:-subs-original.srt}"
  local report="${2:-ASR-REPORT.md}"
  local envout="${3:-asr.env}"
  log "running ASR (Whisper) sync measurement on $srt ..."
  python3 scripts/subtitle_asr.py "$srt" audio16.raw \
    --report "$report" --env-out "$envout" 2>&1 | tee "${envout%.env}.log"
  cat "$envout"
}

verify_asr() {
  log "verifying cleaned subtitle sync by ASR (must be ~0) ..."
  python3 scripts/subtitle_asr.py subs-fixed.srt audio16.raw \
    --report ASR-VERIFY-REPORT.md --env-out asr-verify.env 2>&1 | tee asr-verify.log
  cat asr-verify.env
  python3 - <<'PY'
import sys
env = dict(l.split('=', 1) for l in open('asr-verify.env') if '=' in l)
med = int(float(env.get('MEDIAN_OFFSET_MS', '9999')))
drift = int(float(env.get('TOTAL_DRIFT_MS', '9999')))
print(f"ASR verify: median offset {med} ms, total drift {drift} ms")
if abs(med) > 150 or abs(drift) > 300:
    print("ERROR: ASR verification failed (residual offset/drift too large); "
          "refusing to publish", file=sys.stderr)
    sys.exit(1)
print("ASR verification passed")
PY
}

apply_clean() {
  local shift_ms="${SUB_SHIFT_MS:-0}"
  local scale="${SUB_SCALE:-1.0}"
  log "cleaning subtitles (shift=${shift_ms}ms scale=${scale}) ..."
  python3 scripts/subtitle_apply.py subs-original.srt subs-fixed.srt \
    --shift-ms="$shift_ms" --scale="$scale" --report CLEAN-REPORT.md
  ls -lh subs-fixed.srt
}

verify_sync() {
  log "re-measuring sync of cleaned subtitle (must be ~0 ms) ..."
  python3 scripts/subtitle_analyze.py subs-fixed.srt audio.raw \
    --report SYNC-VERIFY-REPORT.md --env-out sync-verify.env 2>&1 | tee sync-verify.log
  cat sync-verify.env
  local resid
  resid=$(grep '^MEDIAN_OFFSET_MS=' sync-verify.env | cut -d= -f2)
  log "residual median window offset after correction: ${resid} ms"
  # python check for sign-safe comparison. The envelope method has a known
  # method bias on this film, so this is a gross-error gate (500 ms); the
  # ASR verification (verify-asr, 150/300 ms) is the precision gate.
  python3 - "$resid" <<'PY'
import sys
resid = int(sys.argv[1])
if abs(resid) > 500:
    print(f"ERROR: residual offset {resid} ms exceeds 500 ms gross-error "
          "tolerance; refusing to publish", file=sys.stderr)
    sys.exit(1)
print(f"residual offset {resid} ms within gross-error tolerance")
PY
}

remux() {
  # preserve the original subtitle stream's language/title tags if present
  local meta_args=()
  local lang title
  lang=$(python3 - <<'PY'
import json
try:
    d = json.load(open("film-probe.json"))
    s = next((x for x in d["streams"] if x.get("codec_type") == "subtitle"), {})
    print(s.get("tags", {}).get("language", ""))
except Exception:
    print("")
PY
  )
  title=$(python3 - <<'PY'
import json
try:
    d = json.load(open("film-probe.json"))
    s = next((x for x in d["streams"] if x.get("codec_type") == "subtitle"), {})
    print(s.get("tags", {}).get("title", ""))
except Exception:
    print("")
PY
  )
  [ -n "$lang" ] && meta_args+=(-metadata:s:0 "language=${lang}")
  [ -n "$title" ] && meta_args+=(-metadata:s:0 "title=${title}")
  log "remuxing film with cleaned subtitle (video/audio stream copy) ..."
  ffmpeg -hide_banner -loglevel warning -y \
    -i film-in.mkv -i subs-fixed.srt \
    -map 0:v:0 -map 0:a -map 1:s:0 \
    -c:v copy -c:a copy -c:s srt "${meta_args[@]}" \
    -cues_to_front yes "$FILM_NAME"
  rm -f film-in.mkv audio.raw audio16.raw
  ls -lh "$FILM_NAME"
}

verify_final() {
  log "verifying final film (probe + subtitle round-trip + duration + decode) ..."
  "$SKILL_DIR/scripts/probe.sh" -j "$FILM_NAME" > final-probe.json
  "$SKILL_DIR/scripts/probe.sh" "$FILM_NAME" > final-probe-summary.txt 2>/dev/null || true
  ffmpeg -hide_banner -loglevel warning -y -i "$FILM_NAME" -map 0:s:0 -c:s srt subs-from-final.srt
  python3 - <<'PY'
import json, pysubs2, subprocess, sys
a = pysubs2.load("subs-fixed.srt")
b = pysubs2.load("subs-from-final.srt")
print(f"fixed cues: {len(a.events)}, cues in final mkv: {len(b.events)}")
if len(a.events) != len(b.events):
    print("ERROR: cue count mismatch between fixed srt and final mkv", file=sys.stderr)
    sys.exit(1)
bad = 0
for x, y in zip(a.events, b.events):
    if x.start != y.start or x.end != y.end or x.text.strip() != y.text.strip():
        bad += 1
        if bad <= 5:
            print(f"MISMATCH fixed[{x.start}-{x.end}] {x.text!r} vs final[{y.start}-{y.end}] {y.text!r}")
print(f"cue mismatches: {bad}")
if bad:
    sys.exit(1)

def probe_duration(path):
    d = json.load(open(path))
    return float(d["format"]["duration"])

src_dur = probe_duration("film-probe.json")
fin_dur = probe_duration("final-probe.json")
print(f"duration source={src_dur:.3f}s final={fin_dur:.3f}s diff={abs(src_dur-fin_dur):.3f}s")
if abs(src_dur - fin_dur) > 2:
    print("ERROR: duration mismatch > 2s", file=sys.stderr); sys.exit(1)
print("subtitle round-trip + duration OK")
PY
  # decode spot-checks (separate for clear failure attribution)
  local dur
  dur=$(python3 -c "import json; print(float(json.load(open('final-probe.json'))['format']['duration']))")
  local mid endpos
  mid=$(python3 -c "print(max(0.0, $dur/2 - 5))")
  endpos=$(python3 -c "print(max(0.0, $dur - 30))")
  for pos in 0 "$mid" "$endpos"; do
    log "decode check at ${pos}s ..."
    ffmpeg -hide_banner -loglevel error -y -ss "$pos" -i "$FILM_NAME" -t 10 -f null -
  done
  echo "VERIFY_OK"
}

assemble_report() {
  {
    echo "# AV1 film with cleaned + precisely synced subtitle"
    echo ""
    echo "- Applied shift: ${SUB_SHIFT_MS:-0} ms; scale: ${SUB_SCALE:-1.0}"
    echo "- Film SHA256 (reassembled): $(sha256sum "$FILM_NAME" | cut -d' ' -f1)"
    echo ""
    echo "## Cleaning report"
    echo ""
    cat CLEAN-REPORT.md 2>/dev/null || echo "(clean report missing)"
    echo ""
    echo "## Sync analysis (re-measured on this run)"
    echo ""
    cat SYNC-REPORT.md 2>/dev/null || echo "(sync report missing)"
    echo ""
    echo "## Sync verification (cleaned subtitle, must be ~0)"
    echo ""
    cat SYNC-VERIFY-REPORT.md 2>/dev/null || echo "(sync verification missing)"
    echo ""
    echo "## ASR measurement (original subtitle)"
    echo ""
    cat ASR-REPORT.md 2>/dev/null || echo "(ASR report missing)"
    echo ""
    echo "## ASR verification (cleaned subtitle, must be ~0)"
    echo ""
    cat ASR-VERIFY-REPORT.md 2>/dev/null || echo "(ASR verification missing)"
  } > REPORT.md
  cat REPORT.md
}

publish() {
  local tag="$1"
  sha256sum "$FILM_NAME" > sha256.txt
  cp subs-fixed.srt "$FIXED_SRT_ASSET"
  local assets=()
  local size
  size=$(stat -c%s "$FILM_NAME")
  log "publishing $FILM_NAME ($size bytes) to release $tag ..."
  if [ "$size" -le 1992294400 ]; then
    assets=("$FILM_NAME" "$FIXED_SRT_ASSET" sha256.txt REPORT.md)
  else
    log "splitting film into 1800 MiB parts ..."
    split -b 1800M -d -a 3 "$FILM_NAME" "${FILM_NAME}.part"
    rm -f "$FILM_NAME"
    ls -lh "${FILM_NAME}.part"*
    sha256sum "${FILM_NAME}.part"* > sha256-parts.txt
    {
      echo ""
      echo "## Reassemble the film"
      echo ""
      echo "    cat ${FILM_NAME}.part000 ${FILM_NAME}.part001 ... > ${FILM_NAME}"
      echo ""
      echo "Windows: copy /b ${FILM_NAME}.part000+${FILM_NAME}.part001+... ${FILM_NAME}"
      echo ""
    } >> REPORT.md
    assets=("${FILM_NAME}.part"* "$FIXED_SRT_ASSET" sha256.txt sha256-parts.txt REPORT.md)
  fi
  ls -lh "${assets[@]}"
  local exists=0
  if gh release view "$tag" >/dev/null 2>&1; then exists=1; fi
  local gh_rc=0
  set +e
  if [ "$exists" -eq 1 ]; then
    gh release upload "$tag" "${assets[@]}" --clobber > gh-publish.log 2>&1
  else
    gh release create "$tag" "${assets[@]}" \
      --title "Avengers.Doomsday.2026 AV1 - cleaned + synced subtitle" \
      --notes-file REPORT.md > gh-publish.log 2>&1
  fi
  gh_rc=$?
  set -e
  cat gh-publish.log || true
  if [ "$gh_rc" -ne 0 ]; then
    local tail_msg
    tail_msg=$(tail -n 20 gh-publish.log 2>/dev/null | tr '\n' ' ' | cut -c1-900)
    echo "::error::PUBLISH_FAILED rc=$gh_rc tag=$tag assets=${assets[*]} :: $tail_msg"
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
    install-tools) shift; install_tools "$@" ;;
    download-film) shift; download_film "$@" ;;
    extract) shift; extract "$@" ;;
    inspect) shift; inspect "$@" ;;
    analyze) shift; analyze "$@" ;;
    asr) shift; asr "$@" ;;
    verify-asr) shift; verify_asr "$@" ;;
    apply) shift; apply_clean "$@" ;;
    verify-sync) shift; verify_sync "$@" ;;
    remux) shift; remux "$@" ;;
    verify-final) shift; verify_final "$@" ;;
    assemble-report) shift; assemble_report "$@" ;;
    publish) shift; publish "$@" ;;
    *) echo "usage: subtitle-sync.sh <install-tools|download-film|extract|inspect|analyze|asr|verify-asr|apply|verify-sync|remux|verify-final|assemble-report|publish> [args]" >&2; exit 2 ;;
  esac
}

main "$@"
