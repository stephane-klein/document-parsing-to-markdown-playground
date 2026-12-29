# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["pypdfium2==5.10.1", "pillow==13.0.0", "pyyaml==6.0.5"]
# ///
"""Convert a PDF book page by page with a vision model.

The `check` subcommand prints page counts, the book kind and the number of
linked notes for every PDF in inputs/. It makes no model call.
The `bench` subcommand transcribes a list of test pages.
The `review` subcommand writes the review pages of a list, without any model call.
The `test` subcommand runs the page assembly tests.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import pypdfium2 as pdfium

from model_pricing import load_pricing
from page_client import (
    ENDPOINT,
    MAX_CENTS,
    MODEL,
    WORKERS,
    Budget,
    prepare_book,
    transcribe_book,
)
from page_links import linked_notes
from page_review import write_review
from page_text import is_scanned

ROOT = Path(__file__).resolve().parent.parent
INPUTS = ROOT / "inputs"


def iter_pdfs():
    return sorted(INPUTS.glob("*.pdf"))


def check(args):
    print("name\tpages\tkind\tlinked_notes")
    for path in iter_pdfs():
        pdf = pdfium.PdfDocument(str(path))
        try:
            kind = "scan" if is_scanned(pdf) else "digital"
            notes = len(linked_notes(pdf))
            print(f"{path.name}\t{len(pdf)}\t{kind}\t{notes}")
        finally:
            pdf.close()


def _find_book_pdf(fragment):
    matches = [path for path in iter_pdfs() if fragment in path.name]
    if len(matches) != 1:
        raise ValueError(
            f"book {fragment!r} matches {len(matches)} PDF files in inputs/"
        )
    return matches[0]


def _benchmark_groups(list_path):
    entries = json.loads(list_path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError(f"{list_path} is not a JSON list")
    pages_dir = ROOT / "outputs" / "_bench" / list_path.stem / "pages"
    groups = {}
    for entry in entries:
        book = entry.get("book")
        if not isinstance(book, str) or not book:
            raise ValueError("a benchmark entry has no book")
        pdf_path = _find_book_pdf(book)
        group = groups.setdefault(pdf_path, {"label": book, "pages": [], "paths": {}})
        for value in entry.get("pages") or []:
            page = int(value)
            group["pages"].append(page)
            group["paths"][page] = pages_dir / f"{book}-{page}.json"
    return groups


def _resolve_list_path(value):
    list_path = Path(value)
    if not list_path.exists():
        candidate = ROOT / value
        if candidate.exists():
            list_path = candidate
    if not list_path.exists():
        raise SystemExit(f"benchmark list not found: {value}")
    return list_path


def test(args):
    import unittest

    suite = unittest.defaultTestLoader.discover(
        str(ROOT / "tests"), pattern="test_page_assembly.py"
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def review(args):
    list_path = _resolve_list_path(args.list)
    write_review(
        list_path,
        _find_book_pdf,
        ROOT,
        log=lambda message: print(f"[page-review] {message}"),
    )
    return 0


def bench(args):
    list_path = _resolve_list_path(args.list)

    try:
        groups = _benchmark_groups(list_path)
    except ValueError as error:
        raise SystemExit(str(error))

    pricing = load_pricing(
        args.endpoint,
        warn=lambda message: print(f"[page-llm] {message}", file=sys.stderr),
    )
    if pricing is None:
        print(
            "[page-llm] price is unknown for this endpoint; stop before any call",
            file=sys.stderr,
        )
        return 1
    price = pricing.price_at(args.model)
    if price is None:
        print(
            f"[page-llm] price is unknown for model {args.model}; stop before any call",
            file=sys.stderr,
        )
        return 1

    print(
        f"[page-llm] model {args.model}, provider {pricing.provider}, "
        f"endpoint {args.endpoint}, budget {args.max_cents:g} cents"
    )

    budget = Budget(args.max_cents)
    totals = {
        "transcribed": 0,
        "skipped": 0,
        "cost_usd": 0.0,
        "api_calls": 0,
        "first_suspect_pages": 0,
        "suspect_pages": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "kind_counts": Counter(),
    }
    missing = []
    error = None
    stop_all = False
    for pdf_path, group in groups.items():
        if stop_all:
            for page in dict.fromkeys(group["pages"]):
                missing.append((group["label"], page, group["paths"][page]))
            continue
        book = prepare_book(pdf_path)
        try:
            summary = transcribe_book(
                book,
                group["pages"],
                lambda page_number: group["paths"][page_number],
                model=args.model,
                endpoint=args.endpoint,
                price=price,
                provider=pricing.provider,
                budget=budget,
                workers=args.workers,
                force=args.force,
                log=print,
                label=group["label"],
            )
        finally:
            book.close()
        totals["transcribed"] += summary["transcribed"]
        totals["skipped"] += summary["skipped"]
        totals["cost_usd"] += summary["cost_usd"]
        totals["api_calls"] += summary["api_calls"]
        totals["first_suspect_pages"] += summary["first_suspect_pages"]
        totals["suspect_pages"] += summary["suspect_pages"]
        totals["input_tokens"] += summary["input_tokens"]
        totals["output_tokens"] += summary["output_tokens"]
        totals["kind_counts"].update(summary["kind_counts"])
        for page in summary["missing"]:
            missing.append((group["label"], page, group["paths"][page]))
        if summary["error"] and error is None:
            error = summary["error"]
        if summary["error"] or summary["missing"]:
            stop_all = True

    for label, page, path in missing:
        print(f"[page-llm] missing: {label} page {page} -> {path}")
    if error:
        print(f"[page-llm] stop: {error}", file=sys.stderr)
    written = totals["transcribed"]
    average_in = totals["input_tokens"] / written if written else 0
    average_out = totals["output_tokens"] / written if written else 0
    kinds = ", ".join(
        f"{kind}={count}" for kind, count in sorted(totals["kind_counts"].items())
    )
    print(
        f"[page-llm] bench {list_path.stem}: {written} transcribed, "
        f"{totals['skipped']} skipped, {len(missing)} missing, "
        f"calls={totals['api_calls']}, kinds={kinds or 'none'}, "
        f"first_suspect_pages={totals['first_suspect_pages']}, "
        f"suspect_pages={totals['suspect_pages']}, "
        f"input/page={average_in:.0f}, output/page={average_out:.0f}, "
        f"cost=${totals['cost_usd']:.4f} ({totals['cost_usd'] * 100:.2f} cents)"
    )
    write_review(
        list_path,
        _find_book_pdf,
        ROOT,
        log=lambda message: print(f"[page-review] {message}"),
    )
    return 1 if missing or error else 0


def main():
    parser = argparse.ArgumentParser(
        description="Convert a PDF book page by page with a vision model."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    check_parser = subparsers.add_parser(
        "check",
        help="Check the page modules on every input PDF, without any model call",
    )
    check_parser.set_defaults(func=check)
    bench_parser = subparsers.add_parser(
        "bench",
        help="Transcribe a list of test pages with the vision model",
    )
    bench_parser.add_argument("list", help="JSON list of test pages in benchmarks/")
    bench_parser.add_argument(
        "--max-cents",
        type=float,
        default=MAX_CENTS,
        help="Maximum spend of this run, in cents of usage (default: 25)",
    )
    bench_parser.add_argument(
        "--workers",
        type=int,
        default=WORKERS,
        help="Number of parallel model calls (default: 5)",
    )
    bench_parser.add_argument(
        "--model",
        default=MODEL,
        help=f"Model name (default: {MODEL})",
    )
    bench_parser.add_argument(
        "--endpoint",
        default=ENDPOINT,
        help=f"Chat completions endpoint (default: {ENDPOINT})",
    )
    bench_parser.add_argument(
        "--force",
        action="store_true",
        help="Transcribe pages that already have a JSON file",
    )
    bench_parser.set_defaults(func=bench)
    review_parser = subparsers.add_parser(
        "review",
        help="Write the review pages of a benchmark list, without any model call",
    )
    review_parser.add_argument("list", help="JSON list of test pages in benchmarks/")
    review_parser.set_defaults(func=review)
    test_parser = subparsers.add_parser(
        "test",
        help="Run the tests of the page assembly",
    )
    test_parser.set_defaults(func=test)
    args = parser.parse_args()
    result = args.func(args)
    if isinstance(result, int):
        raise SystemExit(result)


if __name__ == "__main__":
    main()
