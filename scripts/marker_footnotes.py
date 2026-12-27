import re

import pypdfium2 as pdfium
from marker.processors import BaseProcessor
from marker.schema import BlockTypes
from marker.schema.document import Document

from footnote_normalizer import (
    clean_html_text,
    median_char_height_in_marker_box,
    page_char_records,
)

COLLECTED_NOTES = []


class FootnoteCollectorProcessor(BaseProcessor):
    """Collect numbered, small-font footnote blocks from the Marker document."""

    def __init__(self, config):
        super().__init__(config)

    def __call__(self, document: Document):
        COLLECTED_NOTES.clear()
        pdf = pdfium.PdfDocument(document.filepath)
        blocks = []

        for page in document.pages:
            textpage = pdf[page.page_id].get_textpage()
            chars = page_char_records(textpage)
            _width, page_height = pdf[page.page_id].get_size()

            for block in page.contained_blocks(
                document,
                (
                    BlockTypes.Text,
                    BlockTypes.Footnote,
                    BlockTypes.SectionHeader,
                ),
            ):
                if block.ignore_for_output:
                    continue
                text = clean_html_text(
                    getattr(block, "html", None) or ""
                )
                if not text:
                    try:
                        text = clean_html_text(block.raw_text(document))
                    except Exception:
                        text = ""
                if not text:
                    continue
                points = block.polygon.polygon
                xs = [point[0] for point in points]
                ys = [point[1] for point in points]
                height = median_char_height_in_marker_box(
                    chars,
                    page_height,
                    min(xs),
                    min(ys),
                    max(xs),
                    max(ys),
                )
                if height is None:
                    continue
                blocks.append((page, block, text, height))

        if not blocks:
            return

        heights = sorted(item[3] for item in blocks)
        body_height = heights[int(0.75 * (len(heights) - 1))]
        if body_height <= 0:
            return

        last_note_by_page = {}
        for page, block, text, height in blocks:
            match = re.match(r"^\s*(\d+)[.)]\s+", text)
            if not match:
                continue
            number = int(match.group(1))
            is_labeled_footnote = block.block_type == BlockTypes.Footnote
            continues_sequence = (
                last_note_by_page.get(page.page_id) == number - 1
            )
            if (
                is_labeled_footnote
                or height <= 0.85 * body_height
                or continues_sequence
            ):
                last_note_by_page[page.page_id] = number
                COLLECTED_NOTES.append(
                    {
                        "number": match.group(1),
                        "text": text,
                        "page": page.page_id + 1,
                    }
                )
