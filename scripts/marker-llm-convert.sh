#!/usr/bin/env bash
set -euo pipefail

args=()
for arg in "$@"; do
  if [ "$arg" = "--no-cache" ]; then
    export MARKER_LLM_NO_CACHE=1
    continue
  fi
  args+=("$arg")
done

if [ "${#args[@]}" -lt 1 ]; then
  echo "Usage: mise run marker-llm [--no-cache] <input.pdf> [marker options...]" >&2
  exit 2
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec "$root/scripts/marker-convert.sh" "${args[@]}"
