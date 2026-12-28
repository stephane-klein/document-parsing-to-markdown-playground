"""Decide if a paragraph continues on the next page, and join a cut word.

The model says which text is the body. The text layer gives the position of the
lines. Both are needed, because notes can stand below the last body line.
"""

import re
import statistics
from collections import Counter

from page_text import join_line_hyphens, words

_CUT_RE = re.compile(r"[\ufffe\u00ad-]\s*\d*\s*$")
_SENTENCE_END_RE = re.compile(r"[.!?…:»”\"][\s\d)»”\"*]*$")
_LOWERCASE_START_RE = re.compile(r"[«“\"(\s*]*[a-zà-ÿœ]")
_TOLERANCE = 4
_SET_IN = 8


def text_lines(page):
    """Return the printed lines of a page with their position, in points."""
    textpage = page.get_textpage()
    count = textpage.count_chars()
    text = textpage.get_text_range()
    if len(text) != count:
        text = "".join((textpage.get_text_range(i, 1) or " ")[:1] for i in range(count))
    groups, current = [], []
    for index, char in enumerate(text):
        if char in "\r\n":
            groups.append(current)
            current = []
        else:
            current.append(index)
    groups.append(current)
    lines = []
    for group in groups:
        boxes = [
            textpage.get_charbox(index)
            for index in group
            if text[index].strip() and text[index] != "\ufffe"
        ]
        boxes = [box for box in boxes if box[2] > box[0]]
        if boxes:
            lines.append(
                {
                    "text": "".join(text[index] for index in group),
                    "left": min(box[0] for box in boxes),
                    "right": max(box[2] for box in boxes),
                    "top": max(box[3] for box in boxes),
                    "height": statistics.median(box[3] - box[1] for box in boxes),
                }
            )
    textpage.close()
    return lines


def find_line(lines, wanted, from_end):
    """Return the index of the line that holds the start or the end of a block.

    wanted is the list of the words of the block. The very first and last words
    come last, because a page break or a note call can change them.
    """
    flat = [(word, k) for k, line in enumerate(lines) for word in words(line["text"])]
    size = min(3, len(wanted))
    if not size:
        return None
    for offset in [*range(1, min(12, len(wanted) - size + 1)), 0]:
        if from_end:
            stop = len(wanted) - offset
            part = wanted[stop - size : stop]
        else:
            part = wanted[offset : offset + size]
        starts = range(len(flat) - size + 1)
        for start in reversed(starts) if from_end else starts:
            if [word for word, _ in flat[start : start + size]] == part:
                index = start + size - 1 + offset if from_end else start - offset
                return flat[min(max(index, 0), len(flat) - 1)][1]
    return None


def same_paragraph(lines, end_text, next_lines, start_text):
    """Tell if the last body block of a page continues on the next page.

    end_text is the last body block of the page. start_text is the first body
    block of the next page. Both come from the model, as plain text. Call this
    function only for two blocks of the same kind: two paragraphs, or two
    quotation paragraphs.
    """
    if _CUT_RE.search(end_text) or _LOWERCASE_START_RE.match(start_text):
        return True
    if not _SENTENCE_END_RE.search(end_text):
        return True
    last = find_line(lines, words(end_text), from_end=True)
    first = find_line(next_lines, words(start_text), from_end=False)
    if last is None or first is None:
        return False
    last_line, first_line = lines[last], next_lines[first]
    rights = sorted(
        line["right"]
        for line in lines[: last + 1]
        if abs(line["height"] - last_line["height"]) < 1.2
    )
    lefts = [
        round(line["left"])
        for line in next_lines
        if abs(line["height"] - first_line["height"]) < 1.2
    ]
    margin = rights[int(0.9 * (len(rights) - 1))]
    is_full = margin - last_line["right"] < _TOLERANCE
    is_flush = abs(first_line["left"] - statistics.mode(lefts)) < _TOLERANCE
    return is_full and is_flush


def body_margins(book_lines):
    """Return the usual left margin of the even and the odd page indexes."""
    counts = (Counter(), Counter())
    for index, lines in enumerate(book_lines):
        counts[index % 2].update(
            round(line["left"]) for line in lines if len(line["text"]) > 40
        )
    return tuple(count.most_common(1)[0][0] if count else 0 for count in counts)


def find_block(lines, text):
    """Return the printed lines of a block. text is the block, as plain text."""
    wanted = words(text)
    first = find_line(lines, wanted, from_end=False)
    last = find_line(lines, wanted, from_end=True)
    if first is None or last is None or last < first:
        return []
    return lines[first : last + 1]


def block_offset(lines, text, margin):
    """Return how far a block stands from the body margin, in points.

    margin comes from body_margins(). The first line does not count, because a
    paragraph often starts with an indent. Return None for a block not found.
    """
    block = find_block(lines, text)
    if not block:
        return None
    return statistics.median(line["left"] for line in (block[1:] or block)) - margin


def continues_quotation(lines, text, margin, quote_offset):
    """Tell if a block continues the quotation of the previous page.

    quote_offset is the block_offset() of the quotation on its own page. A
    paragraph of one line shows only its indent. So the block must stand almost
    as far from the margin as the quotation.
    """
    offset = block_offset(lines, text, margin)
    return offset is not None and offset > max(_SET_IN, 0.6 * quote_offset)


def book_words(raw_pages):
    """Count the words of the book, with their inner hyphens."""
    counts = Counter()
    for raw in raw_pages:
        text = join_line_hyphens(raw).lower()
        counts.update(re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", text))
    return counts


def join_texts(end_text, start_text, counts):
    """Join the two parts of a paragraph. counts comes from book_words().

    The page break can also cut a text in italics or in bold. Then the first
    part ends with the same mark as the start of the second part.
    """
    end_text, start_text = end_text.rstrip(), start_text.lstrip()
    end_mark = re.search(r"\**$", end_text).group(0)
    start_mark = re.match(r"\**", start_text).group(0)
    if end_mark and end_mark == start_mark:
        end_text = end_text[: -len(end_mark)]
        start_text = start_text[len(start_mark) :]
    match = re.search(r"([^\W\d_]+)-$", end_text)
    follow = re.match(r"[^\W\d_]+(?:-[^\W\d_]+)*", start_text)
    if not match or not follow:
        return f"{end_text} {start_text}"
    first, second = match.group(1), follow.group(0)
    whole = counts[(first + second).lower()]
    hyphenated = counts[f"{first}-{second}".lower()]
    if hyphenated > whole or (whole == 0 and second[0].isupper()):
        return end_text + start_text
    return end_text[:-1] + start_text
