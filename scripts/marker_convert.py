#!/usr/bin/env python3
"""Run marker_single with the project's processors and blank-page workaround.

Marker 2.2.1 leaves `page.children` as None for a page without detected
blocks in the Indra path. SectionHeaderProcessor then fails on
`for block in page.children`. Remove this wrapper when Marker fixes it.
"""

import os
import sys
from pathlib import Path

from marker.builders.document import DocumentBuilder
from marker.processors.blockquote import BlockquoteProcessor
from marker.processors.marginalia import MarginaliaProcessor
from marker.scripts.convert_single import convert_single_cli

from marker_inline_formatting import InlineFormattingProcessor
from marker_processors import (
    ContinuationAwareMarginaliaProcessor,
    EmbeddedPictureProcessor,
    EpigraphAttributionProcessor,
    ImprovedBlockquoteProcessor,
    OrnamentSeparatorProcessor,
    ParagraphContinuationProcessor,
    SingleParagraphListProcessor,
)

_original_call = DocumentBuilder.__call__


def _call(self, *args, **kwargs):
    document = _original_call(self, *args, **kwargs)
    for page in document.pages:
        if page.children is None:
            page.children = []
    return document


DocumentBuilder.__call__ = _call


def _wrap_blockquote_html(block_cls):
    original = block_cls.assemble_html

    def assemble_html(
        self, document, child_blocks, parent_structure, block_config=None
    ):
        html = original(self, document, child_blocks, parent_structure, block_config)
        if self.html and self.blockquote and html:
            prefix = "<blockquote>" * self.blockquote_level
            suffix = "</blockquote>" * self.blockquote_level
            return f"{prefix}{html}{suffix}"
        return html

    block_cls.assemble_html = assemble_html


def _wrap_section_header_blockquote():
    from marker.schema.blocks.sectionheader import SectionHeader

    original = SectionHeader.assemble_html

    def assemble_html(
        self, document, child_blocks, parent_structure, block_config=None
    ):
        html = original(self, document, child_blocks, parent_structure, block_config)
        if getattr(self, "blockquote", False) and html:
            level = getattr(self, "blockquote_level", 1) or 1
            return f"{'<blockquote>' * level}{html}{'</blockquote>' * level}"
        return html

    SectionHeader.assemble_html = assemble_html


def _wrap_fast_progress():
    from marker.ocr.indra import IndraRecognitionPredictor

    try:
        from indra_ocr import Converter
    except Exception:
        return

    progress = {"done": 0, "total": 0}
    original_convert = IndraRecognitionPredictor.convert_pdf_pages
    original_pdf_page = Converter.pdf_page

    def convert_pdf_pages(self, filepath, page_ids, force_ocr=False):
        total = len(page_ids)
        progress.update(done=0, total=total)
        print(
            f"[marker] OCR: 0/{total} page(s)",
            file=sys.stderr,
            flush=True,
        )
        try:
            return original_convert(
                self, filepath, page_ids, force_ocr=force_ocr
            )
        finally:
            progress.update(done=0, total=0)

    def pdf_page(self, *args, **kwargs):
        result = original_pdf_page(self, *args, **kwargs)
        total = progress["total"]
        if total:
            progress["done"] += 1
            done = progress["done"]
            if done == total or done % 10 == 0 or total <= 20:
                print(
                    f"[marker] OCR: {done}/{total} page(s)",
                    file=sys.stderr,
                    flush=True,
                )
        return result

    IndraRecognitionPredictor.convert_pdf_pages = convert_pdf_pages
    Converter.pdf_page = pdf_page


def _use_improved_processors():
    if "--processors" in sys.argv or "--converter_cls" in sys.argv:
        return

    from marker.converters.pdf import PdfConverter
    from marker.processors.table import TableProcessor

    from marker_footnotes import FootnoteCollectorProcessor

    use_llm = os.environ.get("MARKER_LLM_QUOTES") == "1"
    if use_llm:
        from marker_llm_quotes import ContextualBlockquoteProcessor

    classes = [EmbeddedPictureProcessor, InlineFormattingProcessor]
    for cls in PdfConverter.default_processors:
        if cls is BlockquoteProcessor:
            classes.append(ImprovedBlockquoteProcessor)
            classes.append(EpigraphAttributionProcessor)
            if use_llm:
                classes.append(ContextualBlockquoteProcessor)
        elif cls is MarginaliaProcessor:
            classes.append(ContinuationAwareMarginaliaProcessor)
        elif cls is TableProcessor:
            classes.append(OrnamentSeparatorProcessor)
            classes.append(cls)
        else:
            classes.append(cls)
    classes.append(FootnoteCollectorProcessor)
    classes.append(ParagraphContinuationProcessor)
    classes.append(SingleParagraphListProcessor)

    sys.argv += [
        "--processors",
        ",".join(f"{cls.__module__}.{cls.__qualname__}" for cls in classes),
    ]


def _arg_value(name):
    for index, arg in enumerate(sys.argv):
        if arg == name and index + 1 < len(sys.argv):
            return sys.argv[index + 1]
        if arg.startswith(f"{name}="):
            return arg.split("=", 1)[1]
    return None


def _parse_page_range(value):
    pages = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            pages.extend(range(int(start), int(end) + 1))
        else:
            pages.append(int(part))
    return pages


def _normalize_footnotes():
    import json

    from footnote_normalizer import detect_pdf_footnote_calls, normalize_footnotes
    from marker_footnotes import COLLECTED_NOTES

    if not COLLECTED_NOTES:
        return

    output_dir = _arg_value("--output_dir")
    if not output_dir or len(sys.argv) < 2:
        return

    input_path = sys.argv[1]
    stem = Path(input_path).stem
    markdown_path = Path(output_dir) / stem / f"{stem}.md"
    if not markdown_path.exists():
        return

    page_range = _arg_value("--page_range") or _arg_value("--page-range")
    page_indices = _parse_page_range(page_range) if page_range else None
    calls = detect_pdf_footnote_calls(input_path, page_indices)
    markdown = markdown_path.read_text(encoding="utf-8")
    normalized, report = normalize_footnotes(
        markdown, calls, list(COLLECTED_NOTES)
    )
    if (
        os.environ.get("MARKER_LLM_QUOTES") == "1"
        and any(call.get("ocr_one") for call in calls)
        and report.get("unmatched_notes")
    ):
        from marker_llm_footnotes import resolve_unmatched_notes

        try:
            normalized, report, llm_report = resolve_unmatched_notes(
                normalized, report, input_path, output_dir
            )
            if llm_report is not None:
                record_path = markdown_path.with_name(
                    f"{stem}_llm_footnotes.json"
                )
                record_path.write_text(
                    json.dumps(llm_report, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
        except Exception as error:
            print(
                f"[marker-llm] footnotes resolution skipped: {error}",
                file=sys.stderr,
                flush=True,
            )
    markdown_path.write_text(normalized, encoding="utf-8")
    report_path = markdown_path.with_name(f"{stem}_footnotes.json")
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"[marker] footnotes: {len(report['converted'])} converted",
        file=sys.stderr,
        flush=True,
    )


def _normalize_markdown():
    from markdown_normalizer import normalize_markdown

    output_dir = _arg_value("--output_dir")
    if not output_dir or len(sys.argv) < 2:
        return

    input_path = sys.argv[1]
    stem = Path(input_path).stem
    markdown_path = Path(output_dir) / stem / f"{stem}.md"
    if not markdown_path.exists():
        return

    markdown = markdown_path.read_text(encoding="utf-8")
    normalized, report = normalize_markdown(markdown)
    if normalized == markdown:
        return
    markdown_path.write_text(normalized, encoding="utf-8")
    print(
        "[marker] markdown: "
        f"{report['chapters_merged']} heading(s) merged, "
        f"{report['separators']} separator(s) converted, "
        f"{report['superscripts_repaired']} superscript(s) repaired, "
        f"{report['quoted_headings_bolded']} quoted heading(s) bolded, "
        f"{report['uppercase_headings_lowercased']} uppercase heading(s) lowercased, "
        f"{report['false_headings_demoted']} false heading(s) demoted, "
        f"{report['leadin_labels_bolded']} lead-in label(s) bolded, "
        f"{report['speaker_labels_bolded']} speaker label(s) bolded, "
        f"{report['sections_demoted']} section(s) demoted, "
        f"{report['subtitles_promoted']} subtitle(s) promoted, "
        f"{report['attributions_normalized']} attribution(s) normalized, "
        f"{report['blockquote_paragraphs_merged']} blockquote paragraph(s) merged",
        file=sys.stderr,
        flush=True,
    )


def _resolve_llm_tables():
    if os.environ.get("MARKER_LLM_TABLES") != "1":
        return

    output_dir = _arg_value("--output_dir")
    if not output_dir or len(sys.argv) < 2:
        return

    import json

    from marker_llm_tables import resolve_table_fixes

    input_path = sys.argv[1]
    stem = Path(input_path).stem
    markdown_path = Path(output_dir) / stem / f"{stem}.md"
    if not markdown_path.exists():
        return

    try:
        markdown = markdown_path.read_text(encoding="utf-8")
        normalized, report = resolve_table_fixes(markdown, input_path)
        if normalized != markdown:
            markdown_path.write_text(normalized, encoding="utf-8")
        if report is not None:
            record_path = markdown_path.with_name(
                f"{stem}_llm_tables.json"
            )
            record_path.write_text(
                json.dumps(report, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(
                "[marker-llm] tables: "
                f"{len(report['fixes'])} cell(s) fixed",
                file=sys.stderr,
                flush=True,
            )
    except Exception as error:
        print(
            f"[marker-llm] tables resolution skipped: {error}",
            file=sys.stderr,
            flush=True,
        )


def _cleanup_markdown():
    if os.environ.get("MARKER_LLM_CLEANUP") != "1":
        return

    output_dir = _arg_value("--output_dir")
    if not output_dir or len(sys.argv) < 2:
        return

    from marker_llm_cleanup import cleanup_markdown_file

    input_path = sys.argv[1]
    stem = Path(input_path).stem
    markdown_path = Path(output_dir) / stem / f"{stem}.md"
    if not markdown_path.exists():
        return

    try:
        cleanup_markdown_file(markdown_path, input_path)
    except Exception as error:
        print(
            f"[marker-llm] cleanup skipped: {error}",
            file=sys.stderr,
            flush=True,
        )


def _restore_outline_hierarchy():
    output_dir = _arg_value("--output_dir")
    if not output_dir or len(sys.argv) < 2:
        return

    from outline_structure import apply_outline_structure_file

    input_path = sys.argv[1]
    stem = Path(input_path).stem
    markdown_path = Path(output_dir) / stem / f"{stem}.md"
    if not markdown_path.exists():
        return

    report = apply_outline_structure_file(markdown_path, input_path)
    if report["outline_empty"]:
        print(
            f"[marker] outline: no PDF bookmarks in {Path(input_path).name}; "
            "hierarchy unchanged",
            file=sys.stderr,
            flush=True,
        )
        return
    print(
        "[marker] outline: "
        f"{report['matched_count']}/{report['outline_entries']} bookmark(s) matched, "
        f"{report['merged_groups']} heading group(s) merged, "
        f"{len(report['unmatched_headings'])} heading(s) unmatched",
        file=sys.stderr,
        flush=True,
    )


def _apply_typography():
    output_dir = _arg_value("--output_dir")
    if not output_dir or len(sys.argv) < 2:
        return

    from french_typography import normalize_markdown_typography

    input_path = sys.argv[1]
    stem = Path(input_path).stem
    markdown_path = Path(output_dir) / stem / f"{stem}.md"
    if not markdown_path.exists():
        return

    markdown = markdown_path.read_text(encoding="utf-8")
    normalized, count = normalize_markdown_typography(markdown)
    if normalized == markdown:
        return
    markdown_path.write_text(normalized, encoding="utf-8")
    print(
        f"[marker] typography: French rules applied ({count} change(s))",
        file=sys.stderr,
        flush=True,
    )


def _write_llm_record():
    if os.environ.get("MARKER_LLM_QUOTES") != "1":
        return
    output_dir = _arg_value("--output_dir")
    if not output_dir or len(sys.argv) < 2:
        return

    from marker_llm_quotes import write_run_record

    try:
        write_run_record(output_dir, sys.argv[1])
    except Exception as error:
        print(f"marker-llm: could not write run record: {error}", file=sys.stderr)


if __name__ == "__main__":
    from marker.schema.blocks.inlinemath import InlineMath
    from marker.schema.blocks.text import Text
    from marker.schema.groups.list import ListGroup

    _wrap_blockquote_html(Text)
    _wrap_blockquote_html(InlineMath)
    _wrap_blockquote_html(ListGroup)
    _wrap_section_header_blockquote()
    _wrap_fast_progress()
    _use_improved_processors()
    try:
        if len(sys.argv) > 1:
            print(
                f"[marker] converting {Path(sys.argv[1]).name}",
                file=sys.stderr,
                flush=True,
            )
        convert_single_cli()
    finally:
        print("[marker] post-processing", file=sys.stderr, flush=True)
        _normalize_footnotes()
        _normalize_markdown()
        _resolve_llm_tables()
        _cleanup_markdown()
        _restore_outline_hierarchy()
        _apply_typography()
        _write_llm_record()
