#!/usr/bin/env python3
"""Save and compare validated Markdown renders of converted books."""

import argparse
import difflib
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUTS = ROOT / "outputs"
BASELINES = ROOT / "validated"
MAX_DIFF_LINES = 160


def find_renders(variant):
    renders = {}
    for book_dir in sorted(OUTPUTS.iterdir()):
        if not book_dir.is_dir():
            continue
        variant_dir = book_dir / variant
        if not variant_dir.is_dir():
            continue
        candidates = [
            path
            for path in variant_dir.rglob("*.md")
            if "backup" not in path.name
        ]
        if not candidates:
            continue
        main = [path for path in candidates if path.stem == book_dir.name]
        path = main[0] if main else sorted(candidates)[0]
        renders[book_dir.name] = path
    return renders


def matches_query(slug, queries):
    if not queries:
        return True
    lowered_slug = slug.lower()
    return any(query.lower() in lowered_slug for query in queries)


def save_renders(variant, queries):
    renders = find_renders(variant)
    if not renders:
        print(f"no {variant} Markdown render found in outputs/", file=sys.stderr)
        return 1
    destination_dir = BASELINES / variant
    destination_dir.mkdir(parents=True, exist_ok=True)
    saved = 0
    for slug, source in renders.items():
        if not matches_query(slug, queries):
            continue
        destination = destination_dir / f"{slug}.md"
        shutil.copyfile(source, destination)
        print(f"saved {destination.relative_to(ROOT)}")
        saved += 1
    if not saved:
        print("no render matched the book filter", file=sys.stderr)
        return 1
    print(f"{saved} validated render(s) saved")
    return 0


def check_renders(variant, queries):
    baseline_dir = BASELINES / variant
    if not baseline_dir.is_dir():
        print(
            f"no baseline directory: {baseline_dir.relative_to(ROOT)}",
            file=sys.stderr,
        )
        return 2
    renders = find_renders(variant)
    baselines = sorted(baseline_dir.glob("*.md"))
    checked = 0
    failures = 0
    for baseline in baselines:
        slug = baseline.stem
        if not matches_query(slug, queries):
            continue
        checked += 1
        source = renders.get(slug)
        if source is None:
            print(f"MISSING OUTPUT {slug}")
            failures += 1
            continue
        expected = baseline.read_text(encoding="utf-8")
        current = source.read_text(encoding="utf-8")
        if expected == current:
            print(f"OK {slug}")
            continue
        failures += 1
        print(f"CHANGED {slug}")
        diff = list(
            difflib.unified_diff(
                expected.splitlines(),
                current.splitlines(),
                fromfile=str(baseline.relative_to(ROOT)),
                tofile=str(source.relative_to(ROOT)),
                lineterm="",
            )
        )
        for line in diff[:MAX_DIFF_LINES]:
            print(line)
        if len(diff) > MAX_DIFF_LINES:
            print(
                f"... {len(diff) - MAX_DIFF_LINES} more diff line(s) omitted"
            )
    if checked == 0:
        print("no baseline matched the book filter", file=sys.stderr)
        return 2
    print(f"{checked - failures}/{checked} validated render(s) unchanged")
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("save", "check"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument(
            "--variant",
            default="marker-llm",
            help="output variant under outputs/<book>/",
        )
        subparser.add_argument(
            "books",
            nargs="*",
            help="optional book name filters",
        )
    args = parser.parse_args()
    if args.command == "save":
        return save_renders(args.variant, args.books)
    return check_renders(args.variant, args.books)


if __name__ == "__main__":
    raise SystemExit(main())
