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
The `run` subcommand transcribes and assembles a whole book.
The `assemble` subcommand reassembles existing page JSON files without page calls.
"""

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

import pypdfium2 as pdfium

from french_typography import normalize_markdown_typography
from marker_llm_cleanup import cleanup_markdown
from model_pricing import load_pricing
from outline_structure import apply_outline_structure
from page_assembly import assemble_pages
import page_headings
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
from page_review import write_book_review, write_review
from page_sections import write_sections
from page_text import is_scanned, markdown_to_text, words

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
        str(ROOT / "tests"), pattern="test_page_*.py"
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


def _resolve_pdf_path(value):
    path = Path(value)
    if not path.exists():
        candidate = ROOT / value
        if candidate.exists():
            path = candidate
    if not path.exists():
        raise SystemExit(f"PDF file not found: {value}")
    return path.resolve()


def _book_paths(pdf_path):
    stem = Path(pdf_path).stem
    base = ROOT / "outputs" / stem / "page-llm"
    return {
        "stem": stem,
        "base": base,
        "pages": base / "pages",
        "images": base / "images",
        "review": base / "review",
        "sections": base / "sections",
        "markdown": base / f"{stem}.md",
        "report": base / "report.json",
    }


def _write_text_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, path)


def _write_json_atomic(path, data):
    _write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _load_page_records(pages_dir):
    records = {}
    for path in sorted(Path(pages_dir).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        page = data.get("page")
        if not isinstance(page, int):
            try:
                page = int(path.stem)
            except ValueError:
                continue
        records[page] = data
    return records


def _build_cleanup_excerpt(records):
    ordered = sorted(records)
    long_bodies = [
        page
        for page in ordered
        if (records[page].get("kind") or "body") == "body"
        and len(words(markdown_to_text(records[page].get("markdown") or ""))) > 150
    ]
    if len(long_bodies) >= 2:
        cutoff = long_bodies[1]
    elif long_bodies:
        cutoff = long_bodies[-1]
    else:
        cutoff = ordered[-1] if ordered else 0
    selected = [page for page in ordered if page <= cutoff]
    for page in ordered[-2:]:
        if page not in selected:
            selected.append(page)
    parts = []
    for page in selected:
        markdown = (records[page].get("markdown") or "").strip()
        if markdown:
            parts.append(markdown)
    return "\n\n".join(parts)


def _extract_frontmatter(cleaned):
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", cleaned, re.S)
    if match is None:
        raise ValueError("cleanup response has no YAML frontmatter")
    return re.sub(r"\r\n", "\n", match.group(0)).rstrip("\n")


def _shift_headings(markdown):
    lines = []
    in_fence = False
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            lines.append(line)
            continue
        if not in_fence and re.match(r"^#{1,5}\s", line):
            lines.append("#" + line)
        else:
            lines.append(line)
    result = "\n".join(lines)
    if markdown.endswith("\n"):
        result += "\n"
    return result


_CHAPTER_NUMBER_RE = re.compile(
    r"^(?:"
    r"\d+|[IVXLCDM]+|"
    r"(?:chapitre|partie|livre|section|tome|volume)\s+(?:\d+|[IVXLCDM]+)|"
    r"(?:premier|premi[eè]re|deuxi[eè]me|troisi[eè]me|quatri[eè]me|"
    r"cinqui[eè]me|sixi[eè]me|septi[eè]me|huiti[eè]me|neuvi[eè]me|"
    r"dixi[eè]me|\d+\s*(?:e|è)?me?)\s+partie"
    r")$",
    re.I,
)
_HEADING_LINE_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")


def _is_chapter_number(text):
    return bool(_CHAPTER_NUMBER_RE.match(text.strip().rstrip(".:")))


def _merge_chapter_headings(markdown, outline_report):
    merged_titles = {}
    for group in outline_report.get("matched_groups") or []:
        titles = group.get("markdown_titles") or []
        merged = group.get("merged_title")
        if len(titles) < 2 or not merged:
            continue
        first = titles[0].strip()
        if not _is_chapter_number(first):
            continue
        if merged.startswith(first + " - "):
            continue
        if merged.casefold().startswith(first.casefold()):
            rest = merged[len(first) :].lstrip()
            if rest:
                merged_titles[merged] = (
                    group.get("heading_level") or 2,
                    f"{first} - {rest}",
                )
    lines = markdown.splitlines()
    result = []
    index = 0
    while index < len(lines):
        line = lines[index]
        heading = _HEADING_LINE_RE.match(line)
        if heading and heading.group(2) in merged_titles:
            level, text = merged_titles[heading.group(2)]
            result.append("#" * int(level) + " " + text)
            index += 1
            continue
        if heading and _is_chapter_number(heading.group(2)):
            ahead = index + 1
            while ahead < len(lines) and not lines[ahead].strip():
                ahead += 1
            next_heading = (
                _HEADING_LINE_RE.match(lines[ahead]) if ahead < len(lines) else None
            )
            if next_heading:
                level = len(next_heading.group(1))
                result.append(
                    "#" * level
                    + f" {heading.group(2).strip()} - {next_heading.group(2).strip()}"
                )
                index = ahead + 1
                continue
        result.append(line)
        index += 1
    merged = "\n".join(result)
    if markdown.endswith("\n"):
        merged += "\n"
    return merged


def _check_note_links(note_pairs, links):
    by_key = {}
    for pair in note_pairs:
        key = (int(pair["call_page"]), str(pair["number"]))
        by_key.setdefault(key, []).append(pair)
    right = wrong = missing = 0
    wrong_details = []
    missing_details = []
    for link in links:
        key = (int(link["page"]), str(link["number"]))
        candidates = by_key.get(key)
        if not candidates:
            missing += 1
            missing_details.append(link)
            continue
        if any(int(pair["note_page"]) == int(link["note_page"]) for pair in candidates):
            right += 1
        else:
            wrong += 1
            wrong_details.append(
                {
                    "link": link,
                    "ours": [
                        {
                            "call_page": pair["call_page"],
                            "number": pair["number"],
                            "note_page": pair["note_page"],
                        }
                        for pair in candidates
                    ],
                }
            )
    return {
        "linked_total": len(links),
        "right": right,
        "wrong": wrong,
        "missing": missing,
        "wrong_details": wrong_details,
        "missing_links": missing_details,
    }


def _finish_book(
    pdf_path,
    prepared,
    records,
    *,
    transcription_summary=None,
    started_at=None,
    model=None,
    endpoint=None,
    price=None,
):
    paths = _book_paths(pdf_path)
    paths["base"].mkdir(parents=True, exist_ok=True)
    paths["images"].mkdir(parents=True, exist_ok=True)
    ordered_records = [
        {
            "page": page,
            "kind": records[page].get("kind") or "body",
            "markdown": records[page].get("markdown") or "",
        }
        for page in sorted(records)
    ]
    existing = None
    if transcription_summary is None and paths["report"].exists():
        try:
            candidate = json.loads(paths["report"].read_text(encoding="utf-8"))
            if isinstance(candidate, dict) and candidate.get("frontmatter"):
                existing = candidate
        except (OSError, ValueError):
            existing = None
    if existing is not None:
        frontmatter = existing["frontmatter"]
        metadata = existing.get("metadata") or {}
        cleanup_cost = float(existing.get("cleanup_cost_usd") or 0.0)
        cleanup_info = existing.get("cleanup") or {}
    else:
        excerpt = _build_cleanup_excerpt(records)
        cleaned, cleanup_report = cleanup_markdown(excerpt, pdf_path)
        frontmatter = _extract_frontmatter(cleaned)
        metadata = cleanup_report.get("metadata") or {}
        cleanup_cost = float(cleanup_report.get("estimated_cost_usd") or 0.0)
        cleanup_info = {
            "model": cleanup_report.get("model"),
            "provider": cleanup_report.get("provider"),
            "cached": cleanup_report.get("cached"),
            "reason": cleanup_report.get("reason"),
            "estimated_cost_usd": cleanup_cost,
        }
    title = metadata.get("title") or Path(pdf_path).stem
    body_markdown, assembly_report = assemble_pages(
        ordered_records,
        raw_pages=prepared.raw_pages,
        lines_by_page=prepared.lines,
        margins=prepared.margins,
        pdf=prepared.pdf,
        images_dir=paths["images"],
        title=title,
        scanned=prepared.scanned,
    )
    shifted_body = _shift_headings(body_markdown.rstrip()).strip()
    parts = [frontmatter, f"# {title}"]
    if shifted_body:
        parts.append(shifted_body)
    markdown = "\n\n".join(parts) + "\n"
    candidate_markdown, outline_report = apply_outline_structure(markdown, pdf_path)
    outline_entries = int(outline_report.get("outline_entries") or 0)
    matched_count = int(outline_report.get("matched_count") or 0)
    outline_kept = outline_entries > 0 and matched_count >= outline_entries / 2
    if outline_kept:
        markdown = candidate_markdown
        markdown = _merge_chapter_headings(markdown, outline_report)
    else:
        markdown = _merge_chapter_headings(markdown, {})
    markdown, typography_changes = normalize_markdown_typography(markdown)
    page_headings_report = {"applied": False, "reason": "outline kept"}
    if not outline_kept:
        existing_headings = (
            existing.get("page_headings") if isinstance(existing, dict) else None
        )
        reused = False
        if (
            transcription_summary is None
            and isinstance(existing_headings, dict)
            and existing_headings.get("applied")
            and existing_headings.get("levels")
        ):
            headings = page_headings.headings_from_markdown(markdown)
            page_headings.attach_pages(
                headings, assembly_report.get("headings") or []
            )
            stored_levels = {
                int(key): value
                for key, value in existing_headings["levels"].items()
            }
            if (
                len(headings) == existing_headings.get("count")
                and all(item["id"] in stored_levels for item in headings)
            ):
                markdown = page_headings.apply_levels(markdown, stored_levels)
                page_headings_report = dict(existing_headings)
                reused = True
        if not reused:
            kwargs = {}
            if model:
                kwargs["model"] = model
            if endpoint:
                kwargs["endpoint"] = endpoint
            if price is not None:
                kwargs["price"] = price
            kwargs["session_name"] = Path(pdf_path).name
            markdown, page_headings_report = page_headings.apply_to_markdown(
                markdown,
                page_headings.table_of_contents(records),
                assembly_report.get("headings") or [],
                **kwargs,
            )
    note_links = _check_note_links(assembly_report.get("note_pairs") or [], prepared.links)
    suspect_pages = []
    structure_pages = []
    for page in sorted(records):
        result = records[page]
        if result.get("suspects"):
            suspect_pages.append(
                {"page": page, "count": len(result["suspects"]), "suspects": result["suspects"]}
            )
        if result.get("structure"):
            structure_pages.append({"page": page, "problems": result["structure"]})
    transcription_cost = sum(
        float(result.get("cost_usd") or 0.0) for result in records.values()
    )
    if transcription_summary is not None:
        last_cost = float(transcription_summary.get("cost_usd") or 0.0)
        if last_cost > transcription_cost:
            transcription_cost = last_cost
    headings_cost = float(page_headings_report.get("cost_usd") or 0.0)
    duration = (
        round(time.perf_counter() - started_at, 2) if started_at is not None else 0.0
    )
    section_files, sections_report = write_sections(
        markdown,
        assembly_report.get("headings") or [],
        assembly_report.get("note_pairs") or [],
    )
    report = {
        "book": Path(pdf_path).name,
        "title": title,
        "metadata": metadata,
        "frontmatter": frontmatter,
        "cleanup": cleanup_info,
        "pages": {
            "total": len(records),
            "kept": len(assembly_report.get("kept_pages") or []),
            "transcribed": len(records),
        },
        "removed_pages": assembly_report["removed_pages"],
        "removed_nav_lines": assembly_report["removed_nav_lines"],
        "suspect_pages": suspect_pages,
        "structure_problems": structure_pages,
        "orphan_notes": assembly_report["orphan_notes"],
        "unmatched_calls": assembly_report["unmatched_calls"],
        "unmatched_superscripts": assembly_report["unmatched_superscripts"],
        "note_links": note_links,
        "pages_joined": assembly_report["pages_joined"],
        "extended_quotes": assembly_report["extended_quotes"],
        "extended_callouts": assembly_report["extended_callouts"],
        "callout_pages": assembly_report["callout_pages"],
        "full_page_figures": assembly_report["full_page_figures"],
        "indented_paragraphs": assembly_report["indented_paragraphs"],
        "missing_separators": assembly_report["missing_separators"],
        "missing_offsets": assembly_report["missing_offsets"],
        "removed_notes_headings": assembly_report["removed_notes_headings"],
        "repaired_notes": assembly_report["repaired_notes"],
        "removed_running_titles": assembly_report["removed_running_titles"],
        "marked_quotations": assembly_report["marked_quotations"],
        "words": assembly_report["words"],
        "typography_changes": typography_changes,
        "outline": {
            "outline_entries": outline_entries,
            "matched_count": matched_count,
            "kept": outline_kept,
            "merged_groups": outline_report.get("merged_groups", 0),
            "matched_groups": outline_report.get("matched_groups") or [],
            "unmatched_bookmarks": outline_report.get("unmatched_bookmarks") or [],
            "book_title": outline_report.get("book_title"),
        },
        "page_headings": page_headings_report,
        "sections": sections_report,
        "transcription_cost_usd": round(transcription_cost, 6),
        "cleanup_cost_usd": round(cleanup_cost, 6),
        "page_headings_cost_usd": round(headings_cost, 6),
        "estimated_cost_usd": round(
            transcription_cost + cleanup_cost + headings_cost, 6
        ),
        "duration_seconds": duration,
    }
    _write_text_atomic(paths["markdown"], markdown)
    _write_json_atomic(paths["report"], report)
    for old in paths["sections"].glob("*.md"):
        old.unlink()
    for name, content in section_files.items():
        _write_text_atomic(paths["sections"] / name, content)
    write_book_review(
        prepared.pdf,
        records,
        report,
        paths["base"],
        title=title,
        step="s5",
        log=lambda message: print(f"[page-review] {message}"),
    )
    if outline_kept:
        level_note = "kept"
    elif page_headings_report.get("applied"):
        level_note = "page_headings"
    else:
        level_note = "model levels"
    print(
        f"[page-llm] {Path(pdf_path).stem}: {len(records)} pages, "
        f"{report['pages']['kept']} kept, "
        f"{len(section_files)} sections, "
        f"outline {matched_count}/{outline_entries} ({level_note}), "
        f"cost ${report['estimated_cost_usd']:.4f} "
        f"({report['estimated_cost_usd'] * 100:.2f} cents), "
        f"{duration:.1f}s"
    )
    return markdown, report


def _load_pricing_for_run(args):
    pricing = load_pricing(
        args.endpoint,
        warn=lambda message: print(f"[page-llm] {message}", file=sys.stderr),
    )
    if pricing is None:
        print(
            "[page-llm] price is unknown for this endpoint; stop before any call",
            file=sys.stderr,
        )
        return None, None
    price = pricing.price_at(args.model)
    if price is None:
        print(
            f"[page-llm] price is unknown for model {args.model}; stop before any call",
            file=sys.stderr,
        )
        return None, None
    return pricing, price


def run(args):
    started_at = time.perf_counter()
    pdf_path = _resolve_pdf_path(args.pdf)
    pricing, price = _load_pricing_for_run(args)
    if pricing is None:
        return 1
    paths = _book_paths(pdf_path)
    paths["pages"].mkdir(parents=True, exist_ok=True)
    paths["images"].mkdir(parents=True, exist_ok=True)
    print(
        f"[page-llm] model {args.model}, provider {pricing.provider}, "
        f"endpoint {args.endpoint}, budget {args.max_cents:g} cents"
    )
    budget = Budget(args.max_cents)
    book = prepare_book(pdf_path)
    try:
        summary = transcribe_book(
            book,
            list(range(1, len(book.pdf) + 1)),
            lambda page_number: paths["pages"] / f"{page_number:04d}.json",
            model=args.model,
            endpoint=args.endpoint,
            price=price,
            provider=pricing.provider,
            budget=budget,
            workers=args.workers,
            force=args.force,
            log=print,
            label=paths["stem"],
        )
        if summary["error"] or summary["missing"]:
            for page_number in summary["missing"]:
                print(
                    f"[page-llm] missing: page {page_number} -> "
                    f"{paths['pages'] / f'{page_number:04d}.json'}"
                )
            if summary["error"]:
                print(f"[page-llm] stop: {summary['error']}", file=sys.stderr)
            return 1
        records = _load_page_records(paths["pages"])
        if len(records) != len(book.pdf):
            print(
                f"[page-llm] expected {len(book.pdf)} page files, "
                f"found {len(records)}",
                file=sys.stderr,
            )
            return 1
        _finish_book(
            pdf_path,
            book,
            records,
            transcription_summary=summary,
            started_at=started_at,
            model=args.model,
            endpoint=args.endpoint,
            price=price,
        )
    finally:
        book.close()
    return 0


def assemble(args):
    started_at = time.perf_counter()
    pdf_path = _resolve_pdf_path(args.pdf)
    paths = _book_paths(pdf_path)
    records = _load_page_records(paths["pages"])
    if not records:
        print(f"[page-llm] no page JSON files in {paths['pages']}", file=sys.stderr)
        return 1
    pricing, price = _load_pricing_for_run(args)
    if pricing is None:
        return 1
    book = prepare_book(pdf_path)
    try:
        if len(records) != len(book.pdf):
            print(
                f"[page-llm] expected {len(book.pdf)} page files, "
                f"found {len(records)}",
                file=sys.stderr,
            )
            return 1
        _finish_book(
            pdf_path,
            book,
            records,
            started_at=started_at,
            model=args.model,
            endpoint=args.endpoint,
            price=price,
        )
    finally:
        book.close()
    return 0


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
    run_parser = subparsers.add_parser(
        "run",
        help="Transcribe and assemble a whole PDF book",
    )
    run_parser.add_argument("pdf", help="Input PDF book in inputs/")
    run_parser.add_argument(
        "--max-cents",
        type=float,
        default=MAX_CENTS,
        help="Maximum spend of this run, in cents of usage (default: 25)",
    )
    run_parser.add_argument(
        "--workers",
        type=int,
        default=WORKERS,
        help="Number of parallel model calls (default: 5)",
    )
    run_parser.add_argument(
        "--model",
        default=MODEL,
        help=f"Model name (default: {MODEL})",
    )
    run_parser.add_argument(
        "--endpoint",
        default=ENDPOINT,
        help=f"Chat completions endpoint (default: {ENDPOINT})",
    )
    run_parser.add_argument(
        "--force",
        action="store_true",
        help="Transcribe pages that already have a JSON file",
    )
    run_parser.set_defaults(func=run)
    assemble_parser = subparsers.add_parser(
        "assemble",
        help="Assemble existing page JSON files without page model calls",
    )
    assemble_parser.add_argument("pdf", help="Input PDF book in inputs/")
    assemble_parser.add_argument(
        "--model",
        default=MODEL,
        help=f"Model name (default: {MODEL})",
    )
    assemble_parser.add_argument(
        "--endpoint",
        default=ENDPOINT,
        help=f"Chat completions endpoint (default: {ENDPOINT})",
    )
    assemble_parser.set_defaults(func=assemble)
    args = parser.parse_args()
    result = args.func(args)
    if isinstance(result, int):
        raise SystemExit(result)


if __name__ == "__main__":
    main()
