"""Write Markdown review files for the pages of a benchmark list."""

import json
import os
import re
import unicodedata
from pathlib import Path

import pypdfium2 as pdfium

from page_figures import cut_figure, figure_boxes
from page_style import escape_dollars, with_table_header

PAGE_DPI = 110
FIGURE_MARKER = "![](figure)"


def _slug(text):
    """Return a file name part with ASCII letters, digits and hyphens only."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return text or "book"


def _write_text(path, content):
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, path)


def _save_image(image, path):
    image.save(path, format="PNG")
    image.close()


def _suspect_lines(suspects):
    lines = []
    for item in suspects:
        if item.get("kind") == "truncated":
            lines.append("- The answer was cut by the token limit.")
            continue
        lines.append(
            f'- {item.get("kind", "")}: after "{item.get("before", "")}", '
            f'the text layer has "{item.get("pdf", "")}", '
            f'the transcription has "{item.get("markdown", "")}".'
        )
    return "\n".join(lines)


def _replace_figures(page, markdown, images_dir, stem):
    """Save the figure images of a page and replace their markers."""
    count = markdown.count(FIGURE_MARKER)
    if not count:
        return markdown
    boxes = figure_boxes(page, markdown)
    if len(boxes) != count:
        boxes = []
    replacements = []
    for number in range(1, count + 1):
        box = boxes[number - 1] if boxes else None
        image_name = f"{stem}-figure-{number}.png"
        image = cut_figure(page, box)
        _save_image(image, images_dir / image_name)
        replacements.append(f"![Figure {number}](images/{image_name})")
    parts = markdown.split(FIGURE_MARKER)
    result = parts[0]
    for number, replacement in enumerate(replacements):
        result += replacement + parts[number + 1]
    return result


def _page_markdown(entry, page_number, result, image_link, markdown):
    kinds = entry.get("kinds") or []
    kind = result.get("kind", "")
    match = "matches" if kind in kinds else "does not match"
    lines = [
        f"# {entry.get('type', '')}: {entry.get('book', '')}, page {page_number}",
        "",
        f"- Difficulty: {entry.get('type', '')}",
        f"- Book: {entry.get('book', '')}",
        f"- Page: {page_number}",
        "",
        "## What to check",
        "",
        entry.get("check", ""),
        "",
        "## Page kind",
        "",
        f"- Model kind: `{kind}`",
        f"- Expected kinds: `{', '.join(kinds) or 'none'}` ({match})",
    ]
    suspects = result.get("suspects") or []
    if suspects:
        lines += ["", "## Suspect words", "", _suspect_lines(suspects)]
    structure = result.get("structure") or []
    if structure:
        lines += [
            "",
            "## Structure problems",
            "",
            "\n".join(f"- {problem}" for problem in structure),
        ]
    lines += [
        "",
        f"## Page image ({PAGE_DPI} dpi)",
        "",
        f"![Page {page_number}]({image_link})",
        "",
        "## Model Markdown",
        "",
        markdown,
        "",
    ]
    return "\n".join(lines)


def _write_summary(review_dir, list_path, list_name, records, missing):
    order = []
    totals = {}
    for record in records:
        kind = record["entry"].get("type") or "unknown"
        if kind not in totals:
            totals[kind] = {"pages": 0, "right": 0, "suspects": 0, "structure": 0}
            order.append(kind)
        totals[kind]["pages"] += 1
        if record["result"] is not None:
            if record["right"]:
                totals[kind]["right"] += 1
            if record["result"].get("suspects"):
                totals[kind]["suspects"] += 1
            if record["result"].get("structure"):
                totals[kind]["structure"] += 1

    lines = [
        f"# Review summary — {list_name}",
        "",
        f"Benchmark list: `{list_path}`",
        f"Pages written: {len(records) - len(missing)}",
        f"Pages missing: {len(missing)}",
        "",
        "## Totals by difficulty",
        "",
        "| Difficulty | Pages | Kind right | Pages with suspect word | "
        "Pages with structure problem |",
        "|:-----------|------:|-----------:|------------------------:|"
        "-----------------------------:|",
    ]
    for kind in order:
        item = totals[kind]
        lines.append(
            f"| {kind} | {item['pages']} | {item['right']} | {item['suspects']} | "
            f"{item['structure']} |"
        )
    total_right = sum(item["right"] for item in totals.values())
    total_suspects = sum(item["suspects"] for item in totals.values())
    total_structure = sum(item["structure"] for item in totals.values())
    lines.append(
        f"| **Total** | **{len(records)}** | **{total_right}** | "
        f"**{total_suspects}** | **{total_structure}** |"
    )
    lines += [
        "",
        "## Pages",
        "",
        "| # | Difficulty | Book | Page | Kind | Expected kinds | Kind right | "
        "Suspects | Structure | Review |",
        "|--:|:-----------|:-----|-----:|:-----|:---------------|:-----------|"
        "---------:|----------:|:-------|",
    ]
    for record in records:
        entry = record["entry"]
        page_number = record["page"]
        result = record["result"]
        kinds = entry.get("kinds") or []
        expected = ", ".join(kinds)
        if result is None:
            lines.append(
                f"| {record['index']} | {entry.get('type', '')} | "
                f"{entry.get('book', '')} | {page_number} | missing | {expected} | "
                "no | 0 | 0 | missing |"
            )
            continue
        kind = result.get("kind", "")
        right = "yes" if kind in kinds else "no"
        suspects = len(result.get("suspects") or [])
        structure = len(result.get("structure") or [])
        link = f"[{record['filename']}]({record['filename']})"
        lines.append(
            f"| {record['index']} | {entry.get('type', '')} | "
            f"{entry.get('book', '')} | {page_number} | {kind} | {expected} | "
            f"{right} | {suspects} | {structure} | {link} |"
        )
    lines.append("")
    _write_text(review_dir / "00-summary.md", "\n".join(lines))


def _book_page_reasons(records, report):
    reasons = {}
    for item in report.get("removed_pages") or []:
        reasons.setdefault(int(item["page"]), set()).add("removed")
    for page_number, result in records.items():
        if result.get("suspects"):
            reasons.setdefault(int(page_number), set()).add("suspect")
        if result.get("structure"):
            reasons.setdefault(int(page_number), set()).add("structure")
    for page_number in report.get("full_page_figures") or []:
        reasons.setdefault(int(page_number), set()).add("full-figure")
    return reasons


def _book_page_markdown(book_title, page_number, reasons, result, image_link, markdown):
    kind = result.get("kind", "") if result else ""
    lines = [
        f"# Review: {book_title}, page {page_number}",
        "",
        f"- Book: {book_title}",
        f"- Page: {page_number}",
        f"- Reasons: {', '.join(sorted(reasons))}",
        f"- Model kind: `{kind}`",
        "",
        "## Why this page is in review",
        "",
        "\n".join(f"- {reason}" for reason in sorted(reasons)),
    ]
    suspects = result.get("suspects") or [] if result else []
    if suspects:
        lines += ["", "## Suspect words", "", _suspect_lines(suspects)]
    structure = result.get("structure") or [] if result else []
    if structure:
        lines += [
            "",
            "## Structure problems",
            "",
            "\n".join(f"- {problem}" for problem in structure),
        ]
    lines += [
        "",
        f"## Page image ({PAGE_DPI} dpi)",
        "",
        f"![Page {page_number}]({image_link})",
        "",
        "## Model Markdown",
        "",
        markdown,
        "",
    ]
    return "\n".join(lines)


def write_book_review(
    pdf,
    records,
    report,
    output_dir,
    *,
    title=None,
    step="s5",
    log=None,
):
    """Write review pages for a converted book, with a step prefix.

    records maps page numbers to the page JSON objects.
    """
    output_dir = Path(output_dir)
    review_dir = output_dir / "review"
    images_dir = review_dir / "images"
    review_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)
    for old in review_dir.glob(f"{step}-*.md"):
        old.unlink()
    for old in images_dir.glob(f"{step}-*"):
        old.unlink()
    book_title = title or output_dir.name
    slug = _slug(book_title)
    reasons_by_page = _book_page_reasons(records, report)
    ordered_pages = sorted(reasons_by_page)
    records_written = []
    for index, page_number in enumerate(ordered_pages, start=1):
        reasons = reasons_by_page[page_number]
        result = records.get(page_number)
        reason_part = "-".join(sorted(reasons))
        stem = f"{step}-{index:02d}-{slug}-{page_number:04d}-{reason_part}"
        filename = f"{stem}.md"
        image_name = f"{stem}-page.png"
        page_image_link = f"images/{image_name}"
        page = pdf[page_number - 1]
        try:
            page_image = cut_figure(page, None, dpi=PAGE_DPI)
            _save_image(page_image, images_dir / image_name)
            markdown = (result.get("markdown") or "") if result else ""
            markdown = _replace_figures(page, markdown, images_dir, stem)
            markdown = escape_dollars(with_table_header(markdown))
        finally:
            page.close()
        content = _book_page_markdown(
            book_title, page_number, reasons, result, page_image_link, markdown
        )
        _write_text(review_dir / filename, content)
        records_written.append(
            {
                "index": index,
                "page": page_number,
                "reasons": sorted(reasons),
                "filename": filename,
                "kind": result.get("kind", "") if result else "",
            }
        )
    summary = [
        f"# Review summary — {book_title}",
        "",
        f"Pages in review: {len(records_written)}",
        "",
        "## Totals by reason",
        "",
        "| Reason | Pages |",
        "|:-------|------:|",
    ]
    for reason in ("suspect", "structure", "removed", "full-figure"):
        count = sum(1 for item in records_written if reason in item["reasons"])
        summary.append(f"| {reason} | {count} |")
    summary += [
        "",
        "## Pages",
        "",
        "| # | Page | Kind | Reasons | Review |",
        "|--:|-----:|:-----|:--------|:-------|",
    ]
    for item in records_written:
        link = f"[{item['filename']}]({item['filename']})"
        summary.append(
            f"| {item['index']} | {item['page']} | {item['kind']} | "
            f"{', '.join(item['reasons'])} | {link} |"
        )
    summary.append("")
    _write_text(review_dir / f"{step}-00-summary.md", "\n".join(summary))
    if log is not None:
        log(f"{len(records_written)} review pages in {review_dir}")
    return review_dir


def write_review(list_path, find_pdf, root, log=None):
    """Write one Markdown file per benchmark page, plus 00-summary.md.

    list_path is the benchmark JSON list. find_pdf maps a book fragment to a
    PDF file. root is the repository root. The review files go under
    outputs/_bench/<list>/review/.
    """
    list_path = Path(list_path)
    root = Path(root)
    entries = json.loads(list_path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError(f"{list_path} is not a JSON list")
    base_dir = root / "outputs" / "_bench" / list_path.stem
    pages_dir = base_dir / "pages"
    review_dir = base_dir / "review"
    images_dir = review_dir / "images"
    review_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)

    records = []
    documents = {}
    index = 0
    try:
        for entry in entries:
            book = entry.get("book")
            if not isinstance(book, str) or not book:
                raise ValueError("a benchmark entry has no book")
            pdf_path = find_pdf(book)
            for value in entry.get("pages") or []:
                index += 1
                page_number = int(value)
                result_path = pages_dir / f"{book}-{page_number}.json"
                record = {
                    "index": index,
                    "entry": entry,
                    "page": page_number,
                    "result": None,
                    "filename": None,
                    "right": False,
                }
                records.append(record)
                if not result_path.exists():
                    continue
                result = json.loads(result_path.read_text(encoding="utf-8"))
                record["result"] = result
                kinds = entry.get("kinds") or []
                record["right"] = result.get("kind") in kinds
                slug = _slug(book)
                stem = f"{index:02d}-{slug}-{page_number}"
                filename = f"{stem}.md"
                record["filename"] = filename
                image_name = f"{stem}-page.png"
                page_image_link = f"images/{image_name}"
                if pdf_path not in documents:
                    documents[pdf_path] = pdfium.PdfDocument(str(pdf_path))
                pdf = documents[pdf_path]
                page = pdf[page_number - 1]
                try:
                    page_image = cut_figure(page, None, dpi=PAGE_DPI)
                    _save_image(page_image, images_dir / image_name)
                    markdown = result.get("markdown") or ""
                    markdown = _replace_figures(page, markdown, images_dir, stem)
                    markdown = escape_dollars(with_table_header(markdown))
                finally:
                    page.close()
                content = _page_markdown(
                    entry, page_number, result, page_image_link, markdown
                )
                _write_text(review_dir / filename, content)
    finally:
        for pdf in documents.values():
            pdf.close()

    missing = [record for record in records if record["result"] is None]
    _write_summary(review_dir, list_path, list_path.stem, records, missing)
    if log is not None:
        log(
            f"{len(records) - len(missing)} review pages and 00-summary.md "
            f"in {review_dir}"
        )
    return review_dir
