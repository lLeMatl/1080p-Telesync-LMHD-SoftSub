#!/usr/bin/env bash
# Size-reduction test: can we encode smaller than the current AV1 master
# (SVT-AV1 preset 4, CRF 15, VMAF ~97) without perceptual quality loss?
#
# On a hard 60 s action segment taken from the ORIGINAL HEVC source,
# encode candidates:
#   C0  preset4 CRF15                      (replica of current master)
#   C2  preset3 CRF15 + film-grain synthesis
#   C3  preset3 CRF18 + film-grain synthesis
# then measure VMAF of every candidate against the source segment.
# Report (issue) = size + VMAF table. Changes nothing in the releases.
set -eEuo pipefail
trap 'echo "::error::size-test failed rc=$? line=$LINENO cmd=$BASH_COMMAND"' ERR

REPO_SLUG="${GITHUB_REPOSITORY:-lLeMatl/1080p-Telesync-LMHD-SoftSub}"
SRC_TAG="dl-20261224231058-51682978778"
SRC_NAME="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv"
SEG_START="${SEG_START:-5580}"
SEG_DUR="${SEG_DUR:-60}"
GRAIN_PARAMS="film-grain=25:film-grain-denoise=1"
VMAF_MODEL="${VMAF_MODEL:-$PWD/vmaf-repo/model/vmaf_v0.6.1.json}"
FFMPEG_BIN="${FFMPEG_BIN:-ffmpeg}"
VMAF_FFMPEG="${VMAF_FFMPEG:-$FFMPEG_BIN}"

log() { echo "[size-test] $*"; }

install_tools() {
  log "installing ffmpeg + vmaf model ..."
  sudo apt-get update -qq
  sudo apt-get install -y -qq ffmpeg curl jq ca-certificates git >/dev/null
  hash -r
  # NOTE: `ffmpeg -h filter=libvmaf` exits 0 even when the filter is missing,
  # so detect by output text. Ubuntu's ffmpeg build has no libvmaf; use the
  # static imageio-ffmpeg binary for VMAF only (encodes stay on apt ffmpeg).
  local have_vmaf=0
  if ffmpeg -hide_banner -h filter=libvmaf 2>&1 | grep -q "Calculate the VMAF"; then
    have_vmaf=1
  fi
  if [ "$have_vmaf" -eq 1 ]; then
    echo "libvmaf available in apt ffmpeg"
    echo "VMAF_FFMPEG=ffmpeg" >> "${GITHUB_ENV:-/dev/null}"
    export VMAF_FFMPEG=ffmpeg
  else
    log "libvmaf missing in apt ffmpeg; installing static ffmpeg for VMAF only"
    pip3 install --break-system-packages -q imageio-ffmpeg
    local ffbin
    ffbin=$(python3 -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())")
    echo "VMAF_FFMPEG=$ffbin" >> "${GITHUB_ENV:-/dev/null}"
    export VMAF_FFMPEG="$ffbin"
  fi
  echo "effective FFMPEG_BIN=${FFMPEG_BIN} VMAF_FFMPEG=${VMAF_FFMPEG}"
  ffmpeg -hide_banner -version | head -1
  "$VMAF_FFMPEG" -hide_banner -h filter=libvmaf 2>&1 | head -2 || true
  rm -rf vmaf-repo
  git clone --depth 1 -q https://github.com/Netflix/vmaf.git vmaf-repo
  ls -lh "$VMAF_MODEL"
  df -h . | tail -1
}

download_source() {
  log "downloading original HEVC source parts of release $SRC_TAG ..."
  local i
  for i in 000 001 002 003 004; do
    local asset="${SRC_NAME}.part${i}"
    local url="https://github.com/${REPO_SLUG}/releases/download/${SRC_TAG}/${asset}"
    log "  $asset"
    curl -fL --retry 5 --retry-delay 5 -o "$asset" "$url"
  done
  curl -fL --retry 3 -o sha256-src.txt \
    "https://github.com/${REPO_SLUG}/releases/download/${SRC_TAG}/sha256.txt" || true
  cat "${SRC_NAME}.part"* > source.mkv
  rm -f "${SRC_NAME}.part"*
  ls -lh source.mkv
  sha256sum source.mkv
  if [ -f sha256-src.txt ]; then
    local expected
    expected=$(awk -v n="$SRC_NAME" '$2==n || $2=="*"n {print $1; exit}' sha256-src.txt)
    if [ -n "$expected" ]; then
      local got
      got=$(sha256sum source.mkv | cut -d' ' -f1)
      echo "expected: $expected"
      echo "actual  : $got"
      [ "$got" = "$expected" ] || { echo "ERROR: source SHA256 mismatch" >&2; return 1; }
    else
      log "no full-file hash line for $SRC_NAME in sha256.txt (continuing)"
      cat sha256-src.txt
    fi
  fi
}

grain_probe() {
  log "probing svtav1-params film grain acceptance (tiny encode) ..."
  : > grain-probe.txt
  local rc=0
  "$FFMPEG_BIN" -hide_banner -loglevel info -y \
    -f lavfi -i testsrc2=size=320x180:rate=30:duration=3 \
    -c:v libsvtav1 -preset 6 -crf 30 \
    -svtav1-params "$GRAIN_PARAMS" -f null - > grain-probe.log 2>&1 || rc=$?
  echo "grain probe rc=$rc" | tee -a grain-probe.txt
  grep -iE "Svt\[info\]: SVT \[version\]|error|unknown|invalid" grain-probe.log | head -5 | tee -a grain-probe.txt || true
  if [ "$rc" -eq 0 ]; then
    echo "GRAIN_PARAMS_ACCEPTED=yes" >> grain-probe.txt
  else
    echo "GRAIN_PARAMS_ACCEPTED=no" >> grain-probe.txt
  fi
  cat grain-probe.txt
}

restore_candidates() {
  local prev="${PREV_SIZE_RUN:-51791638646}"
  log "restoring candidate clips from run $prev artifact (if available) ..."
  gh run download "$prev" -n size-test -p "cand-C*.mkv" -D . || log "restore failed (will re-encode)"
  ls -lh cand-C*.mkv 2>/dev/null || true
}

encode_one() {
  local name="$1" preset="$2" crf="$3" grain="$4"
  local out="cand-${name}.mkv"
  if [ -s "$out" ]; then
    local rsize
    rsize=$(stat -c%s "$out")
    log "$name restored clip present ($rsize bytes) - skipping encode"
    printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$name" "$preset" "$crf" "$grain" "$rsize" "0" "0" >> results.tsv
    return 0
  fi
  local params=()
  if [ "$grain" = "1" ]; then
    params=(-svtav1-params "$GRAIN_PARAMS")
  fi
  local out="cand-${name}.mkv"
  log "encoding $name: preset=$preset crf=$crf grain=$grain (segment ${SEG_START}s +${SEG_DUR}s) ..."
  local t0 t1 rc=0
  t0=$(date +%s)
  "$FFMPEG_BIN" -hide_banner -loglevel error -y \
    -ss "$SEG_START" -i source.mkv -t "$SEG_DUR" \
    -map 0:v:0 -an -c:v libsvtav1 -preset "$preset" -crf "$crf" \
    "${params[@]+"${params[@]}"}" "$out" || rc=$?
  t1=$(date +%s)
  local secs=$((t1 - t0))
  local size=0
  [ -f "$out" ] && size=$(stat -c%s "$out")
  log "$name done rc=$rc size=$size bytes in ${secs}s"
  printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$name" "$preset" "$crf" "$grain" "$size" "$secs" "$rc" >> results.tsv
  [ "$rc" -eq 0 ] && [ "$size" -gt 0 ]
}

vmaf_model_arg() {
  # ffmpeg's libvmaf option changed from model_path= (<=7.x) to
  # model=path=... (>=8). Detect from the filter help once.
  if [ -f vmaf-opt.env ]; then
    # shellcheck disable=SC1091
    . ./vmaf-opt.env
  fi
  if [ -z "${VMAF_MODEL_ARG:-}" ]; then
    local help_out
    help_out=$("$VMAF_FFMPEG" -hide_banner -h filter=libvmaf 2>&1 || true)
    if echo "$help_out" | grep -q "model_path"; then
      VMAF_MODEL_ARG="model_path=${VMAF_MODEL}"
    else
      VMAF_MODEL_ARG="model=path=${VMAF_MODEL}"
    fi
    echo "VMAF_MODEL_ARG=$VMAF_MODEL_ARG" > vmaf-opt.env
  fi
  echo "$VMAF_MODEL_ARG"
}

vmaf_probe() {
  log "probing libvmaf filter with the model file (2 s synthetic) ..."
  : > vmaf-probe.txt
  local marg rc=0
  marg=$(vmaf_model_arg)
  echo "model arg: $marg" | tee -a vmaf-probe.txt
  "$VMAF_FFMPEG" -hide_banner -loglevel info -y \
    -f lavfi -i testsrc2=size=320x180:rate=30:duration=2 \
    -f lavfi -i testsrc2=size=320x180:rate=30:duration=2 \
    -filter_complex "[0:v][1:v]libvmaf=${marg}:log_path=vmaf-probe.json:log_fmt=json" \
    -f null - > vmaf-probe.log 2>&1 || rc=$?
  echo "vmaf probe rc=$rc model=$VMAF_MODEL ffmpeg=$VMAF_FFMPEG" | tee -a vmaf-probe.txt
  if [ "$rc" -eq 0 ] && [ -f vmaf-probe.json ]; then
    echo "LIBVMAF_OK=yes" >> vmaf-probe.txt
  else
    echo "LIBVMAF_OK=no" >> vmaf-probe.txt
    grep -iE "error|fail|invalid|no such|unable" vmaf-probe.log | head -5 >> vmaf-probe.txt || true
  fi
  cat vmaf-probe.txt
}

vmaf_one() {
  local name="$1"
  local enc="cand-${name}.mkv"
  [ -f "$enc" ] || { log "vmaf $name: encoded file missing, skipping"; return 0; }
  log "vmaf $name vs source segment ..."
  local lim=$((SEG_DUR + 5)) marg
  marg=$(vmaf_model_arg)
  "$VMAF_FFMPEG" -hide_banner -loglevel info -y \
    -t "$lim" -i "$enc" \
    -ss "$SEG_START" -t "$lim" -i source.mkv \
    -filter_complex "[0:v]format=yuv420p10le[a];[1:v]format=yuv420p10le[b];[a][b]libvmaf=${marg}:log_path=vmaf-${name}.json:log_fmt=json" \
    -f null - 2> "vmaf-${name}.stderr" || true
  if [ -f "vmaf-${name}.json" ]; then
    python3 -c "
import json,sys
d=json.load(open('vmaf-${name}.json'))
m=d.get('pooled_metrics',{}).get('vmaf',{})
print(f\"$name VMAF mean={m.get('mean')} min={m.get('min')} harmonic_mean={m.get('harmonic_mean')}\")
"
  else
    log "vmaf $name FAILED (see vmaf-${name}.stderr)"
    tail -n 5 "vmaf-${name}.stderr" || true
  fi
}

assemble_report() {
  python3 - <<'PY'
import json, os
seg_start = os.environ.get("SEG_START", "5580")
seg_dur = float(os.environ.get("SEG_DUR", "60"))
def vmaf(name):
    p = f"vmaf-{name}.json"
    if not os.path.exists(p):
        return None, None, None
    m = json.load(open(p)).get("pooled_metrics", {}).get("vmaf", {})
    return m.get("mean"), m.get("min"), m.get("harmonic_mean")
rows = []
base = None
try:
    lines = open("results.tsv").read().strip().splitlines()
except Exception:
    lines = []
for ln in lines:
    f = ln.split("\t")
    if len(f) < 7:
        continue
    name, preset, crf, grain, size, secs, rc = f
    size = int(size); secs = int(secs)
    kbps = size * 8 / seg_dur / 1000.0 if size else 0
    vm, vmin, vhm = vmaf(name)
    rows.append((name, preset, crf, grain, size, secs, kbps, vm, vmin, vhm))
    if name == "C0" and size:
        base = size
probe = ""
try:
    probe = open("grain-probe.txt").read().strip()
except Exception:
    pass
vprobe = ""
try:
    vprobe = open("vmaf-probe.txt").read().strip()
except Exception:
    pass
verr = ""
if not os.path.exists("vmaf-C0.json"):
    try:
        tail = open("vmaf-C0.stderr").read().strip().splitlines()[-5:]
        verr = "\n".join(tail)
    except Exception:
        pass
out = [
    "# Size-reduction test: smaller encode at equal quality?",
    "",
    f"Segment: {seg_dur:.0f}s hard action clip from the original HEVC source "
    f"starting at {seg_start}s (video-only encodes). Quality = VMAF (mean) vs "
    "the source segment. Current master = SVT-AV1 preset 4 / CRF 15 "
    "(full-film VMAF 97.01).",
    "",
    "## Film-grain probe",
    "",
    "```",
    probe,
    "```",
    "",
    "## libvmaf probe",
    "",
    "```",
    vprobe,
    "```",
    "",
    "## Results",
    "",
    "| cand | preset | CRF | grain | size (MB) | bitrate (kbit/s) | vs C0 | VMAF mean | VMAF min | enc time |",
    "|---|---|---|---|---|---|---|---|---|---|",
]
for (name, preset, crf, grain, size, secs, kbps, vm, vmin, vhm) in rows:
    vs = f"{100.0*size/base:.1f}%" if base else "-"
    vms = f"{vm:.2f}" if vm else "-"
    vns = f"{vmin:.2f}" if vmin else "-"
    secs_s = f"{secs}s" if secs > 0 else "restored"
    out.append(
        f"| {name} | {preset} | {crf} | {'yes' if grain=='1' else 'no'} | "
        f"{size/1e6:.2f} | {kbps:.0f} | {vs} | {vms} | {vns} | {secs_s} |")
out += [
    "",
    "## Reading the table",
    "",
    "- C0 replicates the current master's recipe (preset 4 / CRF 15) on this segment.",
    "- A candidate 'wins' if it is smaller than C0 at equal-or-better VMAF mean.",
    "- Film-grain candidates (C2/C3) denoise before encoding and let the decoder "
    "re-synthesize grain: large bitrate savings with similar perceived quality.",
    "",
]
if verr:
    out += ["## VMAF failure diagnostic (vmaf-C0.stderr tail)", "", "```", verr, "```", ""]
txt = "\n".join(out)
open("SIZE-TEST-REPORT.md", "w", encoding="utf-8").write(txt)
print(txt)
PY
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    install-tools) shift; install_tools "$@" ;;
    download-source) shift; download_source "$@" ;;
    grain-probe) shift; grain_probe "$@" ;;
    vmaf-probe) shift; vmaf_probe "$@" ;;
    restore-candidates) shift; restore_candidates "$@" ;;
    encode-one) shift; encode_one "$@" ;;
    vmaf-one) shift; vmaf_one "$@" ;;
    assemble-report) shift; assemble_report "$@" ;;
    *) echo "usage: size-test.sh <install-tools|download-source|grain-probe|vmaf-probe|encode-one NAME PRESET CRF GRAIN|vmaf-one NAME|assemble-report>" >&2; exit 2 ;;
  esac
}

main "$@"
