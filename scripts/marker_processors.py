from collections import Counter
from typing import Annotated

from marker.processors.blockquote import BlockquoteProcessor
from marker.schema.document import Document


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
