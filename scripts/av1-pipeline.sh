#!/usr/bin/env bash
# AV1 compression pipeline helpers.
#
# Used by .github/workflows/compress-av1.yml. The heavy lifting is done by:
#   * FFmpeg Video Editor Skill  https://github.com/bryanwhl/ffmpeg-video-editor
#     (scripts/probe.sh for probing, scripts/concat.sh for concat)
#   * ab-av1                     https://github.com/alexheretic/ab-av1
#     (crf-search = interpolated binary search on samples scored with VMAF88;
#      encode = ffmpeg + libsvtav1 with the CRF ab-av1 found)
#
# Quality policy ("no perceptible loss, smallest possible size"):
#   * ab-av1 crf-search with --thorough, targeting VMAF 97 first, then
#     96 / 95 as fallbacks. VMAF >= 95 is the widely used transparency
#     threshold; 97 is stricter (larger file, closer to the source).
#   * SVT-AV1 preset 4 (slow, high compression efficiency) for the real encode.
#   * Resolution, frame rate and colour are never changed. No denoise, no crop.
#   * Audio and subtitle streams are stream-copied bit-for-bit (zero loss).

set -eEuo pipefail

# Surface the exact failing command as a GitHub Actions annotation
# (visible via the check-runs API even when raw logs are inaccessible).
trap 'echo "::error::av1-pipeline failed rc=$? line=$LINENO cmd=$BASH_COMMAND"' ERR

SOURCE_URL="https://dasan.ir/account/direct_download/15861913/7ccda97c70a0fd7b85b37b061a702c6105a84387720699546256df682fe18582/Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv"
SOURCE_NAME="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv"
FINAL_NAME="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
SKILL_DIR="/tmp/ffmpeg-video-editor"
AB_AV1_VERSION_PINNED="v0.12.0"
REPO_SLUG="${GITHUB_REPOSITORY:-lLeMatl/1080p-Telesync-LMHD-SoftSub}"

log() { echo "[av1-pipeline] $*"; }

# ---------------------------------------------------------------- tools ---
install_tools() {
  log "installing ffmpeg / aria2 / zstd / jq ..."
  sudo apt-get update -qq
  sudo apt-get install -y -qq ffmpeg aria2 zstd jq file ca-certificates >/dev/null
  hash -r
  if ! ffmpeg -hide_banner -encoders 2>/dev/null | grep -q libsvtav1 \
     || ! ffmpeg -hide_banner -filters 2>/dev/null | grep -q libvmaf; then
    log "apt ffmpeg lacks libsvtav1/libvmaf, installing BtbN static ffmpeg (gpl) ..."
    local tarball="/tmp/ffmpeg-btbn.tar.xz"
    curl -fsSL --retry 3 -o "$tarball" \
      "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/latest/ffmpeg-n9.1-latest-linux64-gpl-9.1.tar.xz" \
      || curl -fsSL --retry 3 -o "$tarball" \
      "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz"
    rm -rf /tmp/ffmpeg-btbn && mkdir -p /tmp/ffmpeg-btbn
    tar -xJf "$tarball" -C /tmp/ffmpeg-btbn --strip-components=1
    sudo install -m755 /tmp/ffmpeg-btbn/bin/ffmpeg /tmp/ffmpeg-btbn/bin/ffprobe /usr/local/bin/
    hash -r
  fi

  log "installing ab-av1 ..."
  install_ab_av1

  log "cloning FFmpeg Video Editor Skill ..."
  rm -rf "$SKILL_DIR"
  git clone --depth 1 -q https://github.com/bryanwhl/ffmpeg-video-editor.git "$SKILL_DIR"
  chmod +x "$SKILL_DIR"/scripts/*.sh

  {
    echo "ffmpeg: $(ffmpeg -version 2>/dev/null | head -1)"
    echo "ffprobe: $(ffprobe -version 2>/dev/null | head -1)"
    echo "ab-av1: $(ab-av1 --version 2>/dev/null | head -1)"
    echo "svt-av1 (ffmpeg): $(ffmpeg -hide_banner -h encoder=libsvtav1 2>/dev/null | grep -i -m1 version || true)"
    echo "ffmpeg-video-editor skill commit: $(git -C "$SKILL_DIR" rev-parse HEAD)"
    echo "ab-av1-crf-search preset: ${PRESET:-4}"
  } | tee /tmp/tool-versions.txt
  ffmpeg -hide_banner -encoders 2>/dev/null | grep -E "libsvtav1|libopus"
  ffmpeg -hide_banner -filters 2>/dev/null | grep -m1 libvmaf || true
  df -h . | tail -1
}

install_ab_av1() {
  local tag="${AB_AV1_VERSION:-$AB_AV1_VERSION_PINNED}"
  local url="https://github.com/alexheretic/ab-av1/releases/download/${tag}/ab-av1-${tag}-x86_64-unknown-linux-musl.tar.zst"
  if ! curl -fsSL --retry 3 -o /tmp/ab-av1.tar.zst "$url"; then
    log "pinned ab-av1 $tag download failed, resolving latest release ..."
    tag=$(curl -fsSL https://api.github.com/repos/alexheretic/ab-av1/releases/latest | jq -r .tag_name)
    url="https://github.com/alexheretic/ab-av1/releases/download/${tag}/ab-av1-${tag}-x86_64-unknown-linux-musl.tar.zst"
    curl -fsSL --retry 3 -o /tmp/ab-av1.tar.zst "$url"
  fi
  echo "ab-av1 tag: $tag" >>/tmp/tool-versions.txt
  rm -rf /tmp/ab-av1-extract && mkdir -p /tmp/ab-av1-extract
  tar --zstd -xf /tmp/ab-av1.tar.zst -C /tmp/ab-av1-extract
  local bin
  bin=$(find /tmp/ab-av1-extract -type f -name "ab-av1" | head -1)
  test -n "$bin"
  sudo install -m755 "$bin" /usr/local/bin/ab-av1
  hash -r
  ab-av1 --version
}

# ------------------------------------------------------------- download ---
download_source() {
  local dest="${1:-$SOURCE_NAME}"
  local conns="${DOWNLOAD_CONNECTIONS:-16}"
  log "downloading source with aria2 (-x $conns -s $conns), curl fallback ..."
  rm -f "$dest.aria2"
  if aria2c -x "$conns" -s "$conns" -k 1M \
       --file-allocation=none --continue=true --allow-overwrite=true \
       --max-tries=10 --retry-wait=5 --timeout=120 --connect-timeout=60 \
       --user-agent="$UA" --referer="https://dasan.ir/" \
       --summary-interval=30 -d . -o "$dest" "$SOURCE_URL"; then
    log "aria2 download finished."
  else
    log "::warning::aria2 failed, falling back to fresh curl download"
    rm -f "$dest" "$dest.aria2"
    curl -L --fail --retry 8 --retry-delay 10 --retry-all-errors \
      -A "$UA" -e "https://dasan.ir/" -o "$dest" "$SOURCE_URL"
  fi
  ls -lh "$dest"
  file "$dest" || true
  python3 - "$dest" <<'PY'
import sys
data = open(sys.argv[1], "rb").read(4)
if data != b"\x1a\x45\xdf\xa3":
    print("ERROR: not an MKV/EBML file", file=sys.stderr); sys.exit(1)
print("[av1-pipeline] MKV/EBML header OK")
PY
}

# ---------------------------------------------------------------- probe ---
# Uses the FFmpeg Video Editor Skill probe.sh, then distils probe.env.
probe_source() {
  local file="$1"
  log "probing $file with ffmpeg-video-editor skill/scripts/probe.sh ..."
  "$SKILL_DIR/scripts/probe.sh" -j "$file" > probe.json
  "$SKILL_DIR/scripts/probe.sh" "$file" > probe-summary.txt 2>/dev/null || true
  cat probe-summary.txt 2>/dev/null || true
  python3 - probe.json <<'PY'
import json, fractions, re, sys
d = json.load(open(sys.argv[1]))
fmt = d.get("format", {})
streams = d.get("streams", [])
v = next((s for s in streams if s.get("codec_type") == "video"), {})
audios = [s for s in streams if s.get("codec_type") == "audio"]
subs = [s for s in streams if s.get("codec_type") == "subtitle"]

def fps_of(s):
    for k in ("avg_frame_rate", "r_frame_rate"):
        try:
            f = fractions.Fraction(s.get(k, "0/1"))
            if f > 0:
                return float(f)
        except Exception:
            pass
    return 0.0

fps = fps_of(v)
pix = v.get("pix_fmt", "")
pix_out = "yuv420p10le" if "10" in pix else "yuv420p"
duration = float(fmt.get("duration") or v.get("duration") or 0)
env = {
    "SOURCE_DURATION_SEC": f"{duration:.3f}",
    "SOURCE_SIZE_BYTES": str(fmt.get("size", "")),
    "VIDEO_CODEC": v.get("codec_name", ""),
    "VIDEO_PROFILE": v.get("profile", ""),
    "WIDTH": str(v.get("width", "")),
    "HEIGHT": str(v.get("height", "")),
    "FPS": f"{fps:.6f}",
    "PIX_FMT_SRC": pix,
    "PIX_FMT_OUT": pix_out,
    "COLOR_SPACE": v.get("color_space", ""),
    "COLOR_PRIMARIES": v.get("color_primaries", ""),
    "COLOR_TRC": v.get("color_transfer", ""),
    "COLOR_RANGE": v.get("color_range", ""),
    "AUDIO_COUNT": str(len(audios)),
    "AUDIO_CODECS": ",".join(s.get("codec_name", "?") for s in audios),
    "SUB_COUNT": str(len(subs)),
    "SUB_CODECS": ",".join(s.get("codec_name", "?") for s in subs),
}
def clean(v):
    # probe.env is sourced by bash (`set -a; . ./probe.env`); values such as
    # HEVC profile "Main 10" contain spaces and would be executed as a
    # command (exit 127). Normalise to a shell-safe token.
    return re.sub(r"[^A-Za-z0-9_.,:+\-/]", "_", str(v))

with open("probe.env", "w") as f:
    for k, val in env.items():
        f.write(f"{k}={clean(val)}\n")
print("[av1-pipeline] probe.env:")
print(open("probe.env").read())
PY
}

# ------------------------------------------------------------ crf search ---
# ab-av1 crf-search (VMAF binary/interpolated search, --thorough).
# Tries VMAF targets 97 -> 96 -> 95 until one succeeds.
find_crf() {
  local file="$1"
  set -a; . ./probe.env; set +a
  local preset="${PRESET:-4}"
  local samples="${AB_SAMPLES:-9}"
  local sample_dur="${AB_SAMPLE_DURATION_SEC:-}"
  if [ -z "$sample_dur" ]; then
    sample_dur=$(python3 - "$FPS" "$samples" <<'PY'
import sys
fps = float(sys.argv[1]) or 24.0
samples = int(sys.argv[2])
sec = int(round(3000 / (samples * fps)))  # ~3000 frames per trial
print(max(5, min(20, sec)))
PY
    )
  fi
  local targets="${TARGET_VMAF_LIST:-97 96 95}"
  log "ab-av1 crf-search: preset=$preset pix=$PIX_FMT_OUT samples=$samples sample_duration=${sample_dur}s targets=$targets"

  local target rc
  for target in $targets; do
    log "trying --min-vmaf $target ..."
    set +e
    ab-av1 crf-search -i "$file" \
      --preset "$preset" --pix-format "$PIX_FMT_OUT" \
      --min-vmaf "$target" --max-encoded-percent 100 --thorough \
      --samples "$samples" --sample-duration "${sample_dur}s" \
      --stdout-format json \
      > "crf-search-vmaf${target}.ndjson" 2> "crf-search-vmaf${target}.log"
    rc=$?
    set -e
    cat "crf-search-vmaf${target}.ndjson" || true
    if [ "$rc" -eq 0 ] && grep -q '"crf-search-done"' "crf-search-vmaf${target}.ndjson"; then
      python3 - "crf-search-vmaf${target}.ndjson" "$preset" "$target" <<'PY'
import json, sys
best = None
for line in open(sys.argv[1]):
    line = line.strip()
    if not line:
        continue
    try:
        obj = json.loads(line)
    except Exception:
        continue
    if obj.get("type") == "crf-search-done":
        best = obj
if best is None:
    sys.exit(1)
env = {
    "CRF": str(best["crf"]),
    "PRESET_USED": sys.argv[2],
    "TARGET_VMAF": sys.argv[3],
    "VMAF_SAMPLE": str(best.get("vmaf", "")),
    "PREDICTED_PERCENT": str(best.get("predicted_encode_percent", "")),
    "PREDICTED_SECONDS": str(best.get("predicted_encode_seconds", "")),
    "PREDICTED_SIZE": str(best.get("predicted_encode_size", "")),
}
with open("crf.env", "w") as f:
    for k, v in env.items():
        f.write(f"{k}={v}\n")
print("[av1-pipeline] crf.env:")
print(open("crf.env").read())
PY
      cp "crf-search-vmaf${target}.ndjson" crf-search.ndjson
      log "crf-search succeeded at VMAF $target"
      return 0
    fi
    log "::warning::crf-search at VMAF $target failed (rc=$rc); log tail:"
    tail -n 30 "crf-search-vmaf${target}.log" || true
  done
  echo "ERROR: ab-av1 crf-search failed for all targets: $targets" >&2
  return 1
}

# Probe-mode bench: sample-encode speeds at presets 4 and 6 (CRF 30).
bench_presets() {
  local file="$1"
  set -a; . ./probe.env; set +a
  : > bench-report.md
  local preset
  for preset in 4 6; do
    log "bench sample-encode preset $preset (crf 30) ..."
    set +e
    ab-av1 sample-encode -i "$file" --crf 30 --preset "$preset" \
      --pix-format "$PIX_FMT_OUT" --samples 3 --sample-duration 10s \
      --stdout-format json > "bench-preset${preset}.ndjson" 2> "bench-preset${preset}.log"
    rc=$?
    set -e
    if [ "$rc" -eq 0 ]; then
      python3 - "bench-preset${preset}.ndjson" "$preset" >> bench-report.md <<'PY'
import json, sys
done = None
for line in open(sys.argv[1]):
    try:
        obj = json.loads(line)
    except Exception:
        continue
    if obj.get("type") == "sample-encode-done":
        done = obj
preset = sys.argv[2]
if done:
    secs = float(done.get("predicted_encode_seconds") or 0)
    print(f"- preset {preset}: predicted full encode {secs/3600:.2f} h "
          f"({secs:.0f} s), predicted size {done.get('predicted_encode_size')} bytes "
          f"({done.get('predicted_encode_percent')}% of input), sample VMAF {done.get('vmaf')}")
else:
    print(f"- preset {preset}: no result parsed")
PY
    else
      echo "- preset $preset: bench FAILED (see bench-preset${preset}.log)" >> bench-report.md
      tail -n 20 "bench-preset${preset}.log" || true
    fi
  done
  cat bench-report.md
}

# --------------------------------------------------------------- chunks ---
# Split video-only stream (copy) at keyframes with the segment muxer, so the
# union of chunks is every frame exactly once. Segment count is chosen from
# crf-search's predicted encode seconds: aim <= ~90 min encode per segment.
make_chunks() {
  local file="$1"
  set -a; . ./probe.env; [ -f ./crf.env ] && . ./crf.env; set +a
  local seg_seconds="${SEGMENT_SECONDS_OVERRIDE:-}"
  if [ -z "$seg_seconds" ]; then
    seg_seconds=$(python3 - "$SOURCE_DURATION_SEC" "${PREDICTED_SECONDS:-0}" <<'PY'
import math, sys
dur = float(sys.argv[1]); pred = float(sys.argv[2] or 0)
n = math.ceil(pred / 5400) if pred > 0 else math.ceil(dur / 1800)
n = max(4, min(12, n))
print(math.ceil(dur / n))
PY
    )
  fi
  log "splitting video-only (stream copy) with segment_time=${seg_seconds}s ..."
  rm -rf chunks && mkdir -p chunks
  ffmpeg -hide_banner -loglevel warning -y -i "$file" \
    -map 0:v:0 -c copy -f segment -segment_time "$seg_seconds" \
    -reset_timestamps 1 -map_metadata -1 chunks/chunk%03d.mkv
  ls -lh chunks/

  local has_audiosubs=0
  local maps=()
  [ "${AUDIO_COUNT:-0}" -gt 0 ] && maps+=(-map 0:a)
  [ "${SUB_COUNT:-0}" -gt 0 ] && maps+=(-map 0:s)
  if [ "${#maps[@]}" -gt 0 ]; then
    log "extracting audio+subtitles (stream copy) -> audiosubs.mkv"
    ffmpeg -hide_banner -loglevel warning -y -i "$file" "${maps[@]}" -c copy audiosubs.mkv
    ls -lh audiosubs.mkv
    has_audiosubs=1
  else
    log "no audio/subtitle streams found; skipping audiosubs.mkv"
    : > audiosubs.mkv
  fi

  python3 - "$SOURCE_DURATION_SEC" "$seg_seconds" "$has_audiosubs" <<'PY'
import glob, json, subprocess, sys, os
chunks = []
for i, path in enumerate(sorted(glob.glob("chunks/chunk*.mkv"))):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration,size", "-of", "json", path])
    fmt = json.loads(out).get("format", {})
    chunks.append({
        "index": f"{i:03d}",
        "chunk": os.path.basename(path),
        "duration": float(fmt.get("duration") or 0),
        "size": int(fmt.get("size") or os.path.getsize(path)),
    })
doc = {
    "duration_sec": float(sys.argv[1]),
    "segment_time_target": int(sys.argv[2]),
    "has_audiosubs": sys.argv[3] == "1",
    "chunks": chunks,
}
json.dump(doc, open("chunks.json", "w"), indent=2)
print(json.dumps(doc, indent=2))
if len(chunks) < 2:
    print("ERROR: fewer than 2 chunks produced", file=sys.stderr); sys.exit(1)
PY
}

emit_prepare_outputs() {
  python3 - <<'PY'
import json, os
def read_env(p):
    env = {}
    if os.path.exists(p):
        for line in open(p):
            if "=" in line:
                k, v = line.rstrip("\n").split("=", 1)
                env[k] = v
    return env
probe, crf, chunks = read_env("probe.env"), read_env("crf.env"), json.load(open("chunks.json"))
src_tag = f"srcchunks-{os.environ.get('GITHUB_RUN_ID', 'local')}"
matrix = [{"index": c["index"], "chunk": c["chunk"]} for c in chunks["chunks"]]
out = {
    "crf": crf.get("CRF", ""),
    "preset": crf.get("PRESET_USED", "4"),
    "pix_fmt": probe.get("PIX_FMT_OUT", "yuv420p"),
    "duration_sec": probe.get("SOURCE_DURATION_SEC", ""),
    "source_size": probe.get("SOURCE_SIZE_BYTES", ""),
    "target_vmaf": crf.get("TARGET_VMAF", ""),
    "vmaf_sample": crf.get("VMAF_SAMPLE", ""),
    "predicted_percent": crf.get("PREDICTED_PERCENT", ""),
    "predicted_seconds": crf.get("PREDICTED_SECONDS", ""),
    "predicted_size": crf.get("PREDICTED_SIZE", ""),
    "src_tag": src_tag,
    "matrix": json.dumps(matrix, separators=(",", ":")),
    "segment_count": str(len(matrix)),
}
gh_out = os.environ.get("GITHUB_OUTPUT", "")
if gh_out:
    with open(gh_out, "a") as f:
        for k, v in out.items():
            f.write(f"{k}={v}\n")
    with open(os.environ["GITHUB_ENV"], "a") as f:
        f.write(f"SRC_TAG={src_tag}\n")
with open("prepare-outputs.env", "w") as f:
    for k, v in out.items():
        f.write(f"{k}={v}\n")
print("[av1-pipeline] prepare outputs:")
for k, v in out.items():
    print(f"  {k}={v}")
PY
}

upload_src_chunks() {
  local tag="$1"
  local assets=(chunks/*.mkv)
  python3 -c "import json,sys; sys.exit(0 if json.load(open('chunks.json'))['has_audiosubs'] else 1)" \
    && assets+=(audiosubs.mkv)
  log "uploading ${#assets[@]} chunk asset(s) to temporary release $tag ..."
  if gh release view "$tag" >/dev/null 2>&1; then
    gh release upload "$tag" "${assets[@]}" --clobber
  else
    gh release create "$tag" "${assets[@]}" --prerelease \
      --title "AV1 encode source chunks (temporary, run ${GITHUB_RUN_ID:-local})" \
      --notes "Temporary video-only chunks + audio/subtitles for the AV1 compression workflow run ${GITHUB_RUN_ID:-local}. Deleted by the finalize job."
  fi
  ls -lh chunks/ audiosubs.mkv 2>/dev/null || true
}

download_release_asset() {
  local tag="$1" asset="$2" dest="$3"
  local url="https://github.com/${REPO_SLUG}/releases/download/${tag}/${asset}"
  log "downloading $url"
  curl -fL --retry 5 --retry-delay 5 -o "$dest" "$url"
  ls -lh "$dest"
}

# ------------------------------------------------------------ encode one ---
encode_chunk() {
  local chunk="$1" out="$2" crf="$3" preset="$4" pix="$5"
  log "ab-av1 encode: $chunk -> $out (crf=$crf preset=$preset pix_fmt=$pix)"
  ab-av1 encode -i "$chunk" -o "$out" \
    --crf "$crf" --preset "$preset" --pix-format "$pix" \
    --video-only --fail-fast </dev/null
  test -s "$out"
  ffprobe -v error -show_entries format=duration,size \
    -of default=noprint_wrappers=1 "$out" || true
  ls -lh "$out"
}

encode_one() {
  # env: SRC_TAG CHUNK_NAME INDEX CRF PRESET PIX_FMT
  download_release_asset "$SRC_TAG" "$CHUNK_NAME" "$CHUNK_NAME"
  encode_chunk "$CHUNK_NAME" "enc${INDEX}.mkv" "$CRF" "$PRESET" "$PIX_FMT"
}

# -------------------------------------------------------------- finalize ---
finalize_mux() {
  log "concatenating encoded segments with the skill's concat.sh ..."
  shopt -s nullglob
  local encs=(enc/enc*.mkv)
  shopt -u nullglob
  if [ "${#encs[@]}" -lt 2 ]; then
    echo "ERROR: expected >=2 encoded segments in enc/, got ${#encs[@]}" >&2
    ls -R enc 2>/dev/null || true
    return 1
  fi
  printf '%s\n' "${encs[@]}"
  "$SKILL_DIR/scripts/concat.sh" video-only.mkv "${encs[@]}"
  rm -rf enc   # free disk before the remux copy
  ls -lh video-only.mkv

  local maps=()
  if [ -s audiosubs.mkv ]; then
    local acount scount
    acount=$(ffprobe -v error -select_streams a -show_entries stream=index -of csv=p=0 audiosubs.mkv 2>/dev/null | grep -c . || true)
    scount=$(ffprobe -v error -select_streams s -show_entries stream=index -of csv=p=0 audiosubs.mkv 2>/dev/null | grep -c . || true)
    [ "${acount:-0}" -gt 0 ] && maps+=(-map 1:a)
    [ "${scount:-0}" -gt 0 ] && maps+=(-map 1:s)
  fi
  if [ "${#maps[@]}" -gt 0 ]; then
    log "muxing final video + copied audio/subtitles (maps: ${maps[*]}) ..."
    ffmpeg -hide_banner -loglevel warning -y \
      -i video-only.mkv -i audiosubs.mkv \
      -map 0:v:0 "${maps[@]}" -c copy -cues_to_front yes "$FINAL_NAME"
  else
    log "no audio/subtitles to mux; final is video-only"
    ffmpeg -hide_banner -loglevel warning -y \
      -i video-only.mkv -c copy -cues_to_front yes "$FINAL_NAME"
  fi
  rm -f video-only.mkv audiosubs.mkv
  ls -lh "$FINAL_NAME"
}

verify_final() {
  local final="$1"
  log "verifying final file with skill probe.sh + decode spot-checks ..."
  "$SKILL_DIR/scripts/probe.sh" -j "$final" > final-probe.json
  "$SKILL_DIR/scripts/probe.sh" "$final" > final-probe-summary.txt 2>/dev/null || true
  cat final-probe-summary.txt 2>/dev/null || true

  local probe_env="probe.env"
  [ -f "$probe_env" ] || probe_env="plan/probe.env"
  python3 - "$final" "$probe_env" <<'PY'
import hashlib, json, os, subprocess, sys
final, probe_env = sys.argv[1], sys.argv[2]
src = {}
if os.path.exists(probe_env):
    for line in open(probe_env):
        if "=" in line:
            k, v = line.rstrip("\n").split("=", 1); src[k] = v
fin = json.load(open("final-probe.json"))
fmt = fin.get("format", {})
v = next((s for s in fin.get("streams", []) if s.get("codec_type") == "video"), {})
final_dur = float(fmt.get("duration") or v.get("duration") or 0)
final_size = int(fmt.get("size") or os.path.getsize(final))
src_dur = float(src.get("SOURCE_DURATION_SEC") or 0)
src_size = int(src.get("SOURCE_SIZE_BYTES") or 0)
diff = abs(final_dur - src_dur)
print(f"source: {src_dur:.3f}s {src_size} bytes | final: {final_dur:.3f}s {final_size} bytes | duration diff {diff:.3f}s")
if src_dur > 0 and diff > 5:
    print("ERROR: final duration differs from source by more than 5s", file=sys.stderr); sys.exit(1)
h = hashlib.sha256()
with open(final, "rb") as f:
    for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
        h.update(block)
env = {
    "FINAL_DURATION_SEC": f"{final_dur:.3f}",
    "FINAL_SIZE_BYTES": str(final_size),
    "FINAL_VIDEO_CODEC": v.get("codec_name", ""),
    "FINAL_SHA256": h.hexdigest(),
    "DURATION_DIFF_SEC": f"{diff:.3f}",
}
if src_size > 0:
    env["SAVINGS_BYTES"] = str(src_size - final_size)
    env["SAVINGS_PERCENT"] = f"{100 * (src_size - final_size) / src_size:.2f}"
with open("final.env", "w") as f:
    for k, val in env.items():
        f.write(f"{k}={val}\n")
print(open("final.env").read())
# decode spot-checks: start / middle / end (10s each)
positions = [0, max(0.0, final_dur / 2 - 5), max(0.0, final_dur - 30)]
for pos in positions:
    print(f"[av1-pipeline] decode check at {pos:.1f}s ...")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-ss", f"{pos:.3f}", "-i", final, "-t", "10", "-f", "null", "-"],
                   check=True)
print("[av1-pipeline] decode spot-checks OK")
PY
  write_report "$final" "$probe_env"
}

write_report() {
  local final="$1" probe_env="${2:-probe.env}"
  python3 - "$final" "$probe_env" <<'PY'
import json, os, sys
def read_env(p):
    env = {}
    if p and os.path.exists(p):
        for line in open(p):
            if "=" in line:
                k, v = line.rstrip("\n").split("=", 1); env[k] = v
    return env
src = read_env(sys.argv[2])
for cand in ("plan/probe.env",):
    if not src and os.path.exists(cand):
        src = read_env(cand)
crf = read_env("crf.env") or read_env("plan/crf.env")
fin = read_env("final.env")
chunks = {}
for cand in ("chunks.json", "plan/chunks.json"):
    if os.path.exists(cand):
        chunks = json.load(open(cand)); break
tools = open("/tmp/tool-versions.txt").read() if os.path.exists("/tmp/tool-versions.txt") else "(see workflow log)"
def mib(n):
    try: return f"{int(n)/1024/1024:.2f} MiB"
    except Exception: return str(n)
lines = [
    f"# {os.path.basename(sys.argv[1])}",
    "",
    "Re-encoded with **SVT-AV1** (via ab-av1 CRF search + FFmpeg Video Editor Skill).",
    "Audio and subtitle streams are stream-copied bit-for-bit. Resolution, frame rate",
    "and colour metadata are unchanged; no denoise/crop/scale was applied.",
    "",
    "## Result",
    f"- Source size: {src.get('SOURCE_SIZE_BYTES','?')} bytes ({mib(src.get('SOURCE_SIZE_BYTES',''))})",
    f"- Final size: {fin.get('FINAL_SIZE_BYTES','?')} bytes ({mib(fin.get('FINAL_SIZE_BYTES',''))})",
    f"- Saved: {fin.get('SAVINGS_BYTES','?')} bytes ({fin.get('SAVINGS_PERCENT','?')}%)",
    f"- Final SHA256: `{fin.get('FINAL_SHA256','')}`",
    "",
    "## Quality settings (found by ab-av1 crf-search)",
    f"- Encoder: libsvtav1 (ab-av1), preset {crf.get('PRESET_USED','?')}, CRF {crf.get('CRF','?')}",
    f"- Target VMAF: {crf.get('TARGET_VMAF','?')} (ab-av1 --thorough search, achieved sample mean VMAF {crf.get('VMAF_SAMPLE','?')})",
    f"- ab-av1 prediction: {crf.get('PREDICTED_PERCENT','?')}% of source size, {crf.get('PREDICTED_SECONDS','?')}s encode, {crf.get('PREDICTED_SIZE','?')} bytes",
    f"- Pixel format: {src.get('PIX_FMT_SRC','?')} (source) -> {src.get('PIX_FMT_OUT','?')} (output)",
    "",
    "## Streams",
    f"- Source video: {src.get('VIDEO_CODEC','?')} {src.get('WIDTH','?')}x{src.get('HEIGHT','?')} @ {src.get('FPS','?')} fps, colour space={src.get('COLOR_SPACE','?')} primaries={src.get('COLOR_PRIMARIES','?')} trc={src.get('COLOR_TRC','?')}",
    f"- Final video: {fin.get('FINAL_VIDEO_CODEC','av1')} (SVT-AV1), same resolution/fps",
    f"- Audio (copied): {src.get('AUDIO_COUNT','?')} stream(s) [{src.get('AUDIO_CODECS','')}]",
    f"- Subtitles (copied): {src.get('SUB_COUNT','?')} stream(s) [{src.get('SUB_CODECS','')}]",
    f"- Duration: source {src.get('SOURCE_DURATION_SEC','?')}s -> final {fin.get('FINAL_DURATION_SEC','?')}s (diff {fin.get('DURATION_DIFF_SEC','?')}s)",
    f"- Encoded in {len(chunks.get('chunks', []))} parallel segments, concatenated losslessly (stream copy).",
    "",
    "## Tools",
    "```",
    tools.rstrip(),
    "```",
    "",
]
open("REPORT.md", "w").write("\n".join(lines))
print(open("REPORT.md").read())
PY
}

publish_final() {
  local tag="$1" final="$2"
  set -a; . ./final.env; set +a
  if [ -n "${FINAL_SHA256:-}" ]; then
    printf '%s  %s\n' "$FINAL_SHA256" "$final" > sha256.txt
  else
    sha256sum "$final" > sha256.txt
    FINAL_SHA256=$(cut -d' ' -f1 sha256.txt)
  fi
  local assets=()
  local size
  size=$(stat -c%s "$final")
  log "publishing $final ($size bytes) to release $tag ..."
  if [ "$size" -le 1992294400 ]; then
    assets=("$final" sha256.txt REPORT.md)
  else
    log "final is > 1900 MiB: splitting into 1800 MiB parts for the 2 GiB asset limit ..."
    split -b 1800M -d -a 3 "$final" "${final}.part"
    rm -f "$final"
    ls -lh "${final}.part"*
    sha256sum "${final}.part"* > sha256-parts.txt
    {
      echo ""
      echo "## Reassemble (file was split for GitHub's 2 GiB per-asset limit)"
      echo ""
      echo "    cat ${final}.part000 ${final}.part001 ... > ${final}"
      echo ""
      echo "Windows: copy /b ${final}.part000+${final}.part001+... ${final}"
      echo ""
      echo "SHA256 of the reassembled file: $FINAL_SHA256"
      echo "Per-part SHA256 hashes are in sha256-parts.txt."
      echo ""
    } >> REPORT.md
    assets=("${final}.part"* sha256.txt sha256-parts.txt REPORT.md)
  fi
  df -h . | tail -1 || true
  ls -lh "${assets[@]}"
  local exists=0
  if gh release view "$tag" >/dev/null 2>&1; then exists=1; fi
  local gh_rc=0
  set +e
  if [ "$exists" -eq 1 ]; then
    log "release $tag exists; uploading assets with --clobber ..."
    gh release upload "$tag" "${assets[@]}" --clobber > gh-publish.log 2>&1
  else
    log "creating release $tag ..."
    gh release create "$tag" "${assets[@]}" \
      --title "Avengers.Doomsday.2026 1080p AV1 (ab-av1, no perceptible quality loss)" \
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

cleanup_src_release() {
  local tag="$1"
  log "deleting temporary source-chunks release $tag ..."
  gh release delete "$tag" --yes --cleanup-tag || true
}

# ------------------------------------------------------------- pipelines ---
prepare_pipeline() {
  download_source "$SOURCE_NAME"
  probe_source "$SOURCE_NAME"
  ln -sf "$SOURCE_NAME" source.mkv 2>/dev/null || cp "$SOURCE_NAME" source.mkv
  find_crf source.mkv
  make_chunks "$SOURCE_NAME"
  emit_prepare_outputs
}

assemble_probe_report() {
  {
    echo ""
    echo "## Source probe"
    echo ""
    echo '```'
    cat probe.env || echo "(probe.env missing)"
    echo '```'
    echo ""
    echo "## Bench (ab-av1 sample-encode, CRF 30)"
    echo ""
    cat bench-report.md || echo "(bench report missing - bench step failed)"
  } > PROBE-REPORT.md
  cat PROBE-REPORT.md
}

probe_pipeline() {
  download_source "$SOURCE_NAME"
  probe_source "$SOURCE_NAME"
  bench_presets "$SOURCE_NAME"
  assemble_probe_report
}

test_pipeline() {
  log "generating synthetic test source ..."
  cat > test-subs.srt <<'EOF'
1
00:00:02,000 --> 00:00:05,000
Hello subtitle one

2
00:00:15,000 --> 00:00:19,000
Second subtitle here

3
00:00:28,000 --> 00:00:32,000
Third subtitle line
EOF
  ffmpeg -hide_banner -loglevel error -y \
    -f lavfi -i "testsrc2=size=854x480:rate=24:duration=36" \
    -f lavfi -i "sine=frequency=440:sample_rate=48000:duration=36" \
    -i test-subs.srt \
    -map 0:v -map 1:a -map 2:s \
    -c:v libx264 -preset veryfast -crf 18 -pix_fmt yuv420p \
    -c:a aac -b:a 128k -c:s srt source-test.mkv
  probe_source source-test.mkv
  PRESET="${PRESET:-8}" AB_SAMPLES="${AB_SAMPLES:-2}" AB_SAMPLE_DURATION_SEC=5 \
    TARGET_VMAF_LIST="${TARGET_VMAF_LIST:-95}" find_crf source-test.mkv
  set -a; . ./crf.env; set +a
  make_chunks source-test.mkv
  python3 - <<'PY'
import json
doc = json.load(open("chunks.json"))
with open("test-chunks.txt", "w") as f:
    for c in doc["chunks"]:
        f.write(f"{c['index']}\t{c['chunk']}\n")
PY
  mkdir -p enc
  while IFS=$'\t' read -r idx chunk; do
    encode_chunk "chunks/$chunk" "enc/enc${idx}.mkv" "$CRF" "${PRESET:-8}" "$PIX_FMT_OUT"
  done < test-chunks.txt
  finalize_mux
  verify_final "$FINAL_NAME"
  mkdir -p test-output
  cp "$FINAL_NAME" test-output/source-test.AV1.mkv
  cp REPORT.md probe-summary.txt final-probe-summary.txt final.env crf.env chunks.json test-output/ 2>/dev/null || true
  ls -lh test-output/
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    install-tools) shift; install_tools "$@" ;;
    download-source) shift; download_source "$@" ;;
    probe-source) shift; probe_source "$@" ;;
    find-crf) shift; find_crf "$@" ;;
    bench) shift; bench_presets "$@" ;;
    make-chunks) shift; make_chunks "$@" ;;
    emit-prepare-outputs) shift; emit_prepare_outputs "$@" ;;
    upload-src-chunks) shift; upload_src_chunks "$@" ;;
    download-release-asset) shift; download_release_asset "$@" ;;
    encode-chunk) shift; encode_chunk "$@" ;;
    encode-one) shift; encode_one "$@" ;;
    finalize-mux) shift; finalize_mux "$@" ;;
    verify-final) shift; verify_final "$@" ;;
    publish-final) shift; publish_final "$@" ;;
    cleanup-src) shift; cleanup_src_release "$@" ;;
    prepare-pipeline) shift; prepare_pipeline "$@" ;;
    probe-pipeline) shift; probe_pipeline "$@" ;;
    assemble-probe-report) shift; assemble_probe_report "$@" ;;
    test-pipeline) shift; test_pipeline "$@" ;;
    *) echo "usage: av1-pipeline.sh <install-tools|download-source|probe-source|find-crf|bench|make-chunks|emit-prepare-outputs|upload-src-chunks|download-release-asset|encode-chunk|encode-one|finalize-mux|verify-final|publish-final|cleanup-src|prepare-pipeline|probe-pipeline|test-pipeline> [args]" >&2; exit 2 ;;
  esac
}

main "$@"
