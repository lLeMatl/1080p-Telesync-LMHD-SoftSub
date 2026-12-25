#!/usr/bin/env bash
# Audio enhancement pipeline for the subtitle-fixed AV1 film
# (release av1-subsfix-51757466053).
#
#  analyze: probe the audio stream, measure loudness (ffmpeg loudnorm
#           first pass + volumedetect) and PCM statistics (clipping, DC,
#           noise floor, hiss/rumble in quiet passages) -> AUDIO-REPORT.
#  apply:   measured, conservative processing chain (optional gentle
#           high-pass / noise reduction, then two-pass-style loudnorm to
#           the target loudness with true-peak ceiling, sample rate and
#           channel layout preserved), remux with video/subtitle copied,
#           verify (loudness re-measure, subtitle hash, decode), publish.
set -eEuo pipefail
trap 'echo "::error::audio-fix failed rc=$? line=$LINENO cmd=$BASH_COMMAND"' ERR

REPO_SLUG="${GITHUB_REPOSITORY:-lLeMatl/1080p-Telesync-LMHD-SoftSub}"
SRC_TAG="av1-subsfix-51757466053"
FILM_NAME="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"
SKILL_DIR="/tmp/ffmpeg-video-editor"

log() { echo "[audio-fix] $*"; }

install_tools() {
  log "installing ffmpeg + python libs + skill ..."
  sudo apt-get update -qq
  sudo apt-get install -y -qq ffmpeg curl jq ca-certificates >/dev/null
  hash -r
  pip3 install --break-system-packages -q numpy
  rm -rf "$SKILL_DIR"
  git clone --depth 1 -q https://github.com/bryanwhl/ffmpeg-video-editor.git "$SKILL_DIR"
  chmod +x "$SKILL_DIR"/scripts/*.sh
  ffmpeg -version | head -1
  python3 -c "import numpy; print('numpy', numpy.__version__)"
  df -h . | tail -1
}

download_film() {
  log "downloading subtitle-fixed AV1 film parts from release $SRC_TAG ..."
  local i
  for i in 000 001 002; do
    local asset="${FILM_NAME}.part${i}"
    local url="https://github.com/${REPO_SLUG}/releases/download/${SRC_TAG}/${asset}"
    log "  $asset"
    curl -fL --retry 5 --retry-delay 5 -o "$asset" "$url"
  done
  curl -fL --retry 3 -o sha256-src.txt \
    "https://github.com/${REPO_SLUG}/releases/download/${SRC_TAG}/sha256.txt"
  cat "${FILM_NAME}.part000" "${FILM_NAME}.part001" "${FILM_NAME}.part002" > film-in.mkv
  rm -f "${FILM_NAME}.part"*
  ls -lh film-in.mkv
  local expected got
  expected=$(awk '{print $1}' sha256-src.txt | head -1)
  got=$(sha256sum film-in.mkv | cut -d' ' -f1)
  echo "expected: $expected"
  echo "actual  : $got"
  [ "$got" = "$expected" ] || { echo "ERROR: film SHA256 mismatch" >&2; return 1; }
}

probe() {
  log "probing film with skill probe.sh ..."
  "$SKILL_DIR/scripts/probe.sh" -j film-in.mkv > film-probe.json
  "$SKILL_DIR/scripts/probe.sh" film-in.mkv > film-probe-summary.txt 2>/dev/null || true
  cat film-probe-summary.txt 2>/dev/null || true
  python3 - <<'PY' > audio-info.env
import json
d = json.load(open("film-probe.json"))
s = next((x for x in d["streams"] if x.get("codec_type") == "audio"), {})
def w(k, v):
    print(f"{k}={v}")
w("AUDIO_CODEC", s.get("codec_name", "unknown"))
w("AUDIO_CHANNELS", s.get("channels", 0))
w("AUDIO_SR", s.get("sample_rate", 0))
w("AUDIO_BITRATE", s.get("bit_rate", 0))
w("AUDIO_LAYOUT", s.get("channel_layout", "unknown"))
w("AUDIO_PROFILE", str(s.get("profile", "")).replace(" ", "_"))
PY
  cat audio-info.env
}

analyze() {
  log "loudnorm first-pass measurement ..."
  ffmpeg -hide_banner -i film-in.mkv -map 0:a:0 \
    -af loudnorm=print_format=json -f null - 2> loudnorm-pass.log || true
  python3 - <<'PY'
import json, re
log = open("loudnorm-pass.log", encoding="utf-8", errors="replace").read()
blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", log, re.S)
data = json.loads(blocks[-1]) if blocks else {}
json.dump(data, open("loudnorm.json", "w"), indent=2)
print("loudnorm pass:", data)
PY
  log "volumedetect ..."
  ffmpeg -hide_banner -i film-in.mkv -map 0:a:0 \
    -af volumedetect -f null - 2>&1 | grep -E "mean_volume|max_volume" \
    > volumedetect.txt || true
  cat volumedetect.txt || true
  log "decoding audio to raw s16le for PCM statistics ..."
  ffmpeg -hide_banner -loglevel warning -y -i film-in.mkv -map 0:a:0 \
    -c:a pcm_s16le -f s16le audio.rawdata
  ls -lh audio.rawdata
  # shellcheck disable=SC1091
  set -a; . ./audio-info.env; set +a
  python3 scripts/audio_analyze.py audio.rawdata \
    --sample-rate "$AUDIO_SR" --channels "$AUDIO_CHANNELS" \
    --report AUDIO-STATS.md --env-out audio-stats.env
  rm -f audio.rawdata
}

assemble_analyze() {
  python3 - <<'PY'
import json
loud = {}
try:
    loud = json.load(open("loudnorm.json"))
except Exception:
    pass
def envget(path, key, default=""):
    try:
        for line in open(path):
            if line.startswith(key + "="):
                return line.strip().split("=", 1)[1]
    except Exception:
        pass
    return default

vol = ""
try:
    vol = open("volumedetect.txt").read().strip()
except Exception:
    pass
stats = ""
try:
    stats = open("AUDIO-STATS.md").read().strip()
except Exception:
    stats = "(missing)"

out = [
    "# Audio analysis",
    "",
    "## Source audio stream",
    "",
    "```",
    open("audio-info.env").read().strip() if __import__("os").path.exists("audio-info.env") else "?",
    "```",
    "",
    "## Loudness (ffmpeg loudnorm first pass)",
    "",
    f"- Integrated loudness: {loud.get('input_i', '?')} LUFS",
    f"- True peak: {loud.get('input_tp', '?')} dBTP",
    f"- Loudness range: {loud.get('input_lra', '?')} LU",
    f"- Threshold: {loud.get('input_thresh', '?')} LUFS",
    f"- Target offset: {loud.get('target_offset', '?')} LU",
    "",
    "volumedetect:",
    "",
    "```",
    vol or "(unavailable)",
    "```",
    "",
    "## PCM statistics",
    "",
    stats,
    "",
]
open("AUDIO-REPORT.md", "w", encoding="utf-8").write("\n".join(out))

with open("audio.env", "w") as f:
    for src, dst in [("audio-info.env", None), ("audio-stats.env", None)]:
        try:
            f.write(open(src).read())
        except Exception:
            pass
    f.write(f"LOUD_INPUT_I={loud.get('input_i', '')}\n")
    f.write(f"LOUD_INPUT_TP={loud.get('input_tp', '')}\n")
    f.write(f"LOUD_INPUT_LRA={loud.get('input_lra', '')}\n")
    f.write(f"LOUD_INPUT_THRESH={loud.get('input_thresh', '')}\n")
    f.write(f"LOUD_TARGET_OFFSET={loud.get('target_offset', '')}\n")
print(open("AUDIO-REPORT.md", encoding="utf-8").read())
print("===== audio.env =====")
print(open("audio.env").read())
PY
}

apply() {
  # target / measured parameters come from workflow env (set from analysis);
  # measured_* fall back to this job's own loudnorm.json when present.
  local tgt_i="${AUDIO_I_TGT:--14}"
  local tgt_tp="${AUDIO_TP_TGT:--1.5}"
  local tgt_lra="${AUDIO_LRA_TGT:-11}"
  local hp="${AUDIO_HP_HZ:-0}"
  local denoise="${AUDIO_DENOISE:-off}"
  local linear="${AUDIO_LINEAR:-true}"
  local meas_i="${AUDIO_MEAS_I:-}" meas_tp="${AUDIO_MEAS_TP:-}" \
        meas_lra="${AUDIO_MEAS_LRA:-}" meas_th="${AUDIO_MEAS_THRESH:-}" \
        meas_off="${AUDIO_MEAS_OFFSET:-}"
  if [ -f loudnorm.json ]; then
    local vals
    vals=$(python3 - <<'PY'
import json
d = json.load(open("loudnorm.json"))
print(d.get("input_i", ""), d.get("input_tp", ""), d.get("input_lra", ""),
      d.get("input_thresh", ""), d.get("target_offset", ""))
PY
    )
    # shellcheck disable=SC2086
    set -- $vals
    [ -n "${1:-}" ] && meas_i="$1"
    [ -n "${2:-}" ] && meas_tp="$2"
    [ -n "${3:-}" ] && meas_lra="$3"
    [ -n "${4:-}" ] && meas_th="$4"
    [ -n "${5:-}" ] && meas_off="$5"
    log "using in-job loudnorm measurements: I=$meas_i TP=$meas_tp LRA=$meas_lra TH=$meas_th OFF=$meas_off"
  fi
  [ -n "$meas_i" ] || { echo "ERROR: loudnorm measured_* parameters missing" >&2; return 1; }

  # shellcheck disable=SC1091
  set -a; . ./audio-info.env; set +a
  local sr="$AUDIO_SR" ch="$AUDIO_CHANNELS"
  # output bitrate: AUDIO_OUT_BITRATE (bps) overrides; otherwise at least the
  # source bitrate with quality floors per channel layout (plain bps number)
  local floor_br=256000
  if [ "$ch" -ge 6 ]; then floor_br=640000; elif [ "$ch" -ge 3 ]; then floor_br=448000; fi
  local abr="${AUDIO_OUT_BITRATE:-}"
  if [ -z "$abr" ]; then
    if [ "${AUDIO_BITRATE:-0}" -gt "$floor_br" ] 2>/dev/null; then
      abr="$AUDIO_BITRATE"
    else
      abr="$floor_br"
    fi
  fi
  log "target I=$tgt_i TP=$tgt_tp LRA=$tgt_lra hp=$hp denoise=$denoise linear=$linear abr=$abr sr=$sr ch=$ch"

  local chain=""
  if [ "$hp" != "0" ] && [ -n "$hp" ]; then
    chain="${chain}highpass=f=${hp},"
  fi
  if [ "$denoise" = "mild" ]; then
    chain="${chain}afftdn=nr=8:nf=-30,"
  fi
  chain="${chain}loudnorm=I=${tgt_i}:TP=${tgt_tp}:LRA=${tgt_lra}:measured_I=${meas_i}:measured_TP=${meas_tp}:measured_LRA=${meas_lra}:measured_thresh=${meas_th}:offset=${meas_off}:linear=${linear},aresample=${sr}"

  log "processing audio and remuxing (video/subtitle stream copy) ..."
  ffmpeg -hide_banner -loglevel warning -y -i film-in.mkv \
    -filter_complex "[0:a:0]${chain}[aout]" \
    -map 0:v:0 -map 0:s:0 -map "[aout]" \
    -c:v copy -c:s copy -c:a aac -b:a "$abr" \
    -cues_to_front yes "$FILM_NAME"
  ls -lh "$FILM_NAME"
  echo "CHAIN=$chain" > apply-params.env
  echo "ABR=$abr" >> apply-params.env
  cat apply-params.env
}

verify_final() {
  log "verifying final film (probe, loudness, subtitle hash, decode) ..."
  "$SKILL_DIR/scripts/probe.sh" -j "$FILM_NAME" > final-probe.json
  "$SKILL_DIR/scripts/probe.sh" "$FILM_NAME" > final-probe-summary.txt 2>/dev/null || true
  cat final-probe-summary.txt 2>/dev/null || true
  # shellcheck disable=SC1091
  set -a; . ./audio-info.env; set +a
  ffmpeg -hide_banner -i "$FILM_NAME" -map 0:a:0 \
    -af loudnorm=print_format=json -f null - 2> loudnorm-out.log || true
  python3 - <<'PY'
import json, os, re, sys
log = open("loudnorm-out.log", encoding="utf-8", errors="replace").read()
blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", log, re.S)
out = json.loads(blocks[-1]) if blocks else {}
json.dump(out, open("loudnorm-out.json", "w"), indent=2)
print("output loudness:", out)
src = json.load(open("film-probe.json"))
fin = json.load(open("final-probe.json"))
sd = float(src["format"]["duration"]); fd = float(fin["format"]["duration"])
print(f"duration in={sd:.3f}s out={fd:.3f}s diff={abs(sd-fd):.3f}s")
if abs(sd - fd) > 0.5:
    print("ERROR: duration mismatch > 0.5s", file=sys.stderr); sys.exit(1)
sa = next(s for s in src["streams"] if s["codec_type"] == "audio")
fa = next(s for s in fin["streams"] if s["codec_type"] == "audio")
print(f"audio in: {sa.get('codec_name')} ch={sa.get('channels')} sr={sa.get('sample_rate')}")
print(f"audio out: {fa.get('codec_name')} ch={fa.get('channels')} sr={fa.get('sample_rate')}")
if str(sa.get("channels")) != str(fa.get("channels")) or \
   str(sa.get("sample_rate")) != str(fa.get("sample_rate")):
    print("ERROR: channel count / sample rate changed", file=sys.stderr); sys.exit(1)
tgt_i = float(os.environ.get("AUDIO_I_TGT", "-14"))
tgt_tp = float(os.environ.get("AUDIO_TP_TGT", "-1.5"))
oi = float(out.get("input_i", "nan")); otp = float(out.get("input_tp", "99"))
print(f"target I={tgt_i} (out {oi}), TP<={tgt_tp} (out {otp})")
if abs(oi - tgt_i) > 1.0:
    print("ERROR: integrated loudness off target by >1 LU", file=sys.stderr); sys.exit(1)
if otp > tgt_tp + 0.3:
    print("ERROR: true peak above ceiling", file=sys.stderr); sys.exit(1)
print("loudness + duration + layout OK")
PY
  log "subtitle stream hash comparison (must be identical) ..."
  local h_in h_out
  h_in=$(ffmpeg -hide_banner -loglevel info -i film-in.mkv -map 0:s:0 -c copy -f md5 - 2>&1 | grep -oE "MD5=[0-9a-f]+" | tail -1)
  h_out=$(ffmpeg -hide_banner -loglevel info -i "$FILM_NAME" -map 0:s:0 -c copy -f md5 - 2>&1 | grep -oE "MD5=[0-9a-f]+" | tail -1)
  echo "subtitle md5 in : $h_in"
  echo "subtitle md5 out: $h_out"
  [ -n "$h_in" ] && [ "$h_in" = "$h_out" ] || { echo "ERROR: subtitle stream changed" >&2; return 1; }
  local dur mid endpos
  dur=$(python3 -c "import json; print(float(json.load(open('final-probe.json'))['format']['duration']))")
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
    echo "# AV1 film with enhanced audio (subtitle already synced/cleaned)"
    echo ""
    echo "## Processing applied"
    echo ""
    cat apply-params.env 2>/dev/null || echo "(params missing)"
    echo ""
    echo "## Loudness before (measured)"
    echo ""
    cat loudnorm.json 2>/dev/null || echo "(missing)"
    echo ""
    echo "## Loudness after (measured on output)"
    echo ""
    cat loudnorm-out.json 2>/dev/null || echo "(missing)"
    echo ""
    echo "## PCM statistics of source audio"
    echo ""
    cat AUDIO-STATS.md 2>/dev/null || echo "(missing)"
  } > AUDIO-FIX-REPORT.md
  cat AUDIO-FIX-REPORT.md
}

publish() {
  local tag="$1"
  sha256sum "$FILM_NAME" > sha256.txt
  rm -f film-in.mkv
  local assets=()
  local size
  size=$(stat -c%s "$FILM_NAME")
  log "publishing $FILM_NAME ($size bytes) to release $tag ..."
  if [ "$size" -le 1992294400 ]; then
    assets=("$FILM_NAME" sha256.txt AUDIO-FIX-REPORT.md)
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
    } >> AUDIO-FIX-REPORT.md
    assets=("${FILM_NAME}.part"* sha256.txt sha256-parts.txt AUDIO-FIX-REPORT.md)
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
      --title "Avengers.Doomsday.2026 AV1 - synced subtitle + enhanced audio" \
      --notes-file AUDIO-FIX-REPORT.md > gh-publish.log 2>&1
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
    probe) shift; probe "$@" ;;
    analyze) shift; analyze "$@" ;;
    assemble-analyze) shift; assemble_analyze "$@" ;;
    apply) shift; apply "$@" ;;
    verify-final) shift; verify_final "$@" ;;
    assemble-report) shift; assemble_report "$@" ;;
    publish) shift; publish "$@" ;;
    *) echo "usage: audio-fix.sh <install-tools|download-film|probe|analyze|assemble-analyze|apply|verify-final|assemble-report|publish> [args]" >&2; exit 2 ;;
  esac
}

main "$@"
