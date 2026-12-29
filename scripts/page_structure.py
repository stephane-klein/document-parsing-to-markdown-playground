"""Find notes and quotations that the model did not mark. No model call."""

import re
import statistics

import pypdfium2.raw as pdfium_c

from page_join import block_offset, find_block, text_lines
from page_text import FORMULA_RE, markdown_to_text, words

_CALL_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
_NOTE_RE = re.compile(r"\[\^([^\]\s]+)\]:")
_NOT_TEXT_RE = re.compile(r"[>#|]|!\[|\$\$|[-*+] |\d+[.)º°] |\[\^")
_CAPTION_RE = re.compile(r"\W*(?:tableau|table|figure|graphique|source)\b", re.I)
_QUOTE_SHIFT = 15
_SAME_LEFT = 6
_MIN_WORDS = 8


def split_notes(markdown):
    """Return (paragraphs of the page, note texts), as two lists of strings."""
    body, notes, in_note = [], [], False
    for line in markdown.split("\n"):
        if _NOTE_RE.match(line):
            notes.append(line)
            in_note = True
        elif in_note and (not line.strip() or line.startswith(("    ", "\t"))):
            notes[-1] += "\n" + line
        elif line.strip():
            in_note = False
            body.append(line)
    return body, notes


def note_lines(page):
    """Return the printed lines below the short rule that starts the notes.

    Return an empty list when the page has no such rule. A table also has rules,
    so the lines below must be smaller than the lines above.
    """
    width, height = page.get_size()
    rules = []
    for item in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_PATH], max_depth=4):
        left, bottom, right, top = item.get_bounds()
        if (
            0.1 * width < right - left < 0.45 * width
            and top - bottom < 2
            and left < 0.35 * width
            and top < 0.78 * height
        ):
            rules.append(top)
    if not rules:
        return []
    lines = text_lines(page)
    rule = min(rules)
    above = [x["height"] for x in lines if x["top"] > rule + 1 and len(x["text"]) > 40]
    below = [x for x in lines if x["top"] < rule - 1]
    if not above or not below:
        return []
    if statistics.median(x["height"] for x in below) >= 0.92 * statistics.median(above):
        return []
    return below


def raised_numbers(page):
    """Return (word before, number) for each small number printed above the line.

    Use it for a digital book only: a scanned text layer has no exact boxes.
    """
    textpage = page.get_textpage()
    count = textpage.count_chars()
    text = [(textpage.get_text_range(i, 1) or " ")[:1] for i in range(count)]
    found, index = [], 0
    while index < count:
        if not text[index].isdigit():
            index += 1
            continue
        end = index
        while end < count and text[end].isdigit():
            end += 1
        near = range(max(0, index - 40), index)
        boxes = [textpage.get_charbox(k) for k in near if text[k] in "aeimnorsuvcxz"]
        before = words("".join(text[max(0, index - 30) : index]).replace("\ufffe", ""))
        if boxes and before and end - index <= 4:
            small = statistics.median(box[3] - box[1] for box in boxes)
            _, bottom, _, top = textpage.get_charbox(index)
            line = boxes[-1]
            if (
                line[1] + 0.3 * small < bottom < line[3] + small
                and top - bottom < 1.3 * small
            ):
                found.append((before[-1], "".join(text[index:end])))
        index = end
    textpage.close()
    return found


def structure_problems(
    markdown, kind, lines, notes_area, raised, margin, links, page_number
):
    """Return the problems of one page, as sentences for the second call.

    lines comes from text_lines(), notes_area from note_lines(), raised from
    raised_numbers(), margin from body_margins() and links from linked_notes().
    """
    if kind not in ("body", "notes"):
        return []
    body, notes = split_notes(markdown)
    calls = set(_CALL_RE.findall(markdown))
    texts = {_NOTE_RE.match(note).group(1) for note in notes}
    wanted_calls = {x["number"] for x in links if x["page"] == page_number}
    wanted_texts = {x["number"] for x in links if x["note_page"] == page_number}
    if kind == "body":
        wanted_calls |= texts - {"previous"}
        prose = [
            line
            for line in body
            if not line.lstrip().startswith("|") and not _CAPTION_RE.match(line)
        ]
        plain = FORMULA_RE.sub(" ", "\n".join(prose))
        for word, number in raised:
            if not word.isdigit() and re.search(
                rf"{re.escape(word)}\W{{0,6}}{number}(?!\d)", plain, re.I
            ):
                if f"[^{number}]" not in plain:
                    wanted_calls.add(number)
    else:
        wanted_texts = set()
    problems = [
        f"The call of note {number} is not written [^{number}]."
        for number in sorted(wanted_calls - calls)
    ]
    problems += [
        f"The text of note {number} does not start with [^{number}]:."
        for number in sorted(wanted_texts - texts)
    ]
    for line in body:
        text = markdown_to_text(line).strip()
        if len(words(text)) < _MIN_WORDS or _NOT_TEXT_RE.match(line):
            continue
        if _CAPTION_RE.match(text):
            continue
        start = " ".join(text.split()[:8])
        block = find_block(lines, text)
        if notes and block and notes_area:
            lowest = max(x["top"] for x in notes_area)
            if all(x["top"] <= lowest for x in block):
                problems.append(
                    f'The paragraph "{start}" is below the rule of the notes. '
                    "It is the text of a note."
                )
                continue
        if kind != "body" or len(block) < 3:
            continue
        # Lines that do not start at the same place are not one paragraph.
        left = [x["left"] for x in block[1:]]
        if max(left) - min(left) > _SAME_LEFT:
            continue
        offset = block_offset(lines, text, margin)
        if offset is not None and offset > _QUOTE_SHIFT:
            problems.append(
                f'The paragraph "{start}" is indented. Check if it is a quotation.'
            )
    return problems
