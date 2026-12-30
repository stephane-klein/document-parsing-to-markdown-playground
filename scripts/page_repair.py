"""Repair what the model cannot see on a single page.

The model reads one page at a time. So it can write a note as normal text, keep
a running title, or miss a quotation. These three functions also read the other
pages and the printed lines. They make no model call.

They work on the pages of page_assembly.py, and they change the blocks of these
pages. Each text that they remove goes to adjustments, for the word check.
"""

import difflib
import re
import statistics
import unicodedata
from collections import Counter
from dataclasses import replace

from page_join import find_line
from page_text import join_line_hyphens, markdown_to_text, words

_ITEM_RE = re.compile(r"\s*(\d+)[.)]\s+(.*)")
_NOTE_RE = re.compile(r"\[\^([^\]\s]+)\]:\s*")
_CALL_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)|<sup>(\w+)</sup>|([⁰¹²³⁴-⁹]+)")
_PRINTED_LABEL_RE = re.compile(r"\[\^previous\]:\s*(\d{1,3})[.)]\s+")
_ROMAN_RE = re.compile(r"\b(?=[XVI])X{0,3}(?:IX|IV|V?I{0,3})\b(?!['’])")
_CAPTION_RE = re.compile(
    r"\W*(?:tableau|table|figure|graphique|source|fig\.?|légende)\b", re.I
)
_LOWER_RE = re.compile(r"\W*[a-zà-ÿœ]")
# These three distances are in points.
_TOP = 15
_SET_IN = 15
_SHIFT = 36


def printed_lines(lines):
    """Put together the pieces of one printed line. A wide space can cut it."""
    result = []
    for line in lines:
        last = result[-1] if result else None
        if (
            last
            and abs(line["top"] - last["top"]) < 6
            and line["left"] >= last["right"] - 3
        ):
            result[-1] = {
                **last,
                "text": f"{last['text']} {line['text']}",
                "right": line["right"],
                "top": max(last["top"], line["top"]),
            }
        else:
            result.append(line)
    return result


def _block_lines(lines, text):
    """Return the printed lines of a paragraph.

    find_line() can stop at a wrong place, when the same words stand twice on
    the page. So try three ranges, and keep the one with the closest words.
    """
    wanted = words(text)
    first = find_line(lines, wanted, from_end=False)
    last = find_line(lines, wanted, from_end=True)

    def grow(start, step):
        index = start
        count = len(words(lines[index]["text"]))
        while count < len(wanted) - 2 and 0 <= index + step < len(lines):
            index += step
            count += len(words(lines[index]["text"]))
        return lines[min(start, index) : max(start, index) + 1]

    def distance(part):
        printed = Counter(word for line in part for word in words(line["text"]))
        target = Counter(wanted)
        return sum(((printed - target) + (target - printed)).values())

    ranges = []
    if first is not None and last is not None and first <= last:
        ranges.append(lines[first : last + 1])
    if first is not None:
        ranges.append(grow(first, 1))
    if last is not None:
        ranges.append(grow(last, -1))
    return min(ranges, key=distance, default=[])


# --- Notes ---


def _near(pages, index, step):
    """Return the next or the previous page. One removed page can stand between."""
    other = index + step
    if not 0 <= other < len(pages):
        return None
    page = pages[other]
    return page if abs(page.number - pages[index].number) <= 2 else None


def _label(block):
    match = _NOTE_RE.match(block.text)
    return match.group(1) if match else "previous"


def _is_note(page, block):
    if page.kind == "notes" and block.kind == "list":
        return bool(_ITEM_RE.match(block.text))
    return block.kind == "note"


def _labels(page, start=0):
    """Return the label of each note, from one block to the end of the page."""
    labels = []
    for block in page.blocks[start:]:
        if block.kind == "note":
            labels.append(_label(block))
        elif _is_note(page, block):
            items = map(_ITEM_RE.match, block.text.split("\n"))
            labels.extend(item.group(1) for item in items if item)
    return labels


def _first_note(page):
    """Return the position of the first note, if no heading stands above it."""
    for position, block in enumerate(page.blocks):
        if block.kind == "heading":
            return None
        if _is_note(page, block):
            return position
    return None


def _text(block):
    return block.text or "\n".join(block.paragraphs)


def _list_before_notes(page, after, adjustments):
    """A list ends the page, and the notes of the next page go on with it."""
    block = page.blocks[-1]
    if page.kind != "body" or block.kind != "list" or not after:
        return False
    first = _first_note(after) if after.kind == "notes" else None
    lines = block.text.split("\n")
    items = [_ITEM_RE.match(line) for line in lines]
    if first is None or not items[0]:
        return False
    last = [item.group(1) for item in items if item][-1]
    if _labels(after, first)[0] != str(int(last) + 1):
        return False
    notes = []
    for line, item in zip(lines, items):
        if item:
            number, text = item.groups()
            notes.append(replace(block, kind="note", text=f"[^{number}]: {text}"))
            adjustments.append((f"{number}.", ""))
        elif line.strip():
            notes[-1].text += f"\n    {line.strip()}"
    page.blocks[-1:] = notes
    return True


def _page_between_notes(page, before, after):
    """A long note fills the whole page, between two pages of notes."""
    if page.kind != "body" or not before or not after:
        return False
    if before.kind != "notes" or after.kind != "notes":
        return False
    if any(block.kind != "paragraph" for block in page.blocks):
        return False
    text = "\n    ".join(block.text for block in page.blocks)
    if _CALL_RE.search(text):
        return False
    page.blocks = [replace(page.blocks[0], kind="note", text=f"[^previous]: {text}")]
    return True


def _printed_label(page, adjustments):
    """The model wrote [^previous], but the note has its own number."""
    for position, block in enumerate(page.blocks):
        match = _PRINTED_LABEL_RE.match(block.text) if block.kind == "note" else None
        if match:
            number = match.group(1)
            following = _labels(page, position + 1)
            if not following or following[0] == str(int(number) + 1):
                block.text = f"[^{number}]: {block.text[match.end() :]}"
                adjustments.append((f"{number}.", ""))
                return True
    return False


def _invented_notes(page, raw, adjustments):
    """The text of a digital PDF has every word. A note without them is false."""
    printed = set(words(join_line_hyphens(raw)))

    def is_absent(text):
        wanted = words(markdown_to_text(text))
        return sum(word not in printed for word in wanted) > len(wanted) / 2

    # A page can also be an image, without any text layer.
    if is_absent(page.markdown):
        return False
    false = [
        block
        for block in page.blocks
        if block.kind == "note" and is_absent(_NOTE_RE.sub("", block.text, count=1))
    ]
    adjustments.extend((block.text, "") for block in false)
    page.blocks = [block for block in page.blocks if block not in false]
    return bool(false)


def _repeated_label(page, last):
    """The first note has the number of the last one: it is the same note."""
    first = _first_note(page)
    if page.kind != "notes" or first is None or last is None:
        return False
    block = page.blocks[first]
    text = "\n".join(_text(item) for item in page.blocks if item.kind != "note")
    calls = {"".join(groups) for groups in _CALL_RE.findall(text)}
    calls = {unicodedata.normalize("NFKC", call) for call in calls}
    if block.kind != "note" or _label(block) != last or last in calls:
        return False
    block.text = _NOTE_RE.sub("[^previous]: ", block.text, count=1)
    return True


def _height(page, block):
    lines = _block_lines(page.lines, markdown_to_text(_text(block)))
    return statistics.median(line["height"] for line in lines) if lines else None


def _has_note_size(page, block, before):
    """Compare the size of a paragraph with the note and the text before it."""
    body = [item for item in before.blocks if item.kind in ("paragraph", "quote")]
    if not body:
        return True
    size = _height(page, block)
    note = _height(before, before.blocks[-1])
    text = _height(before, body[-1])
    if size is None or note is None or text is None:
        return False
    return abs(size - note) <= abs(size - text)


def _paragraphs_of_notes(page, before):
    """On a page of notes, a paragraph below a note belongs to this note."""
    if page.kind != "notes":
        return False
    after_note = bool(
        before and before.blocks and _is_note(before, before.blocks[-1])
    )
    kept, note, changed = [], None, False
    for block in page.blocks:
        if _is_note(page, block):
            note = block
        elif block.kind == "heading":
            note, after_note = None, False
        elif block.kind in ("paragraph", "quote", "list"):
            mark = "> " if block.kind == "quote" else ""
            parts = block.paragraphs or block.text.split("\n")
            text = "\n    ".join(mark + part.strip() for part in parts)
            if note:
                note.text += f"\n    {text}"
                changed = True
                continue
            if after_note and _has_note_size(page, block, before):
                block = replace(
                    block, kind="note", text=f"[^previous]: {text}", paragraphs=[]
                )
                note, changed = block, True
        kept.append(block)
    page.blocks = kept
    return changed


def repair_notes(pages, raw_pages, scanned, report, adjustments):
    """Find the notes that the model wrote as text, and the false notes."""
    last = None
    for index, page in enumerate(pages):
        if not page.blocks:
            last = None
            continue
        before, after = _near(pages, index, -1), _near(pages, index, 1)
        repairs = {
            "list before notes": _list_before_notes(page, after, adjustments),
            "page between notes": _page_between_notes(page, before, after),
            "printed label": _printed_label(page, adjustments),
            "invented note": not scanned
            and _invented_notes(page, raw_pages[page.number - 1], adjustments),
            "repeated label": _repeated_label(page, last),
            "paragraphs of a note": _paragraphs_of_notes(page, before),
        }
        for name, changed in repairs.items():
            if changed:
                report["repaired_notes"].append({"page": page.number, "repair": name})
        labels = _labels(page)
        own = [label for label in labels if label != "previous"]
        last = own[-1] if own else last if labels else None


# --- Running titles ---


def _letters(text):
    """Keep only the letters, without their accents."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in text if "a" <= char <= "z")


def _numbers(text):
    return {*re.findall(r"\d+", text), *_ROMAN_RE.findall(text)}


def _top_lines(lines):
    return sorted(printed_lines(lines), key=lambda line: -line["top"])[:2]


def _same_title(text, line, scanned):
    """Compare a title with a printed line. The line can also hold a page number."""
    if not _numbers(text) <= _numbers(line):
        return False
    title, printed = _letters(text), _letters(line)
    if title == printed:
        return True
    return scanned and difflib.SequenceMatcher(None, title, printed).ratio() >= 0.8


def remove_running_titles(pages, title, scanned, report, adjustments):
    """Remove the running titles that the model kept.

    A running title stands at the top of several pages, at the same height. The
    pages on the same side of the book often have the same one. The real heading
    comes before the running titles, so the first one always stays.
    """
    tops = {page.number: _top_lines(page.lines) for page in pages}
    firsts = Counter(
        round(tops[page.number][0]["top"])
        for page in pages
        if page.kind == "body" and tops[page.number]
    )
    usual = firsts.most_common(1)[0][0] if firsts else 0
    known, previous = {_letters(title or "")}, None

    def heights(text, number):
        """Return the height of the top lines of a page that hold this title."""
        return [
            line["top"]
            for line in tops.get(number, [])
            if _same_title(text, line["text"], scanned)
        ]

    def is_running_title(page, text):
        own = heights(text, page.number)
        if not own or not 4 <= len(_letters(text)) <= 80:
            return False
        if abs(own[0] - usual) <= _TOP and (_letters(text), _numbers(text)) == previous:
            return True
        same = [
            step
            for step in (-4, -2, 2, 4)
            if any(abs(top - own[0]) <= _TOP for top in heights(text, page.number + step))
        ]
        return bool(same) and (_letters(text) in known or same[0] < 0)

    for page in pages:
        block = page.blocks[0] if page.blocks else None
        if (
            block
            and page.kind in ("body", "notes", "bibliography")
            and block.kind in ("heading", "paragraph")
        ):
            text = markdown_to_text(block.text).strip("# ")
            if is_running_title(page, text):
                page.blocks.pop(0)
                adjustments.append((block.text, ""))
                report["removed_running_titles"].append(
                    {"page": page.number, "text": text}
                )
        for block in page.blocks:
            if block.kind == "heading":
                text = markdown_to_text(block.text)
                previous = (_letters(text), _numbers(text))
                known.add(previous[0])


# --- Quotations ---


def _usual_indent(pages, margins):
    """Return the most common first line indent of the paragraphs."""
    indents = Counter()
    for page in pages:
        margin = margins[(page.number - 1) % 2]
        lefts = [line["left"] - margin for line in printed_lines(page.lines)]
        for above, left, below in zip(lefts, lefts[1:], lefts[2:]):
            if abs(above) < 4 and abs(below) < 4 and 5 <= left <= 60:
                indents[round(left)] += 1
    return indents.most_common(1)[0][0] if indents else 0


def _right_edges(pages):
    """Return the usual right edge of the even and the odd page indexes."""
    counts = (Counter(), Counter())
    for page in pages:
        counts[(page.number - 1) % 2].update(
            round(line["right"])
            for line in printed_lines(page.lines)
            if len(line["text"]) > 40
        )
    return tuple(count.most_common(1)[0][0] if count else 0 for count in counts)


def _is_quotation(lines, width):
    """Tell if a set-in paragraph is a quotation, and not a centred text."""
    if len(lines) < 2:
        return False
    first, *others = [line["left"] for line in lines]
    right = max(line["right"] for line in lines)
    return (
        max(others) - min(others) <= 6
        and others[0] <= first + 4
        and right - min(first, *others) >= width / 2
    )


def mark_quotations(pages, margins, report):
    """Write a set-in paragraph as a quotation.

    A paragraph is set in when all its lines start further than a first line
    indent. A short one shows too little: it can be a line of a list or a
    centred text. So it becomes a quotation only next to another one.
    """
    limit = max(_SET_IN, _usual_indent(pages, margins) + 8)
    edges = _right_edges(pages)
    flow = [(page, block) for page in pages for block in page.blocks]

    def lines_of(position):
        page, block = flow[position]
        return _block_lines(printed_lines(page.lines), markdown_to_text(_text(block)))

    def offset(position, lines):
        """Return how far a block starts from the body margin, in points."""
        margin = margins[(flow[position][0].number - 1) % 2]
        return min(line["left"] for line in lines) - margin

    def ends_a_list(position, text):
        """Tell if the text ends a list item of the page before. Pass 5 joins them."""
        if not position or not _LOWER_RE.match(text):
            return False
        page, block = flow[position - 1]
        return block.kind == "list" and page is not flow[position][0]

    waiting = {}
    for position, (page, block) in enumerate(flow):
        if page.kind != "body" or block.kind != "paragraph":
            continue
        text = markdown_to_text(block.text)
        if _CAPTION_RE.match(text) or ends_a_list(position, text):
            continue
        lines, side = lines_of(position), (page.number - 1) % 2
        if (
            lines
            and offset(position, lines) > limit
            and max(line["right"] for line in lines) <= edges[side] + 10
        ):
            waiting[position] = lines

    def is_quote(position, other):
        if not 0 <= other < len(flow) or flow[other][1].kind != "quote":
            return False
        return abs(flow[other][0].number - flow[position][0].number) <= 1

    def joins_quotation(position):
        """Tell if a short paragraph belongs to the quotation next to it.

        After a quotation, a line far on the right is a signature. The style
        pass reads it later. Before a quotation, it is a title or a source.
        """
        if not is_quote(position, position - 1):
            return is_quote(position, position + 1)
        lines = lines_of(position - 1)
        if not lines:
            return True
        shift = offset(position, waiting[position]) - offset(position - 1, lines)
        return shift <= _SHIFT

    changed = True
    while changed:
        changed = False
        for position in list(waiting):
            page, block = flow[position]
            side = (page.number - 1) % 2
            width = edges[side] - margins[side]
            if _is_quotation(waiting[position], width) or joins_quotation(position):
                report["marked_quotations"].append(
                    {"page": page.number, "preview": block.text[:80]}
                )
                block.kind, block.paragraphs, block.text = "quote", [block.text], ""
                del waiting[position]
                changed = True
