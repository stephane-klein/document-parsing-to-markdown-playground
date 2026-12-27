#!/usr/bin/env python3
import argparse
import json
import os
import re
import sys
from pathlib import Path

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, ScriptPositionOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc import DocItemLabel, ImageRefMode
from docling_core.types.doc.document import FormattingFallbackMode

from footnote_normalizer import detect_pdf_footnote_calls, normalize_footnotes


def parse_page_range(value):
    if value is None:
        return None
    value = value.strip()
    if "-" in value:
        start, end = value.split("-", 1)
        return int(start), int(end)
    page = int(value)
    return page, page


def main():
    parser = argparse.ArgumentParser(
        description="Convert a PDF with Docling and normalize its footnotes."
    )
    parser.add_argument("input")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--page-range")
    parser.add_argument(
        "--ocr", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument(
        "--tables", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument(
        "--heading-hierarchy",
        action=argparse.BooleanOptionalAction,
        default=False,
    )
    args = parser.parse_args()

    input_path = Path(args.input).resolve()
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = input_path.stem

    pipeline_options = PdfPipelineOptions()
    pipeline_options.script_position_options = ScriptPositionOptions(enabled=True)
    pipeline_options.do_ocr = args.ocr
    pipeline_options.do_table_structure = args.tables
    pipeline_options.heading_hierarchy_options.enabled = args.heading_hierarchy
    pipeline_options.generate_picture_images = True
    pipeline_options.images_scale = 2

    converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
        }
    )
    page_range = parse_page_range(args.page_range)
    convert_kwargs = {}
    if page_range is not None:
        convert_kwargs["page_range"] = page_range
    result = converter.convert(input_path, **convert_kwargs)
    document = result.document

    page_indices = [page_no - 1 for page_no in sorted(document.pages.keys())]

    notes = []
    for item, _level in document.iterate_items():
        if getattr(item, "label", None) != DocItemLabel.FOOTNOTE:
            continue
        text = (item.text or "").strip()
        match = re.match(r"^\s*(\d+)[.)]\s+", text)
        if not match:
            continue
        page_no = item.prov[0].page_no if item.prov else None
        notes.append(
            {"number": match.group(1), "text": text, "page": page_no}
        )

    previous_cwd = os.getcwd()
    os.chdir(output_dir)
    try:
        document.save_as_markdown(
            Path(f"{stem}.md"),
            image_mode=ImageRefMode.REFERENCED,
            formatting_fallback_mode=FormattingFallbackMode.HTML,
        )
    finally:
        os.chdir(previous_cwd)

    markdown_path = output_dir / f"{stem}.md"
    markdown = markdown_path.read_text(encoding="utf-8")
    calls = detect_pdf_footnote_calls(input_path, page_indices)
    normalized, report = normalize_footnotes(markdown, calls, notes)
    markdown_path.write_text(normalized, encoding="utf-8")
    report_path = markdown_path.with_name(f"{stem}_footnotes.json")
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"[docling] footnotes: {len(report['converted'])} converted",
        file=sys.stderr,
        flush=True,
    )


if __name__ == "__main__":
    main()
