#!/usr/bin/env bash
# Put ONLY the V7 film onto the branch (via Git LFS), removing everything
# else (README, tooling). Runs in CI: downloads the verified V7 release
# parts, LFS-tracks them, deletes README/.github/scripts, commits and
# pushes to the arena branch; the PR merge then lands exactly this tree
# on main: .gitattributes + the 3 film parts. Nothing else.
set -eEuo pipefail
trap 'echo "::error::v7-on-main failed rc=$? line=$LINENO cmd=$BASH_COMMAND"' ERR

REPO_SLUG="${GITHUB_REPOSITORY:-lLeMatl/1080p-Telesync-LMHD-SoftSub}"
SRC_TAG="v7"
FILM_NAME="Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.AV1.mkv"
BRANCH_NAME="${BRANCH_NAME:-arena/71532eef-1080p-telesync-lmhd-softsub}"

log() { echo "[v7-on-main] $*"; }

put_film() {
  log "downloading V7 film parts from release $SRC_TAG ..."
  local i
  for i in 000 001 002; do
    local asset="${FILM_NAME}.part${i}"
    local url="https://github.com/${REPO_SLUG}/releases/download/${SRC_TAG}/${asset}"
    log "  $asset"
    curl -fL --retry 5 --retry-delay 5 -o "$asset" "$url"
  done
  curl -fL --retry 3 -o sha256-verify.txt \
    "https://github.com/${REPO_SLUG}/releases/download/${SRC_TAG}/sha256.txt"
  ls -lh "${FILM_NAME}.part"*
  log "verifying concatenated SHA256 ..."
  cat "${FILM_NAME}.part"* > film-verify.mkv
  local expected got
  expected=$(awk '{print $1}' sha256-verify.txt | head -1)
  got=$(sha256sum film-verify.mkv | cut -d' ' -f1)
  echo "expected: $expected"
  echo "actual  : $got"
  [ "$got" = "$expected" ] || { echo "ERROR: film SHA256 mismatch" >&2; return 1; }
  rm -f film-verify.mkv sha256-verify.txt
  log "hash verified OK"

  if ! command -v git-lfs >/dev/null 2>&1; then
    log "installing git-lfs ..."
    sudo apt-get update -qq && sudo apt-get install -y -qq git-lfs >/dev/null
  fi
  git lfs version
  git config user.name "github-actions[bot]"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
  git lfs install --local

  log "tracking film parts in LFS ..."
  git lfs track "*.mkv.part000" "*.mkv.part001" "*.mkv.part002"
  cat .gitattributes

  log "adding film, removing everything else (README + tooling) ..."
  git add .gitattributes "${FILM_NAME}.part000" "${FILM_NAME}.part001" "${FILM_NAME}.part002"
  git rm -r -q --cached .github scripts 2>/dev/null || true
  rm -rf .github scripts
  git rm -q README.md 2>/dev/null || rm -f README.md
  git add -A

  log "staged tree:"
  git ls-files
  log "LFS files:"
  git lfs ls-files

  git commit -q -m "Put only the V7 film on the branch (Git LFS); remove README and tooling"
  log "pushing to $BRANCH_NAME ..."
  git push origin "HEAD:$BRANCH_NAME"
  log "pushed. Tree now:"
  git ls-tree -r --name-only HEAD
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    put-film) shift; put_film "$@" ;;
    *) echo "usage: v7-on-main.sh <put-film>" >&2; exit 2 ;;
  esac
}

main "$@"
