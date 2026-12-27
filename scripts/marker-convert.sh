#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: mise run marker <input.pdf> [marker options...]" >&2
  exit 2
fi

input="$1"
shift

if [ ! -f "$input" ]; then
  echo "Input file not found: $input" >&2
  exit 1
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
input_abs="$(realpath "$input")"
slug="$(basename "$input" .pdf)"
variant="${MARKER_OUTPUT_NAME:-marker}"
output_abs="$root/outputs/$slug/$variant"
mode="${MARKER_MODE:-fast}"

marker_bin="$(command -v marker_single)"
marker_python="$(sed -n '1s/^#!//p' "$marker_bin")"

mkdir -p "$output_abs"

"$marker_python" "$root/scripts/marker_convert.py" "$input_abs" \
  --output_dir "$output_abs" \
  --output_format markdown \
  --mode "$mode" \
  "$@"
