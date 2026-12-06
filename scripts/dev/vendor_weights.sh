# shellcheck shell=bash
# Sourced by scripts/dev/setup.sh (expects its warn/die helpers).
#
# The SAM 2.1 checkpoint ships through Git LFS. Without `git lfs pull` the file
# is a ~130-byte pointer, and only the AI tools (Track, point/box masks) need
# the real weights; manual annotation works without them.
#
# check_vendor_weights CKPT HAS_GPU
#   HAS_GPU=1  — a CUDA GPU is usable: missing weights are an error, as before,
#                because this machine is expected to run the AI tools.
#   HAS_GPU=0  — no usable GPU (e.g. a Mac laptop): warn and let setup finish,
#                so a CPU-only workstation can still annotate by hand.

lfs_hint() {
  if command -v git-lfs >/dev/null 2>&1 || git lfs version >/dev/null 2>&1; then
    printf '%s' "Run: git lfs install && git lfs pull"
  else
    printf '%s' "git-lfs is not installed. Install it (conda install -c conda-forge git-lfs, apt install git-lfs, or brew install git-lfs), then: git lfs install && git lfs pull"
  fi
}

check_vendor_weights() {
  local ckpt="$1" has_gpu="${2:-0}" problem=""
  if [[ ! -f "$ckpt" ]]; then
    problem="vendor model weights missing ($(basename "$ckpt"))."
  else
    local size
    size=$(wc -c <"$ckpt" | tr -d ' ')
    if [[ "$size" -lt 1000000 ]]; then
      problem="vendor weights are a Git LFS pointer file, not the real checkpoint (${size} bytes)."
    fi
  fi
  [[ -z "$problem" ]] && return 0
  if [[ "$has_gpu" == "1" ]]; then
    die "${problem} $(lfs_hint)"
  fi
  warn "${problem} No usable GPU, so continuing: AI tools (SAM 2.1 Track and masks) stay unavailable until the weights are pulled; manual annotation works. $(lfs_hint)"
  return 0
}
