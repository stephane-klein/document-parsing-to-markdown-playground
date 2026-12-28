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


_INLINE_NOTE_STRONG_RE = re.compile(
    r"\b(?:Ibid\b|op\.\s*(?:cit|cil|cif)\b|\bCf\b|\bVoir\b|\bp\.\s*\d"
    r"|\bn[°o]\s*\d)|https?\s*://|www\.",
    re.IGNORECASE,
)


def _looks_like_inline_note_content(content):
    if not content or len(content) > 360:
        return False
    if content[0] in "».,;:!?)]":
        return False
    if not (content[0].isupper() or content[0] in "[«"):
        return False
    if "%" in content:
        return False
    if _INLINE_NOTE_STRONG_RE.search(content):
        return True
    return content.endswith(".") and len(content) <= 140


def _find_inline_note_tail(text):
    matches = list(
        re.finditer(r"(?:(?<=\s)|^)(?P<number>[1-9]\d?)\.\s+", text)
    )
    for match in reversed(matches):
        start = match.start()
        prefix = text[:start].strip()
        tail = text[start:].strip()
        content = text[match.end() :].strip()
        if not prefix or len(tail) > 360:
            continue
        if _looks_like_inline_note_content(content):
            return start, match.group("number"), tail
    return None


def _html_to_markdown_text(raw):
    if not raw:
        return ""
    text = re.sub(r"<em\b[^>]*>", "<i>", raw, flags=re.IGNORECASE)
    text = re.sub(r"</em>", "</i>", text, flags=re.IGNORECASE)
    text = re.sub(r"<strong\b[^>]*>", "<b>", text, flags=re.IGNORECASE)
    text = re.sub(r"</strong>", "</b>", text, flags=re.IGNORECASE)
    for tag in ("i", "b"):
        pattern = re.compile(
            rf"<{tag}>([^<>]*)</{tag}>\s*<{tag}>([^<>]*)</{tag}>",
            re.IGNORECASE,
        )
        while pattern.search(text):
            text = pattern.sub(rf"<{tag}>\1 \2</{tag}>", text)
    text = re.sub(r"<i>|</i>", "*", text, flags=re.IGNORECASE)
    text = re.sub(r"<b>|</b>", "**", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class FootnoteCollectorProcessor(BaseProcessor):
    """Collect footnote blocks and inline footnote definitions."""

    def __init__(self, config):
        super().__init__(config)

    def __call__(self, document: Document):
        COLLECTED_NOTES.clear()
        pdf = pdfium.PdfDocument(document.filepath)
        blocks = []
        page_body_heights = {}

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
                block_top = min(ys)
                block_bottom = max(ys)
                height = median_char_height_in_marker_box(
                    chars,
                    page_height,
                    min(xs),
                    block_top,
                    max(xs),
                    block_bottom,
                )
                if height is None:
                    continue
                inline_note = None
                if (
                    block.block_type == BlockTypes.Text
                    and page_height > 0
                    and block_bottom >= 0.70 * page_height
                ):
                    tail = _find_inline_note_tail(text)
                    if tail is not None:
                        _start, raw_number, note_text = tail
                        number = (
                            1 if raw_number in ("l", "I") else int(raw_number)
                        )
                        inline_note = {
                            "number": str(number),
                            "text": note_text,
                            "page": page.page_id + 1,
                            "inline": True,
                        }
                blocks.append(
                    (
                        page,
                        block,
                        text,
                        height,
                        block_top,
                        block_bottom,
                        page_height,
                        inline_note,
                    )
                )
                if block.block_type == BlockTypes.Text:
                    page_body_heights[page.page_id] = max(
                        page_body_heights.get(page.page_id, 0.0),
                        height,
                    )

        if not blocks:
            return

        heights = sorted(item[3] for item in blocks)
        body_height = heights[int(0.75 * (len(heights) - 1))]
        if body_height <= 0:
            return

        last_note_by_page = {}
        active_note = None
        active_note_page = None
        active_note_height = None
        for (
            page,
            block,
            text,
            height,
            block_top,
            block_bottom,
            page_height,
            inline_note,
        ) in blocks:
            if inline_note is not None:
                COLLECTED_NOTES.append(inline_note)
                last_note_by_page[page.page_id] = int(inline_note["number"])
            if (
                active_note is not None
                and active_note_page is not None
                and page.page_id > active_note_page + 1
            ):
                active_note = None
                active_note_page = None
                active_note_height = None
            page_body_height = page_body_heights.get(page.page_id, body_height)
            is_note_small = height <= 0.85 * body_height
            is_continuation_small = height <= 0.85 * page_body_height
            is_bottom_note = (
                block.block_type in (BlockTypes.Text, BlockTypes.Footnote)
                and page_height > 0
                and block_top >= 0.66 * page_height
                and block_bottom <= page_height
                and height <= 1.35 * body_height
            )
            match = re.match(r"^\s*(\d+|[lI])[.)]\s+", text)
            if match:
                raw_number = match.group(1)
                number = 1 if raw_number in ("l", "I") else int(raw_number)
                is_labeled_footnote = block.block_type == BlockTypes.Footnote
                continues_sequence = (
                    last_note_by_page.get(page.page_id) == number - 1
                )
                if (
                    is_labeled_footnote
                    or is_note_small
                    or continues_sequence
                    or is_bottom_note
                ):
                    last_note_by_page[page.page_id] = number
                    active_note = {
                        "number": raw_number,
                        "text": text,
                        "page": page.page_id + 1,
                    }
                    COLLECTED_NOTES.append(active_note)
                    active_note_page = page.page_id
                    active_note_height = height
                continue
            if (
                active_note is not None
                and active_note_height is not None
                and block.block_type in (BlockTypes.Text, BlockTypes.Footnote)
                and (
                    (
                        is_continuation_small
                        and height <= 1.15 * active_note_height
                    )
                    or (
                        block.block_type == BlockTypes.Footnote
                        and page.page_id <= active_note_page + 1
                    )
                )
            ):
                continuation = _html_to_markdown_text(
                    getattr(block, "html", None) or ""
                )
                if continuation:
                    active_note.setdefault("continuations", []).append(
                        continuation
                    )
                active_note_page = page.page_id
                block.ignore_for_output = True
