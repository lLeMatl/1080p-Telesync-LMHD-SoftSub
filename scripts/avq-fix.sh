#!/usr/bin/env bash
# A/V quality control + sync fix pipeline.
#
#  analyze: on the current (audio-enhanced) film measure
#    * container stream start offsets (audio vs video)
#    * frame timing from packet PTS (gaps/shorts/duplicates, joins)
#    * cadence: mpdecimate duplicate estimate + vfrdet on sampled clips
#    * AV sync lag: luma-flash derivative vs audio spectral-flux onsets
#    * old-vs-new audio lag (delay introduced by the loudnorm re-encode)
#  apply:   lossless remux shifting audio timestamps by AV_AUDIO_SHIFT_MS
#           (itsoffset, stream copy), then verify + publish.
set -eEuo pipefail
trap 'echo "::error::avq-fix failed rc=$? line=$LINENO cmd=$BASH_COMMAND"' ERR

REPO_SLUG="${GITHUB_REPOSITORY:-lLeMatl/1080p-Telesync-LMHD-SoftSub}"
CUR_TAG="av1-audiofix-51760797436"
OLD_TAG="av1-subsfix-51757466053"
FILM_NAME="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"
SKILL_DIR="/tmp/ffmpeg-video-editor"

log() { echo "[avq-fix] $*"; }

install_tools() {
  log "installing ffmpeg + python libs + skill ..."
  sudo apt-get update -qq
  sudo apt-get install -y -qq ffmpeg curl jq ca-certificates >/dev/null
  hash -r
  pip3 install --break-system-packages -q numpy pysubs2
  rm -rf "$SKILL_DIR"
  git clone --depth 1 -q https://github.com/bryanwhl/ffmpeg-video-editor.git "$SKILL_DIR"
  chmod +x "$SKILL_DIR"/scripts/*.sh
  ffmpeg -version | head -1
  ffprobe -version | head -1
  python3 -c "import numpy; print('numpy', numpy.__version__)"
  df -h . | tail -1
}

download_release() {
  local tag="$1" out="$2"
  log "downloading film parts of release $tag -> $out ..."
  local i
  for i in 000 001 002; do
    local asset="${FILM_NAME}.part${i}"
    local url="https://github.com/${REPO_SLUG}/releases/download/${tag}/${asset}"
    log "  $asset"
    curl -fL --retry 5 --retry-delay 5 -o "$asset" "$url"
  done
  curl -fL --retry 3 -o "sha256-${tag}.txt" \
    "https://github.com/${REPO_SLUG}/releases/download/${tag}/sha256.txt"
  cat "${FILM_NAME}.part000" "${FILM_NAME}.part001" "${FILM_NAME}.part002" > "$out"
  rm -f "${FILM_NAME}.part"*
  ls -lh "$out"
  local expected got
  expected=$(awk '{print $1}' "sha256-${tag}.txt" | head -1)
  got=$(sha256sum "$out" | cut -d' ' -f1)
  echo "expected: $expected"
  echo "actual  : $got"
  [ "$got" = "$expected" ] || { echo "ERROR: film SHA256 mismatch for $tag" >&2; return 1; }
}

download_current() { download_release "$CUR_TAG" film-cur.mkv; }
download_old() { download_release "$OLD_TAG" film-old.mkv; }

probe_current() {
  log "probing current film with skill probe.sh ..."
  "$SKILL_DIR/scripts/probe.sh" -j film-cur.mkv > cur-probe.json
  "$SKILL_DIR/scripts/probe.sh" film-cur.mkv > cur-probe-summary.txt 2>/dev/null || true
  cat cur-probe-summary.txt 2>/dev/null || true
  python3 - <<'PY' > audio-info.env
import json
d = json.load(open("cur-probe.json"))
s = next((x for x in d["streams"] if x.get("codec_type") == "audio"), {})
print(f"AUDIO_CHANNELS={s.get('channels', 0)}")
print(f"AUDIO_SR={s.get('sample_rate', 0)}")
print(f"AUDIO_CODEC={s.get('codec_name', 'unknown')}")
PY
  cat audio-info.env
}

packets() {
  log "extracting video packet PTS (no decode) ..."
  ffprobe -v error -select_streams v:0 \
    -show_entries packet=pts_time -of default=noprint_wrappers=1:nokey=1 \
    film-cur.mkv > packets.tsv
  head -3 packets.tsv || true
  ls -lh packets.tsv
  python3 scripts/avq_analyze.py packets packets.tsv \
    --report PACKETS-REPORT.md --env-out packets.env
  rm -f packets.tsv
}

extract_audio_cur() {
  log "extracting current audio to raw s16le ..."
  ffmpeg -hide_banner -loglevel warning -y -i film-cur.mkv -map 0:a:0 \
    -c:a pcm_s16le -f s16le audio-cur.rawdata
  ls -lh audio-cur.rawdata
}

cadence() {
  log "sampled cadence clips (mpdecimate duplicates + vfrdet) ..."
  : > cadence.txt
  : > cadence-raw.txt
  local T kept vfr
  for T in 5 2100 4240 6300 8360; do
    kept=$(ffmpeg -hide_banner -ss "$T" -i film-cur.mkv -t 120 \
      -vf mpdecimate -an -f null - 2>&1 | tr '\r' '\n' \
      | grep -oE "frame=[[:space:]]*[0-9]+" | tail -1 | grep -oE "[0-9]+")
    vfr=$(ffmpeg -hide_banner -ss "$T" -i film-cur.mkv -t 120 \
      -vf vfrdet -an -f null - 2>&1 | grep -iE "VFR:" | tail -1 || true)
    echo "clip t=${T}s kept=${kept:-?} vfrdet=${vfr:-?}" | tee -a cadence.txt
    echo "--- clip t=${T}s vfrdet: ${vfr:-?}" >> cadence-raw.txt
  done
  cat cadence.txt
}

avsync() {
  log "measuring audio-vs-video lag (flash/onset correlation) ..."
  # shellcheck disable=SC1091
  set -a; . ./audio-info.env; set +a
  python3 scripts/avq_analyze.py avsync audio-cur.rawdata film-cur.mkv \
    --sample-rate "$AUDIO_SR" --channels "$AUDIO_CHANNELS" \
    --report AVSYNC-REPORT.md --env-out avsync.env
}

probe_old() {
  log "probing old film (pre-loudnorm) stream start offsets ..."
  "$SKILL_DIR/scripts/probe.sh" -j film-old.mkv > old-probe.json
  "$SKILL_DIR/scripts/probe.sh" film-old.mkv > old-probe-summary.txt 2>/dev/null || true
  cat old-probe-summary.txt 2>/dev/null || true
}

extract_audio_old() {
  log "extracting old (pre-loudnorm) audio to raw s16le ..."
  ffmpeg -hide_banner -loglevel warning -y -i film-old.mkv -map 0:a:0 \
    -c:a pcm_s16le -f s16le audio-old.rawdata
  ls -lh audio-old.rawdata
  rm -f film-old.mkv film-cur.mkv
  log "source films deleted (audio extracted)"
}

audiolag() {
  log "measuring old-vs-new audio lag ..."
  # shellcheck disable=SC1091
  set -a; . ./audio-info.env; set +a
  python3 scripts/avq_analyze.py audiolag audio-old.rawdata audio-cur.rawdata \
    --sample-rate "$AUDIO_SR" --channels "$AUDIO_CHANNELS" \
    --report AUDIOLAG-REPORT.md --env-out audiolag.env
  rm -f audio-old.rawdata audio-cur.rawdata
}

assemble_analyze() {
  python3 - <<'PY'
import json, os, re
def read(p):
    try:
        return open(p, encoding="utf-8").read()
    except Exception:
        return f"(missing {p})"
def envget(path, key, default=""):
    try:
        for line in open(path):
            if line.startswith(key + "="):
                return line.strip().split("=", 1)[1]
    except Exception:
        pass
    return default

old_start_diff_ms = None
try:
    _old = json.load(open("old-probe.json"))
    _ov = next(s for s in _old["streams"] if s["codec_type"] == "video")
    _oa = next(s for s in _old["streams"] if s["codec_type"] == "audio")
    old_start_diff_ms = (float(_oa.get("start_time", 0) or 0)
                         - float(_ov.get("start_time", 0) or 0)) * 1000.0
except Exception:
    pass

probe = json.load(open("cur-probe.json"))
streams = probe["streams"]
def st(kind):
    return next((s for s in streams if s.get("codec_type") == kind), {})
v, a = st("video"), st("audio")
v_start = float(v.get("start_time", 0) or 0)
a_start = float(a.get("start_time", 0) or 0)
start_diff_ms = (a_start - v_start) * 1000.0

fps = float(envget("packets.env", "IMPLIED_FPS", "60") or 60)
cad_lines = []
try:
    for line in open("cadence.txt"):
        m = re.search(r"t=(\d+)s kept=(\S+)", line)
        if m:
            kept = m.group(2)
            exp = int(round(120 * fps))
            if kept.isdigit():
                dup = 100.0 * (1.0 - int(kept) / exp) if exp else 0.0
                cad_lines.append(
                    f"- clip @{m.group(1)}s: kept {kept}/{exp} frames "
                    f"(~{dup:.1f}% dropped by mpdecimate as near-duplicates)")
            else:
                cad_lines.append(f"- clip @{m.group(1)}s: kept={kept} (unparsed)")
except Exception:
    cad_lines = ["(cadence missing)"]

out = [
    "# A/V quality analysis (frame lag / cadence / AV sync)",
    "",
    "## Container stream timing (current film)",
    "",
    f"- video: codec={v.get('codec_name')} start_time={v.get('start_time')} "
    f"duration={v.get('duration')} avg_frame_rate={v.get('avg_frame_rate')} "
    f"r_frame_rate={v.get('r_frame_rate')}",
    f"- audio: codec={a.get('codec_name')} channels={a.get('channels')} "
    f"sample_rate={a.get('sample_rate')} start_time={a.get('start_time')} "
    f"duration={a.get('duration')}",
    f"- audio_start - video_start: **{start_diff_ms:+.1f} ms** "
    f"(positive = audio stream starts later in the container)",
    f"- old (pre-loudnorm) film audio_start - video_start: "
    f"**{old_start_diff_ms:+.1f} ms**" if old_start_diff_ms is not None
    else "- old (pre-loudnorm) film start offsets: (not probed)",
    "",
    read("PACKETS-REPORT.md").strip(),
    "",
    "## Cadence clips (120 s each; mpdecimate + vfrdet)",
    "",
    *cad_lines,
    "",
    "vfrdet raw lines:",
    "",
    "```",
    read("cadence-raw.txt").strip(),
    "```",
    "",
    read("AVSYNC-REPORT.md").strip(),
    "",
    read("AUDIOLAG-REPORT.md").strip(),
    "",
]
open("AVQ-REPORT.md", "w", encoding="utf-8").write("\n".join(out))
with open("avq.env", "w") as f:
    f.write(f"STREAM_START_DIFF_MS={start_diff_ms:.1f}\n")
    if old_start_diff_ms is not None:
        f.write(f"OLD_STREAM_START_DIFF_MS={old_start_diff_ms:.1f}\n")
    for p in ("packets.env", "avsync.env", "audiolag.env"):
        try:
            f.write(open(p).read())
        except Exception:
            pass
print(open("AVQ-REPORT.md", encoding="utf-8").read())
print("===== avq.env =====")
print(open("avq.env").read())
PY
}

apply() {
  local shift_ms="${AV_AUDIO_SHIFT_MS:-0}"
  local sec
  sec=$(python3 -c "print(f'{int($shift_ms)/1000.0:.6f}')")
  log "remuxing with audio timestamp shift ${shift_ms} ms (itsoffset ${sec}s, stream copy) ..."
  ffmpeg -hide_banner -loglevel warning -y \
    -i film-cur.mkv -itsoffset "$sec" -i film-cur.mkv \
    -map 0:v:0 -map 1:a:0 -map 0:s:0 \
    -c copy -cues_to_front yes "$FILM_NAME"
  ls -lh "$FILM_NAME"
  echo "AV_AUDIO_SHIFT_MS=$shift_ms" > apply-params.env
  echo "ITSOFFSET_SEC=$sec" >> apply-params.env
  cat apply-params.env
}

verify_final() {
  log "verifying fixed film (probe, start offsets, stream hashes, decode) ..."
  "$SKILL_DIR/scripts/probe.sh" -j "$FILM_NAME" > final-probe.json
  "$SKILL_DIR/scripts/probe.sh" "$FILM_NAME" > final-probe-summary.txt 2>/dev/null || true
  cat final-probe-summary.txt 2>/dev/null || true
  python3 - <<'PY'
import json, sys
def streams(p):
    d = json.load(open(p))
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    a = next(s for s in d["streams"] if s["codec_type"] == "audio")
    return float(v.get("start_time", 0) or 0), float(a.get("start_time", 0) or 0), \
        float(d["format"]["duration"])
vb, ab, db = streams("cur-probe.json")
va, aa, da = streams("final-probe.json")
print(f"before: v_start={vb:.3f} a_start={ab:.3f} diff={(ab-vb)*1000:+.1f}ms dur={db:.3f}")
print(f"after : v_start={va:.3f} a_start={aa:.3f} diff={(aa-va)*1000:+.1f}ms dur={da:.3f}")
if abs(db - da) > 0.5:
    print("ERROR: duration mismatch > 0.5s", file=sys.stderr); sys.exit(1)
print("start-offset + duration check done")
PY
  log "packet payload hashes (must be identical per stream) ..."
  local kind h_in h_out
  for kind in "0:v:0" "0:a:0" "0:s:0"; do
    h_in=$(ffmpeg -hide_banner -loglevel info -i film-cur.mkv -map "$kind" -c copy -f md5 - 2>&1 | grep -oE "MD5=[0-9a-f]+" | tail -1)
    h_out=$(ffmpeg -hide_banner -loglevel info -i "$FILM_NAME" -map "$kind" -c copy -f md5 - 2>&1 | grep -oE "MD5=[0-9a-f]+" | tail -1)
    echo "stream $kind in=$h_in out=$h_out"
    [ -n "$h_in" ] && [ "$h_in" = "$h_out" ] || { echo "ERROR: stream $kind payload changed" >&2; return 1; }
  done
  local dur mid endpos
  dur=$(python3 -c "import json; print(float(json.load(open('final-probe.json'))['format']['duration']))")
  mid=$(python3 -c "print(max(0.0, $dur/2 - 5))")
  endpos=$(python3 -c "print(max(0.0, $dur - 30))")
  for pos in 0 "$mid" "$endpos"; do
    log "decode check at ${pos}s ..."
    ffmpeg -hide_banner -loglevel error -y -ss "$pos" -i "$FILM_NAME" -t 10 \
      -map 0:v:0 -map 0:a:0 -f null -
  done
  echo "VERIFY_OK"
}

assemble_report() {
  {
    echo "# AV1 film with corrected A/V sync"
    echo ""
    echo "## Fix applied"
    echo ""
    cat apply-params.env 2>/dev/null || echo "(params missing)"
    echo ""
    echo "## Measurement of the source film"
    echo ""
    cat AVQ-REPORT.md 2>/dev/null || echo "(AVQ report missing)"
  } > AVQ-FIX-REPORT.md
  cat AVQ-FIX-REPORT.md
}

publish() {
  local tag="$1"
  sha256sum "$FILM_NAME" > sha256.txt
  rm -f film-cur.mkv
  local assets=()
  local size
  size=$(stat -c%s "$FILM_NAME")
  log "publishing $FILM_NAME ($size bytes) to release $tag ..."
  if [ "$size" -le 1992294400 ]; then
    assets=("$FILM_NAME" sha256.txt AVQ-FIX-REPORT.md)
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
    } >> AVQ-FIX-REPORT.md
    assets=("${FILM_NAME}.part"* sha256.txt sha256-parts.txt AVQ-FIX-REPORT.md)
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
      --title "Avengers.Doomsday.2026 AV1 - synced subtitle, enhanced audio, AV-sync corrected" \
      --notes-file AVQ-FIX-REPORT.md > gh-publish.log 2>&1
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
    download-current) shift; download_current "$@" ;;
    download-old) shift; download_old "$@" ;;
    probe-current) shift; probe_current "$@" ;;
    packets) shift; packets "$@" ;;
    extract-audio-cur) shift; extract_audio_cur "$@" ;;
    cadence) shift; cadence "$@" ;;
    avsync) shift; avsync "$@" ;;
    probe-old) shift; probe_old "$@" ;;
    extract-audio-old) shift; extract_audio_old "$@" ;;
    audiolag) shift; audiolag "$@" ;;
    assemble-analyze) shift; assemble_analyze "$@" ;;
    apply) shift; apply "$@" ;;
    verify-final) shift; verify_final "$@" ;;
    assemble-report) shift; assemble_report "$@" ;;
    publish) shift; publish "$@" ;;
    *) echo "usage: avq-fix.sh <install-tools|download-current|download-old|probe-current|packets|extract-audio-cur|cadence|avsync|extract-audio-old|audiolag|assemble-analyze|apply|verify-final|assemble-report|publish> [args]" >&2; exit 2 ;;
  esac
}

main "$@"
