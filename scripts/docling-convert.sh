#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: mise run docling <input.pdf> [docling options...]" >&2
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
output_abs="$root/outputs/$slug/docling"

docling_bin="$(command -v docling)"
docling_python="$(sed -n '1s/^#!//p' "$docling_bin")"

mkdir -p "$output_abs"

"$docling_python" "$root/scripts/docling_convert.py" "$input_abs" \
  --output-dir "$output_abs" \
  "$@"
