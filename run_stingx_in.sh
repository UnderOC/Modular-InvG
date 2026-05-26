#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${SCRIPT_DIR}"
BACKEND_DIR="${SCRIPT_DIR}/stingx_toolchain"
IMAGE_TAG="stingx-file-runner:latest"
BUILD_DIR_HOST="${BACKEND_DIR}/build-docker"
BUILD_DIR_CONTAINER="build-docker"

usage() {
  cat <<'EOF'
Usage: run_stingx_in.sh [--rebuild-image] <input.in> [lin|over] [timeout-seconds]

Examples:
  ./run_stingx_in.sh BranchStructureTransforms/stingx_no_mod_inputs/SVComp_benchmark/diamond_1-1.in
  ./run_stingx_in.sh BranchStructureTransforms/stingx_no_mod_inputs/SVComp_benchmark/diamond_1-1.in over
  ./run_stingx_in.sh BranchStructureTransforms/stingx_no_mod_inputs/SVComp_benchmark/diamond_1-1.in lin 45
  ./run_stingx_in.sh --rebuild-image BranchStructureTransforms/stingx_no_mod_inputs/SVComp_benchmark/diamond_1-1.in
EOF
}

REBUILD_IMAGE=0
if [[ "${1:-}" == "--rebuild-image" ]]; then
  REBUILD_IMAGE=1
  shift
fi

if [[ $# -lt 1 || $# -gt 3 ]]; then
  usage
  exit 1
fi

INPUT_ARG="$1"
MODE="${2:-lin}"
TIMEOUT_SECONDS="${3:-0}"

if [[ "${MODE}" != "lin" && "${MODE}" != "over" ]]; then
  echo "Unknown mode: ${MODE}" >&2
  usage
  exit 1
fi

if [[ ! "${TIMEOUT_SECONDS}" =~ ^[0-9]+$ ]]; then
  echo "Timeout must be a non-negative integer: ${TIMEOUT_SECONDS}" >&2
  usage
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is required but was not found in PATH." >&2
  exit 1
fi

INPUT_PATH="$(realpath "${INPUT_ARG}")"
if [[ ! -f "${INPUT_PATH}" ]]; then
  echo "Input file does not exist: ${INPUT_PATH}" >&2
  exit 1
fi

case "${INPUT_PATH}" in
  "${REPO_ROOT}"/*) ;;
  *)
    echo "Input file must be under the repository root." >&2
    exit 1
    ;;
esac

if [[ "${REBUILD_IMAGE}" -eq 1 ]] || ! docker image inspect "${IMAGE_TAG}" >/dev/null 2>&1; then
  docker build -t "${IMAGE_TAG}" "${BACKEND_DIR}"
fi

INPUT_RELATIVE="$(realpath --relative-to="${REPO_ROOT}" "${INPUT_PATH}")"
mkdir -p "${BUILD_DIR_HOST}"

exec docker run --rm \
  --user "$(id -u):$(id -g)" \
  -v "${REPO_ROOT}:/workspace" \
  -w /workspace/stingx_toolchain \
  "${IMAGE_TAG}" \
  bash -lc "
    cmake -S . -B '${BUILD_DIR_CONTAINER}' || exit \$?
    cmake --build '${BUILD_DIR_CONTAINER}' -j\$(nproc) || exit \$?
    start_time=\$(date +%s.%N)
    if [[ '${TIMEOUT_SECONDS}' -gt 0 ]]; then
      timeout '${TIMEOUT_SECONDS}' './${BUILD_DIR_CONTAINER}/bin/stingx_file_runner' '/workspace/${INPUT_RELATIVE}' '${MODE}'
    else
      './${BUILD_DIR_CONTAINER}/bin/stingx_file_runner' '/workspace/${INPUT_RELATIVE}' '${MODE}'
    fi
    runner_status=\$?;
    end_time=\$(date +%s.%N)
    runner_seconds=\$(awk \"BEGIN {printf \\\"%.9f\\\", \${end_time} - \${start_time}}\")
    printf '__STINGX_RUNNER_SECONDS__ %s\n' \"\${runner_seconds}\"
    exit \"\${runner_status}\"
  "
