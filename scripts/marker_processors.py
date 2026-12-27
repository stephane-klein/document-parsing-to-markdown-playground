import re
from collections import Counter
from typing import Annotated

from marker.processors import BaseProcessor
from marker.processors.blockquote import BlockquoteProcessor
from marker.processors.marginalia import MarginaliaProcessor
from marker.schema import BlockTypes
from marker.schema.blocks import Text
from marker.schema.document import Document
from marker.schema.polygon import PolygonBox

from footnote_normalizer import clean_html_text


class ImprovedBlockquoteProcessor(BlockquoteProcessor):
    """Detect blockquotes relative to the document body margin.

    Marker's default processor only propagates between consecutive text blocks
    on the same page and needs line-structured blocks, which the Indra HTML
    path leaves empty. This keeps the default behavior and adds a pass that
    finds text blocks indented from the left body margin and aligned with the
    right body margin, including after a heading and across page breaks.
    """

    min_left_indent: Annotated[
        float,
        "Minimum left indentation from the body margin to mark a block as a quote.",
        "Expressed as a fraction of the text width.",
    ] = 0.06
    right_tolerance: Annotated[
        float,
        "Tolerance when matching a block right edge to the body right margin.",
        "Expressed as a fraction of the text width.",
    ] = 0.02
    min_width_ratio: Annotated[
        float,
        "Minimum block width to consider it a quote paragraph, as a fraction of the text width.",
    ] = 0.5

    def __call__(self, document: Document):
        super().__call__(document)

        blocks_by_page = []
        all_blocks = []
        for page in document.pages:
            page_blocks = [
                block
                for block in page.contained_blocks(document, self.block_types)
                if not block.ignore_for_output
            ]
            if page_blocks:
                blocks_by_page.append((page, page_blocks))
                all_blocks.extend(page_blocks)

        if not all_blocks:
            return

        left_counts = Counter(round(block.polygon.x_start) for block in all_blocks)
        min_count = max(2, round(len(all_blocks) * 0.02))
        common_lefts = [x for x, count in left_counts.items() if count >= min_count]
        if not common_lefts:
            return
        body_left = min(common_lefts)

        right_edges = []
        for page, page_blocks in blocks_by_page:
            margin_tolerance = 0.02 * page.polygon.width
            for block in page_blocks:
                if block.polygon.x_start <= body_left + margin_tolerance:
                    right_edges.append(block.polygon.x_end)

        if not right_edges:
            return

        body_right = max(right_edges)
        text_width = body_right - body_left
        if text_width <= 0:
            return

        for _page, page_blocks in blocks_by_page:
            candidates = set()
            strong = set()
            for block in page_blocks:
                indent = block.polygon.x_start - body_left
                if indent < self.min_left_indent * text_width:
                    continue
                if block.polygon.width < self.min_width_ratio * text_width:
                    continue
                candidates.add(block.id)
                if abs(block.polygon.x_end - body_right) <= self.right_tolerance * text_width:
                    strong.add(block.id)

            quote_ids = set(strong)
            changed = True
            while changed:
                changed = False
                for index, block in enumerate(page_blocks):
                    if block.id not in candidates or block.id in quote_ids:
                        continue
                    prev_quote = index > 0 and page_blocks[index - 1].id in quote_ids
                    next_quote = (
                        index + 1 < len(page_blocks)
                        and page_blocks[index + 1].id in quote_ids
                    )
                    if prev_quote or next_quote:
                        quote_ids.add(block.id)
                        changed = True

            for block in page_blocks:
                if block.id not in quote_ids:
                    continue
                if not block.blockquote:
                    block.blockquote = True
                    block.blockquote_level = 1


_TERMINAL_PUNCTUATION_RE = re.compile(r"[.!?…:][»”\"'’\)\]]*$|[»”]$")
_HYPHEN_END_RE = re.compile(r"[^\W_][-‐—¬]\s*$")
_PARAGRAPH_START_CHARS = "«(\"“‘'["


def _starts_continuation(text):
    stripped = text.lstrip(_PARAGRAPH_START_CHARS + " ")
    return bool(stripped) and (stripped[0].islower() or stripped[0].isdigit())


def _paragraph_inner_html(raw):
    match = re.match(r"^\s*<p\b[^>]*>(.*)</p>\s*$", raw or "", re.DOTALL)
    if match is None:
        return None
    return match.group(1)


def _is_page_continuation(prev_page, prev_block, page, block):
    text_block_types = (BlockTypes.Text, BlockTypes.TextInlineMath)
    if prev_block.block_type not in text_block_types:
        return False
    if block.block_type not in text_block_types:
        return False
    if prev_page.page_id == page.page_id:
        return False

    prev_height = prev_page.polygon.height
    next_height = page.polygon.height
    if prev_height <= 0 or next_height <= 0:
        return False
    if prev_block.polygon.y_end < 0.8 * prev_height:
        return False
    if block.polygon.y_start > 0.2 * next_height:
        return False

    prev_text = clean_html_text(getattr(prev_block, "html", None) or "")
    next_text = clean_html_text(getattr(block, "html", None) or "")
    if not prev_text or not next_text:
        return False
    if _TERMINAL_PUNCTUATION_RE.search(prev_text):
        return False
    return _starts_continuation(next_text)


class ContinuationAwareMarginaliaProcessor(MarginaliaProcessor):
    """Keep page-top paragraph continuations out of running headers."""

    def __init__(self, config):
        super().__init__(config)

    def __call__(self, document: Document):
        protected = []
        previous = None
        for page in document.pages:
            for block_id in page.structure or []:
                block = page.get_block(block_id)
                if block is None or block.removed or block.ignore_for_output:
                    continue
                if previous is not None:
                    prev_page, prev_block = previous
                    if _is_page_continuation(prev_page, prev_block, page, block):
                        protected.append(block)
                previous = (page, block)

        super().__call__(document)

        for block in protected:
            block.ignore_for_output = False


class ParagraphContinuationProcessor(BaseProcessor):
    """Join paragraphs split by a page break.

    Marker's TextProcessor marks continuations from line boxes. The Indra
    fast path leaves the line structure empty, so it cannot merge a paragraph
    that continues on the next page. This processor checks the last block on
    a page and the first block on the next page, and merges them when the
    text and the page geometry show a continuation.
    """

    def __init__(self, config):
        super().__init__(config)

    def _merge_blocks(self, prev_block, block):
        prev_html = getattr(prev_block, "html", None) or ""
        next_html = getattr(block, "html", None) or ""
        prev_match = re.match(
            r"^(\s*<p\b[^>]*>)(.*)(</p>\s*)$", prev_html, re.DOTALL
        )
        next_inner = _paragraph_inner_html(next_html)
        if prev_match is None or next_inner is None:
            return False

        prefix, prev_inner, suffix = prev_match.groups()
        prev_text = clean_html_text(prev_html)
        next_text = clean_html_text(next_html)
        if _HYPHEN_END_RE.search(prev_text):
            hyphen_match = re.search(r"[-‐—¬]\s*$", prev_inner)
            if hyphen_match is None:
                return False
            merged_inner = (
                prev_inner[: hyphen_match.start() + 1] + next_inner.lstrip()
            )
        else:
            merged_inner = prev_inner.rstrip() + " " + next_inner.lstrip()

        prev_block.html = prefix + merged_inner + suffix
        return True

    def __call__(self, document: Document):
        previous = None
        for page in document.pages:
            for block_id in page.structure or []:
                block = page.get_block(block_id)
                if block is None or block.removed or block.ignore_for_output:
                    continue
                if block.block_type == BlockTypes.Footnote:
                    continue
                if previous is not None:
                    prev_page, prev_block = previous
                    if _is_page_continuation(
                        prev_page, prev_block, page, block
                    ) and self._merge_blocks(prev_block, block):
                        block.ignore_for_output = True
                        continue
                previous = (page, block)


_SINGLE_LIST_MARKER_RE = re.compile(r"^[-–—•]\s+(.+)$")
_SENTENCE_END_RE = re.compile(r"[.!?…][»”\"')\]]*$")


class SingleParagraphListProcessor(BaseProcessor):
    """Turn a single unindented list-like paragraph back into a paragraph."""

    def __init__(self, config):
        super().__init__(config)

    def __call__(self, document: Document):
        for page in document.pages:
            page_blocks = [
                block
                for block in page.structure_blocks(document)
                if block is not None and not block.removed and not block.ignore_for_output
            ]
            body_lefts = [
                block.polygon.x_start
                for block in page_blocks
                if block.block_type == BlockTypes.Text
                and block.polygon.width > 0.2 * page.polygon.width
            ]
            if not body_lefts:
                continue
            body_left = min(body_lefts)
            tolerance = 0.02 * page.polygon.width

            for block in page_blocks:
                if block.block_type != BlockTypes.ListGroup:
                    continue
                html = getattr(block, "html", None) or ""
                if "<li" in html.lower() or "<ul" in html.lower():
                    continue
                text = clean_html_text(html)
                match = _SINGLE_LIST_MARKER_RE.match(text)
                if match is None:
                    continue
                if not _SENTENCE_END_RE.search(match.group(1)):
                    continue
                if block.polygon.x_start > body_left + tolerance:
                    continue
                block.html = f"<p>{match.group(1)}</p>"


def _pdftext_asterisk_boxes(page):
    pdftext = getattr(page, "pdftext_page", None)
    if not pdftext:
        return []

    width = pdftext.get("width") or page.polygon.width
    height = pdftext.get("height") or page.polygon.height
    stars = []
    for block in pdftext.get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                for char in span.get("chars", []) or []:
                    if char.get("char") != "*":
                        continue
                    bbox = char.get("bbox")
                    if bbox and len(bbox) == 4:
                        stars.append(list(bbox))

    groups = []
    margin = 15
    for box in stars:
        for group in groups:
            if not (
                box[2] < group[0] - margin
                or box[0] > group[2] + margin
                or box[3] < group[1] - margin
                or box[1] > group[3] + margin
            ):
                group[0] = min(group[0], box[0])
                group[1] = min(group[1], box[1])
                group[2] = max(group[2], box[2])
                group[3] = max(group[3], box[3])
                group[4] += 1
                break
        else:
            groups.append([box[0], box[1], box[2], box[3], 1])

    boxes = []
    for left, top, right, bottom, count in groups:
        if count < 2:
            continue
        center_x = (left + right) / 2
        if abs(center_x - width / 2) > 0.15 * width:
            continue
        if right - left > 0.15 * width or bottom - top > 0.08 * height:
            continue
        boxes.append((left, top, right, bottom))
    return boxes


class OrnamentSeparatorProcessor(BaseProcessor):
    """Insert asterisk ornaments that Marker's layout pass missed."""

    def __init__(self, config):
        super().__init__(config)

    def __call__(self, document: Document):
        for page in document.pages:
            ornament_boxes = _pdftext_asterisk_boxes(page)
            if not ornament_boxes:
                continue

            existing_boxes = [
                block.polygon.bbox
                for block in page.structure_blocks(document)
                if block is not None and not block.removed
            ]
            for left, top, right, bottom in ornament_boxes:
                if any(
                    left - 3 <= box[2]
                    and right + 3 >= box[0]
                    and top - 3 <= box[3]
                    and bottom + 3 >= box[1]
                    for box in existing_boxes
                ):
                    continue

                polygon = PolygonBox(
                    polygon=[
                        [left, top],
                        [right, top],
                        [right, bottom],
                        [left, bottom],
                    ]
                )
                block = page.add_block(Text, polygon)
                block.source = "heuristics"
                block.html = "<hr />"

                center_y = (top + bottom) / 2
                insert_at = len(page.structure)
                for index, block_id in enumerate(page.structure):
                    existing = page.get_block(block_id)
                    if existing is not None and existing.polygon.center[1] > center_y:
                        insert_at = index
                        break
                page.structure.insert(insert_at, block.id)
                existing_boxes.append(block.polygon.bbox)
