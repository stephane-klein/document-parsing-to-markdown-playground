import os
import re
import sys
from collections import Counter
from typing import Annotated, Tuple

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from marker.processors import BaseProcessor
from marker.processors.blockquote import BlockquoteProcessor
from marker.processors.marginalia import MarginaliaProcessor
from marker.schema import BlockTypes
from marker.schema.blocks import Picture, Text
from marker.schema.document import Document
from marker.schema.polygon import PolygonBox

from footnote_normalizer import clean_html_text


def _block_plain_text(block, document=None):
    html = getattr(block, "html", None)
    if html:
        return clean_html_text(html)
    if document is not None:
        try:
            return clean_html_text(block.raw_text(document))
        except Exception:
            pass
    return clean_html_text(getattr(block, "text", "") or "")


def _collect_line_ids(page, block):
    line_ids = []
    for block_id in getattr(block, "structure", None) or []:
        child = page.get_block(block_id)
        if child is None or child.removed:
            continue
        if child.block_type == BlockTypes.Line:
            line_ids.append(block_id)
        else:
            line_ids.extend(_collect_line_ids(page, child))
    return line_ids


def _replace_block_with_text(page, block):
    old_id = block.id
    new_block = page.add_block(Text, block.polygon)
    new_block.html = getattr(block, "html", None)
    if not new_block.html and getattr(block, "structure", None):
        line_ids = _collect_line_ids(page, block)
        new_block.structure = line_ids or list(block.structure)
    new_block.source = block.source
    new_block.text_extraction_method = getattr(
        block, "text_extraction_method", None
    )
    new_block.ignore_for_output = getattr(block, "ignore_for_output", False)
    new_block.blockquote = getattr(block, "blockquote", False)
    new_block.blockquote_level = getattr(block, "blockquote_level", 0)
    page.replace_block(block, new_block)
    block.removed = True
    block.ignore_for_output = True
    return new_block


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
    ] = 0.2

    def __call__(self, document: Document):
        super().__call__(document)

        blocks_by_page = []
        all_blocks = []
        for page in document.pages:
            page_blocks = []
            for block in page.contained_blocks(
                document,
                (
                    BlockTypes.Text,
                    BlockTypes.TextInlineMath,
                    BlockTypes.ListGroup,
                ),
            ):
                if block.ignore_for_output:
                    continue
                if block.block_type == BlockTypes.ListGroup:
                    html = (getattr(block, "html", None) or "").lower()
                    if "<li" in html or "<ul" in html:
                        continue
                    block = _replace_block_with_text(page, block)
                page_blocks.append(block)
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

        for page, page_blocks in blocks_by_page:
            margin_tolerance = 0.02 * page.polygon.width
            page_right_edges = [
                block.polygon.x_end
                for block in page_blocks
                if block.polygon.x_start <= body_left + margin_tolerance
            ]
            page_body_right = (
                max(page_right_edges) if page_right_edges else None
            )
            candidates = set()
            strong = set()
            for block in page_blocks:
                indent = block.polygon.x_start - body_left
                if indent < self.min_left_indent * text_width:
                    continue
                if block.polygon.width < self.min_width_ratio * text_width:
                    continue
                candidates.add(block.id)
                right_matches = (
                    abs(block.polygon.x_end - body_right)
                    <= self.right_tolerance * text_width
                )
                if (
                    page_body_right is not None
                    and abs(block.polygon.x_end - page_body_right)
                    <= self.right_tolerance * text_width
                ):
                    right_matches = True
                if right_matches:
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
                if not getattr(block, "blockquote", False):
                    block.blockquote = True
                    block.blockquote_level = 1


def _document_body_margins(document: Document):
    blocks_by_page = []
    all_blocks = []
    for page in document.pages:
        page_blocks = []
        for block in page.contained_blocks(
            document, (BlockTypes.Text, BlockTypes.TextInlineMath)
        ):
            if block is None or block.removed or block.ignore_for_output:
                continue
            page_blocks.append(block)
            all_blocks.append(block)
        if page_blocks:
            blocks_by_page.append((page, page_blocks))
    if not all_blocks:
        return None

    left_counts = Counter(round(block.polygon.x_start) for block in all_blocks)
    min_count = max(2, round(len(all_blocks) * 0.02))
    common_lefts = [x for x, count in left_counts.items() if count >= min_count]
    if not common_lefts:
        return None
    body_left = min(common_lefts)

    right_edges = []
    for page, page_blocks in blocks_by_page:
        margin_tolerance = 0.02 * page.polygon.width
        for block in page_blocks:
            if block.polygon.x_start <= body_left + margin_tolerance:
                right_edges.append(block.polygon.x_end)
    if not right_edges:
        return None

    body_right = max(right_edges)
    text_width = body_right - body_left
    if text_width <= 0:
        return None
    return body_left, body_right, text_width


class EpigraphAttributionProcessor(BaseProcessor):
    """Recognise chapter epigraphs and their right-aligned attributions."""

    def __init__(self, config=None):
        super().__init__(config)

    @staticmethod
    def _is_attribution_html(html):
        return bool(
            re.match(
                r"^\s*(?:<p[^>]*>\s*)?(?:<span[^>]*></span>\s*)*--\s",
                html or "",
            )
        )

    @staticmethod
    def _prefix_attribution(html):
        if EpigraphAttributionProcessor._is_attribution_html(html):
            return html
        prefixed = re.sub(
            r"^(\s*<p[^>]*>\s*(?:<span[^>]*></span>\s*)*)",
            r"\1-- ",
            html,
            count=1,
        )
        if prefixed == html:
            prefixed = "-- " + html
        return prefixed

    @staticmethod
    def _inner_html(html):
        match = re.match(r"^\s*<p[^>]*>(.*)</p>\s*$", html or "", re.DOTALL)
        return match.group(1).strip() if match else (html or "").strip()

    @staticmethod
    def _append_html(previous_html, html):
        extra = EpigraphAttributionProcessor._inner_html(html)
        if not extra:
            return previous_html
        match = re.match(
            r"^(\s*<p[^>]*>)(.*)(</p>\s*)$", previous_html or "", re.DOTALL
        )
        if match:
            prefix, body, suffix = match.groups()
            return f"{prefix}{body.rstrip()} {extra}{suffix}"
        return (previous_html or "").rstrip() + " " + extra

    @staticmethod
    def _block_text(block):
        return (clean_html_text(getattr(block, "html", None)) or "").strip()

    @staticmethod
    def _starts_with_quote(text):
        return bool(text) and text[0] in "«“\"‘"

    @staticmethod
    def _ends_with_quote(text):
        return bool(text) and text[-1] in "»”\"’"

    @staticmethod
    def _ignore_running_headers(document: Document):
        top_blocks = []
        counts = Counter()
        for page in document.pages:
            page_height = page.polygon.height or 1.0
            for block in page.structure_blocks(document):
                if block is None or block.removed:
                    continue
                if block.block_type not in (
                    BlockTypes.SectionHeader,
                    BlockTypes.PageHeader,
                ):
                    continue
                if block.polygon.y_start > 0.15 * page_height:
                    continue
                if block.polygon.height > 0.08 * page_height:
                    continue
                text = EpigraphAttributionProcessor._block_text(block).lower()
                key = re.sub(r"[\W_]+", "", text)
                if not key:
                    continue
                top_blocks.append((block, key))
                counts[key] += 1
        for block, key in top_blocks:
            if block.block_type == BlockTypes.SectionHeader and counts[key] >= 3:
                block.ignore_for_output = True

    def __call__(self, document: Document):
        count = 0
        self._ignore_running_headers(document)
        margins = _document_body_margins(document)
        if margins is not None:
            body_left, body_right, text_width = margins
            entries = []
            for page in document.pages:
                page_width = page.polygon.width or 1.0
                page_height = page.polygon.height or 1.0
                for block in page.structure_blocks(document):
                    if block is None or block.removed or block.ignore_for_output:
                        continue
                    if block.block_type in (
                        BlockTypes.PageHeader,
                        BlockTypes.PageFooter,
                    ):
                        continue
                    if block.block_type in (
                        BlockTypes.Text,
                        BlockTypes.TextInlineMath,
                    ):
                        if getattr(block, "html", None):
                            entries.append((page, block))
                    elif block.block_type == BlockTypes.SectionHeader:
                        if (
                            block.polygon.y_start <= 0.12 * page_height
                            and block.polygon.width <= 0.5 * page_width
                        ):
                            continue
                        entries.append(None)
                    else:
                        entries.append(None)

            def is_epigraph_like(block):
                width = block.polygon.width
                if width < 0.2 * text_width or width > 0.92 * text_width:
                    return False
                return block.polygon.x_start >= body_left + 0.06 * text_width

            def is_short_attribution_line(page, block):
                page_height = page.polygon.height or 1.0
                width = block.polygon.width
                if width <= 0 or width > 0.85 * text_width:
                    return False
                if block.polygon.height > 0.06 * page_height:
                    return False
                return block.polygon.x_start > body_left + 0.25 * text_width

            tolerance = max(4.0, 0.03 * text_width)
            for index, entry in enumerate(entries):
                if entry is None:
                    continue
                page, block = entry
                if not is_short_attribution_line(page, block):
                    continue

                run = []
                cursor = index - 1
                while cursor >= 0:
                    previous_entry = entries[cursor]
                    if previous_entry is None:
                        break
                    previous_page, previous_block = previous_entry
                    if not is_epigraph_like(previous_block):
                        break
                    run.append((previous_page, previous_block))
                    cursor -= 1
                if not run:
                    continue
                run.reverse()
                if not self._starts_with_quote(
                    self._block_text(run[0][1])
                ):
                    continue
                if not self._ends_with_quote(
                    self._block_text(run[-1][1])
                ):
                    continue
                if not (
                    abs(block.polygon.x_end - run[-1][1].polygon.x_end)
                    <= tolerance
                    or abs(block.polygon.x_end - body_right) <= tolerance
                ):
                    continue
                for _, epigraph_block in run:
                    if not getattr(epigraph_block, "blockquote", False):
                        epigraph_block.blockquote = True
                        epigraph_block.blockquote_level = 1

                first_page_id = min(page.page_id for page, _ in run)
                last_page_id = max(page.page_id for page, _ in run)
                for run_page in document.pages:
                    if not first_page_id <= run_page.page_id <= last_page_id:
                        continue
                    run_page_width = run_page.polygon.width or 1.0
                    run_page_height = run_page.polygon.height or 1.0
                    for run_block in run_page.structure_blocks(document):
                        if run_block is None or run_block.removed:
                            continue
                        if run_block.block_type != BlockTypes.SectionHeader:
                            continue
                        if (
                            run_block.polygon.y_start
                            <= 0.12 * run_page_height
                            and run_block.polygon.width
                            <= 0.5 * run_page_width
                        ):
                            run_block.ignore_for_output = True

        for page in document.pages:
            blocks = [
                block
                for block in page.structure_blocks(document)
                if block is not None
                and not block.removed
                and not block.ignore_for_output
            ]
            text_blocks = [
                block
                for block in blocks
                if block.block_type in (BlockTypes.Text, BlockTypes.TextInlineMath)
                and getattr(block, "html", None)
            ]
            if len(text_blocks) < 2:
                continue

            page_width = page.polygon.width or 1.0
            page_height = page.polygon.height or 1.0
            if margins is not None:
                body_left, body_right, text_width = margins
            else:
                wide_blocks = [
                    block
                    for block in text_blocks
                    if block.polygon.width >= 0.45 * page_width
                ]
                if not wide_blocks:
                    continue
                body_right = max(block.polygon.x_end for block in wide_blocks)
                body_left = min(block.polygon.x_start for block in wide_blocks)
                text_width = body_right - body_left
                if text_width <= 0:
                    continue

            attribution_tolerance = max(4.0, 0.03 * text_width)

            for index, block in enumerate(blocks):
                if block.block_type not in (
                    BlockTypes.Text,
                    BlockTypes.TextInlineMath,
                ):
                    continue
                if not getattr(block, "html", None):
                    continue

                previous = None
                for candidate in reversed(blocks[:index]):
                    if candidate.ignore_for_output or candidate.removed:
                        continue
                    if candidate.block_type in (
                        BlockTypes.Text,
                        BlockTypes.TextInlineMath,
                    ):
                        previous = candidate
                        break
                if previous is None or not getattr(
                    previous, "blockquote", False
                ):
                    continue

                is_continuation = self._is_attribution_html(
                    getattr(previous, "html", None)
                )
                width_limit = 0.6 if is_continuation else 0.5
                if block.polygon.width > width_limit * text_width:
                    continue
                if block.polygon.height > 0.06 * page_height:
                    continue
                if not (
                    abs(block.polygon.x_end - body_right)
                    <= attribution_tolerance
                    or abs(block.polygon.x_end - previous.polygon.x_end)
                    <= attribution_tolerance
                ):
                    continue
                if block.polygon.x_start <= body_left + 0.25 * text_width:
                    continue

                if is_continuation:
                    previous.html = self._append_html(
                        getattr(previous, "html", None),
                        getattr(block, "html", None),
                    )
                    block.ignore_for_output = True
                    continue

                block.blockquote = True
                block.blockquote_level = getattr(
                    previous, "blockquote_level", 1
                ) or 1
                block.html = self._prefix_attribution(block.html)
                count += 1

        if count:
            print(
                f"[marker] epigraph: {count} attribution line(s) found",
                file=sys.stderr,
                flush=True,
            )


_TERMINAL_PUNCTUATION_RE = re.compile(r"[.!?…:][»”\"'’\)\]]*$|[»”]$")
_HYPHEN_END_RE = re.compile(r"[^\W_][-‐—¬]\s*$")
_PAGE_NUMBER_RE = re.compile(r"^[\s\-–—]*(?:\d{1,4}|[ivxlcdm]{1,6})[\s\-–—]*$")
_PARAGRAPH_START_CHARS = "«(\"“‘'["


def _starts_continuation(text):
    stripped = text.lstrip(_PARAGRAPH_START_CHARS + " ")
    return bool(stripped) and (stripped[0].islower() or stripped[0].isdigit())


def _paragraph_inner_html(raw):
    match = re.match(r"^\s*<p\b[^>]*>(.*)</p>\s*$", raw or "", re.DOTALL)
    if match is None:
        return None
    return match.group(1)


def _is_page_continuation(
    prev_page,
    prev_block,
    page,
    block,
    allow_marginalia=False,
    document=None,
):
    text_block_types = (BlockTypes.Text, BlockTypes.TextInlineMath)
    if allow_marginalia:
        text_block_types = text_block_types + (
            BlockTypes.PageHeader,
            BlockTypes.PageFooter,
        )
    if prev_block.block_type not in text_block_types:
        return False
    if block.block_type not in text_block_types:
        return False
    if page.page_id != prev_page.page_id + 1:
        return False

    prev_height = prev_page.polygon.height
    next_height = page.polygon.height
    if prev_height <= 0 or next_height <= 0:
        return False
    if prev_block.polygon.y_end < 0.8 * prev_height:
        has_footnote_below = False
        if document is not None:
            for block_id in prev_page.structure or []:
                candidate = prev_page.get_block(block_id)
                if candidate is None or candidate is prev_block:
                    continue
                if candidate.polygon.y_start < prev_block.polygon.y_end:
                    continue
                if candidate.block_type == BlockTypes.Footnote or (
                    getattr(candidate, "ignore_for_output", False)
                    and candidate.block_type
                    in (BlockTypes.Text, BlockTypes.TextInlineMath)
                ):
                    has_footnote_below = True
                    break
        if not has_footnote_below or prev_block.polygon.y_end < 0.5 * prev_height:
            return False
    if block.polygon.y_start > 0.2 * next_height:
        return False

    prev_text = _block_plain_text(prev_block, document)
    next_text = _block_plain_text(block, document)
    if not prev_text or not next_text:
        return False
    if re.match(r"^\s*(?:\d+|[lI])[.)]\s+", next_text):
        return False
    for candidate_block, candidate_text in (
        (prev_block, prev_text),
        (block, next_text),
    ):
        if candidate_block.block_type in (
            BlockTypes.PageHeader,
            BlockTypes.PageFooter,
        ) and _PAGE_NUMBER_RE.match(candidate_text.strip()):
            return False
    next_stripped = next_text.lstrip(_PARAGRAPH_START_CHARS + " ")
    if _TERMINAL_PUNCTUATION_RE.search(prev_text):
        return bool(
            prev_text.rstrip().endswith(":")
            and next_stripped
            and next_stripped[0].islower()
        )
    return _starts_continuation(next_text)


class ContinuationAwareMarginaliaProcessor(MarginaliaProcessor):
    """Keep page-top paragraph continuations out of running headers."""

    def __init__(self, config):
        super().__init__(config)

    @staticmethod
    def _convert_marginalia_to_text(page, block):
        old_id = block.id
        new_block = page.add_block(Text, block.polygon)
        new_block.html = block.html
        if not new_block.html and getattr(block, "structure", None):
            line_ids = _collect_line_ids(page, block)
            new_block.structure = line_ids or list(block.structure)
        new_block.source = block.source
        new_block.text_extraction_method = getattr(
            block, "text_extraction_method", None
        )
        new_block.blockquote = getattr(block, "blockquote", False)
        new_block.blockquote_level = getattr(block, "blockquote_level", 1)
        new_block.ignore_for_output = False
        page.replace_block(block, new_block)
        block.removed = True
        block.ignore_for_output = True
        return new_block

    def __call__(self, document: Document):
        protected = []
        previous = None
        for page in document.pages:
            for block_id in page.structure or []:
                block = page.get_block(block_id)
                if block is None or block.removed:
                    continue
                if block.ignore_for_output and block.block_type not in (
                    BlockTypes.PageHeader,
                    BlockTypes.PageFooter,
                ):
                    continue
                if previous is not None:
                    prev_page, prev_block = previous
                    if _is_page_continuation(
                        prev_page,
                        prev_block,
                        page,
                        block,
                        allow_marginalia=True,
                        document=document,
                    ):
                        converted_prev = None
                        converted_block = None
                        for candidate, owner in (
                            (prev_block, prev_page),
                            (block, page),
                        ):
                            if candidate.block_type in (
                                BlockTypes.PageHeader,
                                BlockTypes.PageFooter,
                            ):
                                converted = self._convert_marginalia_to_text(
                                    owner, candidate
                                )
                                if candidate is prev_block:
                                    converted_prev = converted
                                else:
                                    converted_block = converted
                                candidate = converted
                            protected.append(candidate)
                        if converted_prev is not None:
                            prev_block = converted_prev
                        if converted_block is not None:
                            block = converted_block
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

    def _merge_blocks(self, prev_block, block, document=None):
        prev_html = getattr(prev_block, "html", None) or ""
        next_html = getattr(block, "html", None) or ""
        if prev_html and next_html:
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
        else:
            prev_structure = list(getattr(prev_block, "structure", None) or [])
            next_structure = list(getattr(block, "structure", None) or [])
            if not prev_structure and not next_structure:
                return False
            if document is not None:
                prev_spans = prev_block.contained_blocks(
                    document, (BlockTypes.Span,)
                )
                if prev_spans:
                    last_span = prev_spans[-1]
                    text = last_span.text or ""
                    if (
                        text
                        and not text[-1].isspace()
                        and text[-1] not in "-‐—¬"
                    ):
                        last_span.text = text + " "
            prev_block.structure = prev_structure + next_structure
            block.structure = []
        if getattr(block, "blockquote", False):
            prev_block.blockquote = True
            prev_block.blockquote_level = max(
                getattr(prev_block, "blockquote_level", 1),
                getattr(block, "blockquote_level", 1),
            )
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
                        prev_page, prev_block, page, block, document=document
                    ) and self._merge_blocks(prev_block, block, document=document):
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
        if count < 1:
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


_IMAGE_BLOCK_TYPES = (BlockTypes.Picture, BlockTypes.Figure, BlockTypes.Diagram)
_PROTECTED_PICTURE_BLOCK_TYPES = (
    BlockTypes.Caption,
    BlockTypes.Reference,
    BlockTypes.PageHeader,
    BlockTypes.PageFooter,
    BlockTypes.Footnote,
)


def _bbox_overlap_ratio(inner, outer):
    left = max(inner[0], outer[0])
    top = max(inner[1], outer[1])
    right = min(inner[2], outer[2])
    bottom = min(inner[3], outer[3])
    if right <= left or bottom <= top:
        return 0.0
    inner_area = max(0.0, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    if inner_area <= 0:
        return 0.0
    return (right - left) * (bottom - top) / inner_area


def _clamp_bbox(bbox, bounds):
    left = min(max(bbox[0], bounds[0]), bounds[2])
    top = min(max(bbox[1], bounds[1]), bounds[3])
    right = min(max(bbox[2], bounds[0]), bounds[2])
    bottom = min(max(bbox[3], bounds[1]), bounds[3])
    return [left, top, right, bottom]


class EmbeddedPictureProcessor(BaseProcessor):
    """Create Picture blocks from embedded PDF images that Marker missed.

    Marker's Indra layout pass often labels charts as Table or Text, and it
    does not extract vector graphics. This processor adds back the raster
    images that are really present in the PDF. It skips images on OCR pages
    (the scanned page itself), full-page scans and small ornaments. It also
    removes the overlapping OCR blocks that duplicated them.
    """

    min_page_area_ratio: Annotated[
        float,
        "Minimum image area as a fraction of the page area.",
    ] = 0.02
    max_page_coverage: Annotated[
        float,
        "Skip images that cover at least this fraction of the page (scans).",
    ] = 0.65
    min_block_overlap: Annotated[
        float,
        "Remove a block when this fraction of its area overlaps the image.",
    ] = 0.5
    min_existing_overlap: Annotated[
        float,
        "Skip a candidate when an existing image block overlaps it this much.",
    ] = 0.5

    def __init__(self, config=None):
        super().__init__(config)
        self.extracted_count = 0
        self.skipped_count = 0

    @staticmethod
    def _page_image_bboxes(pdf_page, page):
        page_left, page_bottom, page_right, page_top = pdf_page.get_bbox()
        pdf_width = page_right - page_left
        pdf_height = page_top - page_bottom
        if pdf_width <= 0 or pdf_height <= 0:
            return []
        if pdf_page.get_rotation() % 360 != 0:
            return []

        marker_x0, marker_y0, marker_x1, marker_y1 = page.polygon.bbox
        marker_width = marker_x1 - marker_x0
        marker_height = marker_y1 - marker_y0
        if marker_width <= 0 or marker_height <= 0:
            return []

        boxes = []
        for obj in pdf_page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):
            img_x0, img_y0, img_x1, img_y1 = obj.get_bounds()
            img_x0 = max(img_x0, page_left)
            img_x1 = min(img_x1, page_right)
            img_y0 = max(img_y0, page_bottom)
            img_y1 = min(img_y1, page_top)
            if img_x1 <= img_x0 or img_y1 <= img_y0:
                continue

            left = marker_x0 + (img_x0 - page_left) / pdf_width * marker_width
            right = marker_x0 + (img_x1 - page_left) / pdf_width * marker_width
            top = marker_y0 + (page_top - img_y1) / pdf_height * marker_height
            bottom = marker_y0 + (page_top - img_y0) / pdf_height * marker_height
            bbox = _clamp_bbox([left, top, right, bottom], page.polygon.bbox)
            if bbox[2] > bbox[0] and bbox[3] > bbox[1]:
                boxes.append(bbox)
        return boxes

    def _insert_picture(self, page, bbox):
        polygon = PolygonBox.from_bbox(bbox)
        block = page.add_block(Picture, polygon)
        block.source = "heuristics"

        center_y = (bbox[1] + bbox[3]) / 2
        if page.structure is None:
            page.structure = []
        insert_at = len(page.structure)
        for index, block_id in enumerate(page.structure):
            existing = page.get_block(block_id)
            if existing is not None and existing.polygon.center[1] > center_y:
                insert_at = index
                break
        page.structure.insert(insert_at, block.id)
        return block

    def _remove_overlapping_blocks(self, document, page, bbox):
        for block in list(page.structure_blocks(document)):
            if block is None or block.removed or block.ignore_for_output:
                continue
            if block.block_type in _PROTECTED_PICTURE_BLOCK_TYPES:
                continue
            if _bbox_overlap_ratio(block.polygon.bbox, bbox) < self.min_block_overlap:
                continue
            page.remove_structure_items([block.id])
            block.removed = True
            block.ignore_for_output = True

    def __call__(self, document: Document):
        self.extracted_count = 0
        self.skipped_count = 0
        filepath = getattr(document, "filepath", None)
        if not filepath or not os.path.exists(filepath):
            return

        try:
            pdf = pdfium.PdfDocument(filepath)
        except Exception as error:
            print(
                f"[marker] pictures: could not open PDF: {error}",
                file=sys.stderr,
            )
            return

        try:
            for page in document.pages:
                if page.page_id < 0 or page.page_id >= len(pdf):
                    continue
                pdf_page = pdf[page.page_id]
                page_area = max(page.polygon.area, 1.0)
                candidates = self._page_image_bboxes(pdf_page, page)

                # On an OCR page, the embedded image is the scanned page
                # itself. Extracting it would replace the OCR text with an
                # image of the same text.
                if any(
                    getattr(block, "text_extraction_method", None)
                    not in (None, "pdftext")
                    for block in page.structure_blocks(document)
                    if block is not None and not block.removed
                ):
                    self.skipped_count += len(candidates)
                    continue

                existing_image_blocks = [
                    block
                    for block in page.structure_blocks(document)
                    if block is not None
                    and not block.removed
                    and not block.ignore_for_output
                    and block.block_type in _IMAGE_BLOCK_TYPES
                ]

                for bbox in candidates:
                    area_ratio = (
                        max(0.0, bbox[2] - bbox[0])
                        * max(0.0, bbox[3] - bbox[1])
                        / page_area
                    )
                    if (
                        area_ratio < self.min_page_area_ratio
                        or area_ratio >= self.max_page_coverage
                    ):
                        self.skipped_count += 1
                        continue
                    if any(
                        _bbox_overlap_ratio(existing.polygon.bbox, bbox)
                        >= self.min_existing_overlap
                        for existing in existing_image_blocks
                    ):
                        self.skipped_count += 1
                        continue

                    self._remove_overlapping_blocks(document, page, bbox)
                    picture = self._insert_picture(page, bbox)
                    existing_image_blocks.append(picture)
                    self.extracted_count += 1
        finally:
            pdf.close()

        if self.extracted_count or self.skipped_count:
            print(
                f"[marker] pictures: {self.extracted_count} extracted, "
                f"{self.skipped_count} skipped",
                file=sys.stderr,
                flush=True,
            )
