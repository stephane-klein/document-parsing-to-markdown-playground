"""Restore PDF bold and italic tags in Marker fast-mode block HTML.

Marker's fast Indra path builds blocks from the PDF text layer but emits plain
HTML paragraphs. The PDF spans still carry font names and flags. This
processor aligns those styled spans with each block's HTML text and wraps the
matching ranges in <b> and <i> before Marker renders the Markdown.
"""

import html as html_lib
import re
import unicodedata
from difflib import SequenceMatcher

from marker.processors import BaseProcessor
from marker.schema import BlockTypes

_TAG_RE = re.compile(r"<[^>\n]{1,200}>")
_ENTITY_RE = re.compile(r"&(?:[A-Za-z][A-Za-z0-9]+|#\d+|#x[0-9A-Fa-f]+);")
_TEXT_BLOCK_TYPES = (
    BlockTypes.Text,
    BlockTypes.TextInlineMath,
    BlockTypes.ListGroup,
    BlockTypes.Footnote,
    BlockTypes.Caption,
)


def _normalize_char(char):
    if char in ("œ", "Œ"):
        return "oe"
    if char in ("æ", "Æ"):
        return "ae"
    if char.isspace():
        return " "
    result = []
    for part in unicodedata.normalize("NFKD", char):
        if unicodedata.combining(part):
            continue
        part = part.lower()
        if part in ("’", "‘", "`"):
            part = "'"
        elif part in ("“", "”"):
            part = '"'
        elif part in ("–", "—", "−"):
            part = "-"
        if part and part.isprintable():
            result.append(part)
    return "".join(result)


def _push_chars(chars, styles, starts, ends, text, style, start, end):
    for char in text:
        for normalized in _normalize_char(char):
            if not normalized:
                continue
            if normalized == " " and chars and chars[-1] == " ":
                continue
            chars.append(normalized)
            styles.append(style)
            starts.append(start)
            ends.append(end)


def _html_sequence(html):
    chars = []
    styles = []
    starts = []
    ends = []
    index = 0
    while index < len(html):
        if html[index] == "<":
            match = _TAG_RE.match(html, index)
            if match:
                index = match.end()
                continue
        if html[index] == "&":
            match = _ENTITY_RE.match(html, index)
            if match:
                text = html_lib.unescape(match.group(0))
                _push_chars(
                    chars, styles, starts, ends, text, "", index, match.end()
                )
                index = match.end()
                continue
        _push_chars(
            chars,
            styles,
            starts,
            ends,
            html[index],
            "",
            index,
            index + 1,
        )
        index += 1
    return chars, styles, starts, ends


def _pdf_style_sequence(page, bbox):
    pdftext = getattr(page, "pdftext_page", None)
    if not pdftext:
        return [], []
    left, top, right, bottom = bbox
    chars = []
    styles = []
    for block in pdftext.get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                span_bbox = span.get("bbox")
                if not span_bbox or len(span_bbox) != 4:
                    continue
                center_x = (span_bbox[0] + span_bbox[2]) / 2
                center_y = (span_bbox[1] + span_bbox[3]) / 2
                if not (
                    left - 2 <= center_x <= right + 2
                    and top - 2 <= center_y <= bottom + 2
                ):
                    continue
                font = span.get("font") or {}
                name = (font.get("name") or "").lower()
                flags = font.get("flags") or 0
                bold = "bold" in name or bool(flags & (1 << 18))
                italic = "ital" in name or bool(flags & (1 << 6))
                style = ("b" if bold else "") + ("i" if italic else "")
                text = span.get("text") or ""
                for char in text:
                    for normalized in _normalize_char(char):
                        if not normalized:
                            continue
                        if normalized == " " and chars and chars[-1] == " ":
                            continue
                        chars.append(normalized)
                        styles.append(style)
    return chars, styles


def _apply_block_styles(block, page):
    html = getattr(block, "html", None)
    if not html or not block.polygon:
        return 0
    pdf_chars, pdf_styles = _pdf_style_sequence(page, block.polygon.bbox)
    if not pdf_chars:
        return 0

    html_chars, _, starts, ends = _html_sequence(html)
    if not html_chars:
        return 0

    matcher = SequenceMatcher(
        None, html_chars, pdf_chars, autojunk=False
    )
    html_styles = [""] * len(html_chars)
    matched = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            continue
        matched += i2 - i1
        for offset in range(i2 - i1):
            style = pdf_styles[j1 + offset]
            if style:
                html_styles[i1 + offset] = style

    if not pdf_chars or matched < max(1, int(0.5 * len(pdf_chars))):
        return 0

    runs = []
    index = 0
    while index < len(html_chars):
        if not html_styles[index]:
            index += 1
            continue
        style = html_styles[index]
        start = starts[index]
        end = ends[index]
        cursor = index + 1
        while cursor < len(html_chars):
            if html_styles[cursor] != style:
                break
            if starts[cursor] > end:
                break
            end = max(end, ends[cursor])
            cursor += 1
        if html[start:end].strip():
            runs.append((start, end, style))
        index = cursor

    if not runs:
        return 0
    for start, end, style in reversed(runs):
        inner = html[start:end]
        if "b" in style and "i" in style:
            tagged = f"<b><i>{inner}</i></b>"
        elif "b" in style:
            tagged = f"<b>{inner}</b>"
        else:
            tagged = f"<i>{inner}</i>"
        html = html[:start] + tagged + html[end:]
    block.html = html
    return len(runs)


class InlineFormattingProcessor(BaseProcessor):
    """Restore bold and italic from PDF font spans in fast-mode blocks."""

    def __init__(self, config=None):
        super().__init__(config)

    def __call__(self, document):
        total = 0
        for page in document.pages:
            if page.text_extraction_method == "surya":
                continue
            for block in page.structure_blocks(document):
                if (
                    block is None
                    or block.removed
                    or block.ignore_for_output
                    or block.block_type not in _TEXT_BLOCK_TYPES
                ):
                    continue
                total += _apply_block_styles(block, page)
        if total:
            print(
                f"[marker] inline styles: {total} styled span(s) restored",
                flush=True,
            )
