"""Assemble transcribed pages into one Markdown document.

The pages come first in reading order, then the notes. Only the figure pass
opens the PDF. The other passes work on the page Markdown and on the printed
line positions.
"""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from page_figures import cut_figure, figure_boxes
from page_join import (
    block_offset,
    body_margins,
    book_words,
    continues_quotation,
    find_block,
    join_texts,
    same_paragraph,
)
from page_notes import match_notes
from page_repair import mark_quotations, remove_running_titles, repair_notes
from page_style import (
    escape_dollars,
    heading_case,
    is_signature,
    plain_ordinals,
    signature_line,
    with_table_header,
    word_forms,
)
from page_text import FORMULA_RE, markdown_to_text, words

_REMOVED_KINDS = ("cover", "copyright", "advertisement", "toc", "index", "blank")
_GUARDED_KINDS = ("cover", "copyright", "advertisement")
_FIGURE_LINE_RE = re.compile(r"^!\[[^\]]*\]\([^)]*\)$")
_HEADING_RE = re.compile(r"^#{1,6}\s+")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_NUMBERED_ITEM_RE = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
_CALL_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
_NOTE_RE = re.compile(r"\[\^([^\]\s]+)\]:")
_TOKEN_RE = re.compile(
    r"(?P<explicit>\[\^(?P<explicit_label>[^\]\s]+)\](?!:))"
    r"|(?P<supdigits><sup>(?P<supdigit_label>\d+)</sup>)"
    r"|(?P<supletter><sup>(?P<supletter_label>[A-Za-z])</sup>)"
    r"|(?P<unidigit>[⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
    r"|(?P<uniletter>[ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ]+)"
)
_SUPERSCRIPTS_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ]")
_FINAL_PUNCT_RE = re.compile(r"[.!?…:;»”\"][\s\d)»”\"*]*$")
_LOWERCASE_START_RE = re.compile(r"[«“\"(\s*]*[a-zà-ÿœ]")
_CAPTION_RE = re.compile(
    r"\W*(?:tableau|table|figure|graphique|source|fig\.?|légende)\b", re.I
)
_TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-{3,}:?\s*\|)+\s*$")


@dataclass
class Block:
    kind: str
    text: str = ""
    paragraphs: list = field(default_factory=list)


@dataclass
class Note:
    page: int
    label: str
    paragraphs: list
    kind: str = "body"
    matched: bool = False
    new_label: str = ""


@dataclass
class Page:
    number: int
    kind: str
    markdown: str
    source_markdown: str
    lines: list
    blocks: list = field(default_factory=list)


def _strip_quote(line):
    return re.sub(r"^\s*>\s?", "", line)


def is_separator_line(line):
    """Tell if a line contains only stars or the star separator sign."""
    text = line.strip()
    if not text:
        return False
    if text == "⁂":
        return True
    return bool(re.fullmatch(r"(?:\\?\*[ \t]*)+", text))


def _starts_block(lines, index):
    line = lines[index]
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith(">"):
        return True
    if line.startswith("[^"):
        return True
    if line.lstrip().startswith("|"):
        return True
    if stripped.startswith("$$"):
        return True
    if _HEADING_RE.match(line.lstrip()):
        return True
    if _FIGURE_LINE_RE.match(stripped):
        return True
    if is_separator_line(line):
        return True
    if _LIST_ITEM_RE.match(line):
        return True
    return False


def _starts_new_paragraph(line):
    text = line.lstrip()
    return text.startswith(("«", "“", "–"))


def _split_text_lines(raw_lines, page_lines, counts, adjustments=None):
    paragraphs = []
    for raw in raw_lines:
        line = raw.strip()
        if not line:
            continue
        if not paragraphs:
            paragraphs.append(line)
            continue
        previous = paragraphs[-1]
        if _starts_new_paragraph(line):
            paragraphs.append(line)
            continue
        if same_paragraph(
            page_lines,
            markdown_to_text(previous),
            page_lines,
            markdown_to_text(line),
        ):
            joined = join_texts(previous, line, counts)
            if adjustments is not None and joined != f"{previous} {line}":
                adjustments.append((f"{previous}\n{line}", joined))
            paragraphs[-1] = joined
        else:
            paragraphs.append(line)
    return paragraphs


def _parse_quote_contents(contents, page_lines, counts, adjustments=None):
    is_callout = bool(contents and contents[0].strip() == "[!NOTE]")
    if is_callout:
        contents = contents[1:]
    last_empty = -1
    for index, content in enumerate(contents):
        if not content.strip():
            last_empty = index
    paragraphs = []
    tail_lines = []
    if last_empty >= 0 and any(content.strip() for content in contents[last_empty + 1 :]):
        prefix = contents[:last_empty]
        tail_lines = [
            content.strip()
            for content in contents[last_empty + 1 :]
            if content.strip()
        ]
    else:
        prefix = contents
    segments = []
    current = []
    for content in prefix:
        if not content.strip():
            if current:
                segments.append(current)
                current = []
        else:
            current.append(content)
    if current:
        segments.append(current)
    for segment in segments:
        paragraphs.extend(_split_text_lines(segment, page_lines, counts, adjustments))
    signature_done = False
    if tail_lines and paragraphs and not is_callout:
        candidate = " ".join(tail_lines)
        if is_signature(
            page_lines,
            markdown_to_text(candidate),
            markdown_to_text(paragraphs[-1]),
        ):
            paragraphs.append(candidate)
            signature_done = True
    if tail_lines and not signature_done:
        paragraphs.extend(_split_text_lines(tail_lines, page_lines, counts, adjustments))
    if is_callout:
        return Block("callout", paragraphs=paragraphs)
    return Block("quote", paragraphs=paragraphs)


def split_blocks(markdown, page_lines=None, counts=None, adjustments=None):
    """Split the Markdown of one page into blocks."""
    markdown = with_table_header(markdown or "")
    page_lines = page_lines or []
    counts = counts if counts is not None else Counter()
    raw_lines = markdown.split("\n")
    blocks = []
    index = 0
    total = len(raw_lines)
    while index < total:
        line = raw_lines[index]
        if not line.strip():
            index += 1
            continue
        stripped = line.strip()
        if stripped.startswith(">"):
            contents = []
            while index < total and raw_lines[index].lstrip().startswith(">"):
                contents.append(_strip_quote(raw_lines[index]))
                index += 1
            blocks.append(
                _parse_quote_contents(contents, page_lines, counts, adjustments)
            )
            continue
        if line.startswith("[^"):
            note_lines = [line]
            index += 1
            while index < total:
                following = raw_lines[index]
                if following.startswith(("    ", "\t")):
                    note_lines.append(following)
                    index += 1
                elif not following.strip():
                    ahead = index + 1
                    while ahead < total and not raw_lines[ahead].strip():
                        ahead += 1
                    if ahead < total and raw_lines[ahead].startswith(("    ", "\t")):
                        note_lines.append(following)
                        index += 1
                    else:
                        break
                else:
                    break
            blocks.append(Block("note", text="\n".join(note_lines)))
            continue
        if line.lstrip().startswith("|"):
            table_lines = []
            while index < total and raw_lines[index].lstrip().startswith("|"):
                table_lines.append(raw_lines[index])
                index += 1
            blocks.append(Block("table", text="\n".join(table_lines)))
            continue
        if stripped.startswith("$$"):
            formula_lines = [line]
            index += 1
            if not (len(stripped) > 2 and stripped.endswith("$$")):
                while index < total:
                    formula_lines.append(raw_lines[index])
                    index += 1
                    if raw_lines[index - 1].strip().endswith("$$"):
                        break
            blocks.append(Block("formula", text="\n".join(formula_lines)))
            continue
        if _HEADING_RE.match(line.lstrip()):
            blocks.append(Block("heading", text=line.strip()))
            index += 1
            continue
        if _FIGURE_LINE_RE.match(stripped):
            blocks.append(Block("figure", text=stripped))
            index += 1
            continue
        if is_separator_line(line):
            blocks.append(Block("separator", text=stripped))
            index += 1
            continue
        if _LIST_ITEM_RE.match(line):
            list_lines = [line]
            index += 1
            while index < total:
                following = raw_lines[index]
                if not following.strip():
                    ahead = index + 1
                    while ahead < total and not raw_lines[ahead].strip():
                        ahead += 1
                    if ahead < total and _LIST_ITEM_RE.match(raw_lines[ahead]):
                        list_lines.append(following)
                        index += 1
                        continue
                    break
                if (
                    _LIST_ITEM_RE.match(following)
                    or following.startswith(("    ", "\t"))
                    or following.startswith(" ")
                ):
                    list_lines.append(following)
                    index += 1
                else:
                    break
            blocks.append(Block("list", text="\n".join(list_lines).rstrip()))
            continue
        paragraph_lines = []
        while index < total and raw_lines[index].strip():
            if paragraph_lines and _starts_block(raw_lines, index):
                break
            paragraph_lines.append(raw_lines[index])
            index += 1
        for paragraph in _split_text_lines(
            paragraph_lines, page_lines, counts, adjustments
        ):
            blocks.append(Block("paragraph", text=paragraph))
    return blocks


def render_block(block):
    if block.kind == "quote":
        return "\n>\n".join(f"> {paragraph}" for paragraph in block.paragraphs)
    if block.kind == "callout":
        body = "\n>\n".join(f"> {paragraph}" for paragraph in block.paragraphs)
        if body:
            return "> [!NOTE]\n" + body
        return "> [!NOTE]"
    return block.text


def render_blocks(blocks):
    return "\n\n".join(
        text for text in (render_block(block) for block in blocks) if text
    )


def _plain_block(block):
    return markdown_to_text(render_block(block))


def _is_back_to_toc(line):
    text = line.strip()
    if not text:
        return False
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*_`]", "", text)
    text = text.strip().strip("[]").strip()
    text = text.rstrip(" .,;:!?")
    return text.lower() == "retour à la table des matières"


def _remove_back_to_toc_lines(markdown):
    kept = []
    removed = []
    for line in markdown.split("\n"):
        if _is_back_to_toc(line):
            removed.append(line)
        else:
            kept.append(line)
    return "\n".join(kept), removed


def remove_back_to_toc(markdown):
    """Remove the navigation links back to the table of contents."""
    cleaned, _ = _remove_back_to_toc_lines(markdown)
    return cleaned


def _count_words(markdown):
    return len(words(markdown_to_text(markdown)))


def filter_pages(pages, report, adjustments=None):
    """Pass 1: remove pages that are not part of the author's text."""
    long_bodies = [
        index
        for index, page in enumerate(pages)
        if page.kind == "body" and _count_words(page.markdown) > 150
    ]
    first_long = min(long_bodies) if long_bodies else len(pages)
    last_long = max(long_bodies) if long_bodies else -1
    kept = []
    for index, page in enumerate(pages):
        remove = False
        word_count = _count_words(page.markdown)
        if page.kind in ("cover", "blank") and word_count > 100:
            remove = False
        elif page.kind in _GUARDED_KINDS:
            remove = index < first_long or index > last_long
        elif page.kind in _REMOVED_KINDS:
            remove = True
        if remove:
            report["removed_pages"].append(
                {
                    "page": page.number,
                    "kind": page.kind,
                    "preview": page.markdown[:80],
                }
            )
            continue
        cleaned, removed_lines = _remove_back_to_toc_lines(page.markdown)
        page.markdown = cleaned
        report["removed_nav_lines"] += len(removed_lines)
        if adjustments is not None:
            for line in removed_lines:
                adjustments.append((line, ""))
        kept.append(page)
    return kept


def _save_image(image, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")
    image.close()


def replace_figures(page_markdown, page_number, pdf_page, images_dir, report):
    """Pass 2: cut the figures of one page and replace their markers."""
    marker = "![](figure)"
    count = page_markdown.count(marker)
    if not count:
        return page_markdown
    boxes = figure_boxes(pdf_page, page_markdown)
    if len(boxes) != count:
        boxes = []
    if boxes:
        replacements = []
        for number, box in enumerate(boxes, start=1):
            name = f"page-{page_number:04d}-{number}.png"
            image = cut_figure(pdf_page, box)
            _save_image(image, Path(images_dir) / name)
            replacements.append(f"![](images/{name})")
    else:
        name = f"page-{page_number:04d}.png"
        image = cut_figure(pdf_page, None)
        _save_image(image, Path(images_dir) / name)
        replacements = [f"![](images/{name})"] * count
        report["full_page_figures"].append(page_number)
    parts = page_markdown.split(marker)
    result = parts[0]
    for replacement, part in zip(replacements, parts[1:]):
        result += replacement + part
    return result


def _parse_note_block(text, page):
    lines = text.split("\n")
    match = _NOTE_RE.match(lines[0])
    label = match.group(1) if match else "previous"
    first = lines[0][match.end() :].strip() if match else ""
    paragraphs = [first] if first else []
    for line in lines[1:]:
        if not line.strip():
            continue
        if line.startswith("    "):
            paragraph = line[4:].strip()
        elif line.startswith("\t"):
            paragraph = line[1:].strip()
        else:
            paragraph = line.strip()
        if paragraph:
            paragraphs.append(paragraph)
    if not paragraphs:
        paragraphs = [""]
    return Note(page=page, label=label, paragraphs=paragraphs)


def _parse_numbered_notes(block, page):
    notes = []
    current = None
    for line in block.text.split("\n"):
        match = _NUMBERED_ITEM_RE.match(line)
        if match:
            if current is not None:
                notes.append(current)
            current = [match.group(1), [match.group(2).strip()]]
        elif current is not None and line.strip():
            current[1].append(line.strip())
    if current is not None:
        notes.append(current)
    return [
        Note(page=page, label=label, paragraphs=paragraphs)
        for label, paragraphs in notes
    ]


def _note_needs_join(last, first):
    plain_last = markdown_to_text(last).strip()
    plain_first = markdown_to_text(first).lstrip()
    if not _FINAL_PUNCT_RE.search(plain_last):
        return True
    return bool(_LOWERCASE_START_RE.match(plain_first))


def _collect_notes(pages, counts, report, adjustments=None):
    notes = []
    notes_by_page = {}
    for page in pages:
        kept_blocks = []
        page_notes = []
        for block in page.blocks:
            if block.kind == "note":
                note = _parse_note_block(block.text, page.number)
                note.kind = page.kind
                page_notes.append(note)
                continue
            if page.kind == "notes" and block.kind == "list":
                list_notes = _parse_numbered_notes(block, page.number)
                if list_notes:
                    for note in list_notes:
                        note.kind = page.kind
                        if adjustments is not None:
                            adjustments.append((f"{note.label}.", ""))
                    page_notes.extend(list_notes)
                    continue
            kept_blocks.append(block)
        page.blocks = kept_blocks
        notes.extend(page_notes)
        notes_by_page[page.number] = page_notes
    processed = []
    for note in notes:
        if note.label == "previous":
            candidates = [item for item in processed if item.page < note.page]
            if candidates:
                target = candidates[-1]
                continuation = note.paragraphs
                if continuation:
                    if target.paragraphs and _note_needs_join(
                        target.paragraphs[-1], continuation[0]
                    ):
                        joined = join_texts(
                            target.paragraphs[-1], continuation[0], counts
                        )
                        if adjustments is not None:
                            adjustments.append(
                                (
                                    f"{target.paragraphs[-1]}\n{continuation[0]}",
                                    joined,
                                )
                            )
                        target.paragraphs[-1] = joined
                        target.paragraphs.extend(continuation[1:])
                    else:
                        target.paragraphs.extend(continuation)
                continue
            report["previous_without_note"].append(note.page)
        processed.append(note)
    return processed, notes_by_page


def _block_slots(blocks):
    slots = []
    for block in blocks:
        if block.kind in ("quote", "callout"):
            for index in range(len(block.paragraphs)):
                slots.append((block, index))
        elif block.kind in ("formula", "figure", "separator"):
            continue
        elif block.text:
            slots.append((block, None))
    return slots


def _get_slot(block, index):
    if index is None:
        return block.text
    return block.paragraphs[index]


def _set_slot(block, index, value):
    if index is None:
        block.text = value
    else:
        block.paragraphs[index] = value


def _normalize_superscript(text):
    return unicodedata.normalize("NFKC", text)


def _inside_formula(text, start, end):
    for match in FORMULA_RE.finditer(text):
        if match.start() <= start and end <= match.end():
            return True
    return False


def _scan_calls(pages, notes, report):
    explicit_by_page = {}
    for page in pages:
        labels = set()
        for block, _ in _block_slots(page.blocks):
            text = block.text if _ is None else block.paragraphs[_]
            for match in _CALL_RE.finditer(text):
                labels.add(match.group(1))
        explicit_by_page[page.number] = labels
    labels_on_page = {}
    for note in notes:
        labels_on_page.setdefault(note.page, set()).add(note.label)

    occurrences = []
    slot_spans = []
    for page in pages:
        slots = _block_slots(page.blocks)
        page_note_labels = labels_on_page.get(page.number, set())
        page_explicit = explicit_by_page.get(page.number, set())
        for block, index in slots:
            text = _get_slot(block, index)
            spans = []
            for match in _TOKEN_RE.finditer(text):
                if _inside_formula(text, match.start(), match.end()):
                    continue
                raw = match.group(0)
                kind = None
                label = None
                if match.group("explicit") is not None:
                    kind = "explicit"
                    label = match.group("explicit_label")
                elif match.group("supdigits") is not None:
                    kind = "sup_digits"
                    label = match.group("supdigit_label")
                elif match.group("supletter") is not None:
                    kind = "sup_letter"
                    label = match.group("supletter_label")
                elif match.group("unidigit") is not None:
                    kind = "sup_digits"
                    label = _normalize_superscript(raw)
                elif match.group("uniletter") is not None:
                    kind = "sup_letter"
                    label = _normalize_superscript(raw)
                if kind == "sup_letter":
                    if label not in page_note_labels or label in page_explicit:
                        continue
                occurrence = {
                    "page": page.number,
                    "label": label,
                    "raw": raw,
                    "kind": kind,
                }
                occ_id = len(occurrences)
                occurrences.append(occurrence)
                spans.append((match.start(), match.end(), occ_id))
            slot_spans.append((page.number, block, index, spans))

    call_pairs = [(item["page"], item["label"]) for item in occurrences]
    text_pairs = [(note.page, note.label) for note in notes]
    # A notes section can start at the bottom of the page before its first page.
    section = {page.number for page in pages if page.kind == "notes"}
    section |= {number - 1 for number in section}
    pairs = match_notes(
        call_pairs,
        text_pairs,
        section=section,
        page_texts={page.number: render_blocks(page.blocks) for page in pages},
        note_texts=[" ".join(note.paragraphs) for note in notes],
    )
    text_to_call = {text_index: call_index for call_index, text_index in pairs.items()}
    new_number = 0
    replacements = {}
    for call_index, occurrence in enumerate(occurrences):
        if call_index in pairs:
            text_index = pairs[call_index]
            note = notes[text_index]
            new_number += 1
            note.matched = True
            note.new_label = str(new_number)
            replacements[call_index] = f"[^{new_number}]"
            report["note_pairs"].append(
                {
                    "call_page": occurrence["page"],
                    "number": occurrence["label"],
                    "note_page": note.page,
                    "note_label": note.label,
                    "new_number": new_number,
                }
            )
        elif occurrence["kind"] == "explicit":
            replacements[call_index] = f"<sup>{occurrence['label']}</sup>"
            report["unmatched_calls"].append(
                {
                    "page": occurrence["page"],
                    "label": occurrence["label"],
                }
            )
        else:
            replacements[call_index] = occurrence["raw"]
            report["unmatched_superscripts"].append(
                {
                    "page": occurrence["page"],
                    "raw": occurrence["raw"],
                }
            )
    for page_number, block, index, spans in slot_spans:
        if not spans:
            continue
        text = _get_slot(block, index)
        for start, end, occ_id in reversed(spans):
            text = text[:start] + replacements[occ_id] + text[end:]
        _set_slot(block, index, text)
    for note in notes:
        if not note.matched:
            report["orphan_notes"].append(
                {
                    "page": note.page,
                    "label": note.label,
                    "preview": (note.paragraphs[0] if note.paragraphs else "")[:80],
                }
            )


def _remove_notes_headings(pages, notes_by_page, report, adjustments=None):
    for page in pages:
        if page.kind != "notes":
            continue
        page_notes = notes_by_page.get(page.number, [])
        if not page_notes:
            continue
        if all(note.matched for note in page_notes):
            kept = []
            for block in page.blocks:
                if block.kind == "heading":
                    report["removed_notes_headings"].append(
                        {"page": page.number, "text": block.text}
                    )
                    if adjustments is not None:
                        adjustments.append((block.text, ""))
                    continue
                kept.append(block)
            page.blocks = kept


def _apply_style_to_heading(text, forms):
    match = re.match(r"^(#{1,6})\s+(.*)$", text.strip())
    if not match:
        return text
    level, title = match.group(1), match.group(2).strip()
    title = heading_case(title, forms)
    if title.startswith("**") and title.endswith("**") and len(title) > 4:
        inner = title[2:-2]
        if "**" not in inner:
            title = inner.strip()
    elif title.startswith("*") and title.endswith("*") and len(title) > 2:
        inner = title[1:-1]
        if "*" not in inner:
            title = inner.strip()
    return f"{level} {title}"


def _quote_heading_to_bold(paragraph, forms):
    match = re.match(r"^(#{1,6})\s+(.*)$", paragraph.strip())
    if not match:
        bold = re.fullmatch(r"\*\*([^*]+)\*\*", paragraph.strip())
        if bold:
            title = heading_case(bold.group(1).strip(), forms)
            return f"**{title}**"
        return paragraph
    title = heading_case(match.group(2).strip(), forms)
    if title.startswith("**") and title.endswith("**"):
        return title
    if title.startswith("*") and title.endswith("*") and len(title) > 2:
        inner = title[1:-1]
        if "*" not in inner:
            title = inner.strip()
    return f"**{title}**"


def merge_adjacent_quotes(blocks):
    """Pass 4 rule 6: merge adjacent ordinary quotes or adjacent callouts."""
    merged = []
    for block in blocks:
        if (
            merged
            and block.kind == "quote"
            and merged[-1].kind == "quote"
            and not (
                merged[-1].paragraphs
                and merged[-1].paragraphs[-1].startswith("-- ")
            )
        ):
            merged[-1].paragraphs.extend(block.paragraphs)
            continue
        if merged and block.kind == "callout" and merged[-1].kind == "callout":
            merged[-1].paragraphs.extend(block.paragraphs)
            continue
        merged.append(block)
    return merged


def apply_style(pages, notes, raw_pages, report):
    """Pass 4: headings, separators, signatures, quotes and ordinals."""
    forms = word_forms(raw_pages)
    for page in pages:
        page_lines = page.lines
        page_blocks = page.blocks
        for block in page_blocks:
            if block.kind == "heading":
                block.text = _apply_style_to_heading(block.text, forms)
            elif block.kind in ("quote", "callout"):
                block.paragraphs = [
                    _quote_heading_to_bold(paragraph, forms)
                    for paragraph in block.paragraphs
                ]
        index = 0
        while index < len(page_blocks):
            block = page_blocks[index]
            if block.kind == "quote":
                if len(block.paragraphs) >= 2:
                    last = block.paragraphs[-1]
                    before = block.paragraphs[-2]
                    if is_signature(
                        page_lines, markdown_to_text(last), markdown_to_text(before)
                    ):
                        block.paragraphs[-1] = signature_line(last)
                if index + 1 < len(page_blocks):
                    following = page_blocks[index + 1]
                    if following.kind == "paragraph":
                        before = block.paragraphs[-1] if block.paragraphs else ""
                        if before.startswith("-- ") and len(block.paragraphs) >= 2:
                            before = block.paragraphs[-2]
                        if is_signature(
                            page_lines,
                            markdown_to_text(following.text),
                            markdown_to_text(before),
                        ):
                            block.paragraphs.append(signature_line(following.text))
                            page_blocks.pop(index + 1)
                            continue
            index += 1
        has_separator = any(block.kind == "separator" for block in page_blocks)
        for block in page_blocks:
            if block.kind == "separator":
                block.text = "---"
        raw = raw_pages[page.number - 1] if page.number - 1 < len(raw_pages) else ""
        if not has_separator and any(
            is_separator_line(line) for line in raw.splitlines()
        ):
            report["missing_separators"].append(page.number)
        page.blocks = merge_adjacent_quotes(page.blocks)
        for block in page.blocks:
            if block.kind in ("quote", "callout"):
                block.paragraphs = [plain_ordinals(p) for p in block.paragraphs]
            elif block.kind != "figure":
                block.text = plain_ordinals(block.text)
    for note in notes:
        note.paragraphs = [plain_ordinals(paragraph) for paragraph in note.paragraphs]
    return forms


def _lines_for(lines_by_page, page_number):
    if not lines_by_page:
        return []
    if isinstance(lines_by_page, dict):
        return lines_by_page.get(page_number, [])
    if 0 <= page_number - 1 < len(lines_by_page):
        return lines_by_page[page_number - 1]
    return []


def _margins_for(lines_by_page, pages):
    if not lines_by_page:
        return (0, 0)
    if isinstance(lines_by_page, dict):
        maximum = max(lines_by_page) if lines_by_page else 0
        book_lines = [lines_by_page.get(number, []) for number in range(1, maximum + 1)]
    else:
        book_lines = list(lines_by_page)
    return body_margins(book_lines)


def _ends_with_punctuation(block):
    if block.kind in ("quote", "callout"):
        if not block.paragraphs:
            return True
        text = markdown_to_text(block.paragraphs[-1]).strip()
    elif block.kind == "list":
        lines = [line for line in block.text.split("\n") if line.strip()]
        text = markdown_to_text(lines[-1]).strip() if lines else ""
    else:
        text = markdown_to_text(block.text).strip()
    return bool(_FINAL_PUNCT_RE.search(text))


def _ends_with_signature(block):
    if block.kind != "quote" or not block.paragraphs:
        return False
    return block.paragraphs[-1].startswith("-- ")


def _append_joined_text(block, text, counts, adjustments):
    if block.kind == "paragraph":
        joined = join_texts(block.text, text, counts)
        if adjustments is not None:
            adjustments.append((f"{block.text}\n{text}", joined))
        block.text = joined
    elif block.kind in ("quote", "callout"):
        if block.paragraphs:
            joined = join_texts(block.paragraphs[-1], text, counts)
            if adjustments is not None:
                adjustments.append((f"{block.paragraphs[-1]}\n{text}", joined))
            block.paragraphs[-1] = joined
        else:
            block.paragraphs.append(text)
    elif block.kind == "list":
        lines = block.text.split("\n")
        joined = join_texts(lines[-1], text, counts)
        if adjustments is not None:
            adjustments.append((f"{lines[-1]}\n{text}", joined))
        lines[-1] = joined
        block.text = "\n".join(lines)


def _split_table_row(line):
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _table_has_separator(lines):
    return len(lines) >= 2 and bool(_TABLE_SEP_RE.match(lines[1].strip()))


def _table_columns(lines):
    target = lines[1] if _table_has_separator(lines) else lines[0]
    return len(_split_table_row(target))


def _row_is_empty(line):
    return all(not cell for cell in _split_table_row(line))


def _rows_equal(first, second):
    left = [cell.casefold() for cell in _split_table_row(first)]
    right = [cell.casefold() for cell in _split_table_row(second)]
    return [cell for cell in left if cell] == [cell for cell in right if cell]


def _is_caption(block):
    if block.kind != "paragraph":
        return False
    plain = markdown_to_text(block.text).strip()
    return bool(_CAPTION_RE.match(plain))


def _quote_offset(lines, block, margin):
    if block.kind in ("quote", "callout") and block.paragraphs:
        offset = block_offset(lines, markdown_to_text(block.paragraphs[-1]), margin)
        if offset is not None:
            return offset
    return block_offset(lines, _plain_block(block), margin)


def join_pages(pages, lines_by_page, counts, margins, report, adjustments=None):
    """Pass 5: join paragraphs, quotes, callouts, tables and figures."""
    pages = [page for page in pages if page.blocks or page.markdown]
    for index in range(1, len(pages)):
        left_page = pages[index - 1]
        right_page = pages[index]
        if not left_page.blocks or not right_page.blocks:
            continue
        left_blocks = left_page.blocks
        right_blocks = right_page.blocks
        A = left_blocks[-1]
        B = right_blocks[0]
        if _ends_with_signature(A):
            continue
        lines_left = left_page.lines
        lines_right = right_page.lines
        margin_left = margins[(left_page.number - 1) % 2]
        margin_right = margins[(right_page.number - 1) % 2]

        def offset_of(block):
            offset = _quote_offset(lines_left, block, margin_left)
            if offset is None:
                report["missing_offsets"].append(left_page.number)
            return offset

        def record_join(old, new):
            if adjustments is not None:
                adjustments.append((old, new))

        # Rule: ordinary quotation continues on the next page.
        if A.kind == "quote":
            quote_offset = offset_of(A)
            if B.kind == "paragraph":
                if quote_offset is not None and continues_quotation(
                    lines_right,
                    markdown_to_text(B.text),
                    margin_right,
                    quote_offset,
                ):
                    converted = []
                    while right_blocks and right_blocks[0].kind == "paragraph":
                        candidate = right_blocks[0]
                        if converted and not continues_quotation(
                            lines_right,
                            markdown_to_text(candidate.text),
                            margin_right,
                            quote_offset,
                        ):
                            break
                        converted.append(candidate.text)
                        right_blocks.pop(0)
                    if converted:
                        if A.paragraphs and same_paragraph(
                            lines_left,
                            markdown_to_text(A.paragraphs[-1]),
                            lines_right,
                            markdown_to_text(converted[0]),
                        ):
                            joined = join_texts(A.paragraphs[-1], converted[0], counts)
                            record_join(f"{A.paragraphs[-1]}\n{converted[0]}", joined)
                            A.paragraphs.pop()
                            if not A.paragraphs:
                                left_blocks.pop()
                            converted[0] = joined
                        right_blocks.insert(0, Block("quote", paragraphs=converted))
                        report["extended_quotes"].append(
                            {"from": left_page.number, "to": right_page.number}
                        )
                    continue
            elif B.kind == "quote" and B.paragraphs:
                changed = False
                if same_paragraph(
                    lines_left,
                    markdown_to_text(A.paragraphs[-1]),
                    lines_right,
                    markdown_to_text(B.paragraphs[0]),
                ):
                    joined = join_texts(A.paragraphs[-1], B.paragraphs[0], counts)
                    record_join(f"{A.paragraphs[-1]}\n{B.paragraphs[0]}", joined)
                    A.paragraphs.pop()
                    if not A.paragraphs:
                        left_blocks.pop()
                    B.paragraphs[0] = joined
                    changed = True
                if quote_offset is not None:
                    moved = []
                    while len(right_blocks) > 1 and right_blocks[1].kind == "paragraph":
                        candidate = right_blocks[1]
                        if not continues_quotation(
                            lines_right,
                            markdown_to_text(candidate.text),
                            margin_right,
                            quote_offset,
                        ):
                            break
                        moved.append(candidate.text)
                        right_blocks.pop(1)
                    if moved:
                        B.paragraphs.extend(moved)
                        changed = True
                if changed:
                    report["extended_quotes"].append(
                        {"from": left_page.number, "to": right_page.number}
                    )
                continue

        # Rule: callout continues on the next page.
        if A.kind == "callout" and B.kind in ("paragraph", "quote", "callout"):
            quote_offset = offset_of(A)
            if quote_offset is not None:
                if B.kind == "callout":
                    starts_callout = True
                elif B.kind == "quote":
                    starts_callout = continues_quotation(
                        lines_right, _plain_block(B), margin_right, quote_offset
                    )
                else:
                    starts_callout = continues_quotation(
                        lines_right,
                        markdown_to_text(B.text),
                        margin_right,
                        quote_offset,
                    )
                if starts_callout:
                    if B.kind == "callout":
                        while len(right_blocks) > 1 and right_blocks[1].kind == "paragraph":
                            candidate = right_blocks[1]
                            if not continues_quotation(
                                lines_right,
                                markdown_to_text(candidate.text),
                                margin_right,
                                quote_offset,
                            ):
                                break
                            B.paragraphs.append(candidate.text)
                            right_blocks.pop(1)
                    elif B.kind == "quote":
                        moved = list(B.paragraphs)
                        right_blocks.pop(0)
                        while right_blocks and right_blocks[0].kind == "paragraph":
                            candidate = right_blocks[0]
                            if not continues_quotation(
                                lines_right,
                                markdown_to_text(candidate.text),
                                margin_right,
                                quote_offset,
                            ):
                                break
                            moved.append(candidate.text)
                            right_blocks.pop(0)
                        right_blocks.insert(0, Block("callout", paragraphs=moved))
                    else:
                        moved = []
                        while right_blocks and right_blocks[0].kind == "paragraph":
                            candidate = right_blocks[0]
                            if moved and not continues_quotation(
                                lines_right,
                                markdown_to_text(candidate.text),
                                margin_right,
                                quote_offset,
                            ):
                                break
                            moved.append(candidate.text)
                            right_blocks.pop(0)
                        right_blocks.insert(0, Block("callout", paragraphs=moved))
                    if right_page.number not in report["callout_pages"]:
                        report["callout_pages"].append(right_page.number)
                    report["extended_callouts"].append(
                        {"from": left_page.number, "to": right_page.number}
                    )
                    continue

        # Rule: two paragraphs.
        if A.kind == "paragraph" and B.kind == "paragraph":
            if same_paragraph(
                lines_left,
                markdown_to_text(A.text),
                lines_right,
                markdown_to_text(B.text),
            ):
                joined = join_texts(A.text, B.text, counts)
                record_join(f"{A.text}\n{B.text}", joined)
                left_blocks.pop()
                B.text = joined
                report["pages_joined"].append(
                    {"from": left_page.number, "to": right_page.number, "kind": "paragraph"}
                )
                continue

        # Rule: two tables with the same number of columns.
        if A.kind == "table" and B.kind == "table":
            left_lines = A.text.split("\n")
            right_lines = B.text.split("\n")
            if _table_columns(left_lines) == _table_columns(right_lines):
                header = right_lines[0]
                rows = right_lines[2:] if _table_has_separator(right_lines) else right_lines[1:]
                extra = []
                if not _row_is_empty(header) and not _rows_equal(header, left_lines[0]):
                    extra.append(header)
                elif not _row_is_empty(header):
                    record_join(header, "")
                extra.extend(rows)
                B.text = "\n".join(left_lines + extra)
                left_blocks.pop()
                report["pages_joined"].append(
                    {"from": left_page.number, "to": right_page.number, "kind": "table"}
                )
                continue

        # Rule: list item followed by a lowercase paragraph.
        if A.kind == "list" and B.kind == "paragraph":
            if _LOWERCASE_START_RE.match(markdown_to_text(B.text).lstrip()):
                _append_joined_text(A, B.text, counts, adjustments)
                right_blocks.pop(0)
                report["pages_joined"].append(
                    {"from": left_page.number, "to": right_page.number, "kind": "list"}
                )
                continue

        # Rule: a figure or its caption at the end of the left page.
        if A.kind == "figure" or (
            A.kind == "paragraph"
            and len(left_blocks) >= 2
            and left_blocks[-2].kind == "figure"
        ):
            figure_index = len(left_blocks) - 1 if A.kind == "figure" else len(left_blocks) - 2
            if figure_index >= 1:
                before = left_blocks[figure_index - 1]
                if not _ends_with_punctuation(before):
                    if B.kind == "paragraph":
                        _append_joined_text(before, B.text, counts, adjustments)
                        right_blocks.pop(0)
                        report["pages_joined"].append(
                            {"from": left_page.number, "to": right_page.number, "kind": "figure"}
                        )
                        continue
                    if B.kind == "quote" and B.paragraphs:
                        _append_joined_text(before, B.paragraphs[0], counts, adjustments)
                        B.paragraphs.pop(0)
                        if not B.paragraphs:
                            right_blocks.pop(0)
                        report["pages_joined"].append(
                            {"from": left_page.number, "to": right_page.number, "kind": "figure"}
                        )
                        continue

        # Rule: a figure at the start of the right page.
        if B.kind == "figure":
            if not _ends_with_punctuation(A):
                candidate_index = 1
                if (
                    candidate_index < len(right_blocks)
                    and _is_caption(right_blocks[candidate_index])
                ):
                    candidate_index += 1
                if (
                    candidate_index < len(right_blocks)
                    and right_blocks[candidate_index].kind == "paragraph"
                ):
                    candidate = right_blocks[candidate_index]
                    _append_joined_text(A, candidate.text, counts, adjustments)
                    right_blocks.pop(candidate_index)
                    report["pages_joined"].append(
                        {"from": left_page.number, "to": right_page.number, "kind": "figure"}
                    )
                    continue

    all_blocks = []
    for page in pages:
        all_blocks.extend(page.blocks)
    all_blocks = merge_adjacent_quotes(all_blocks)
    return all_blocks


def single_line_formulas(markdown):
    """Put every $$ formula on one line."""
    pattern = re.compile(r"\$\$(.+?)\$\$", re.S)

    def replace(match):
        inner = match.group(1)
        if "\n" not in inner:
            return match.group(0)
        return "$$" + re.sub(r"\s*\n\s*", " ", inner).strip() + "$$"

    return pattern.sub(replace, markdown)


def apply_dollar_style(markdown):
    return escape_dollars(single_line_formulas(markdown))


def _count_tokens(text):
    text = plain_ordinals(text or "")
    text = re.sub(r"\[\^[^\]]+\]:?", " ", text)
    text = re.sub(r"<sup>[^<]*</sup>", " ", text)
    text = _SUPERSCRIPTS_RE.sub("", text)
    plain = markdown_to_text(text)
    plain = unicodedata.normalize("NFKD", plain.lower())
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    return words(plain)


def _word_counter(text):
    return Counter(_count_tokens(text))


def check_words(kept_pages, final_markdown, adjustments):
    """Pass 7: check that no word is lost or added without a known reason."""
    source = Counter()
    for page in kept_pages:
        source.update(_word_counter(page.source_markdown))
    for old, new in adjustments:
        source.subtract(_word_counter(old))
        source.update(_word_counter(new))
    final = _word_counter(final_markdown)
    missing = source - final
    added = final - source
    if missing or added:
        raise ValueError(
            "word check failed: "
            f"missing={dict(missing)} added={dict(added)}"
        )
    return sum(source.values()), sum(final.values())


def _render_note(note):
    first = note.paragraphs[0] if note.paragraphs else ""
    lines = [f"[^{note.new_label}]: {first}".rstrip()]
    for paragraph in note.paragraphs[1:]:
        lines.append("")
        lines.append(f"    {paragraph}")
    return "\n".join(lines)


def _find_indented_paragraphs(pages, margins, report):
    for page in pages:
        margin = margins[(page.number - 1) % 2]
        for block in page.blocks:
            if block.kind != "paragraph":
                continue
            plain = markdown_to_text(block.text).strip()
            if not plain:
                continue
            block_lines = find_block(page.lines, plain)
            if len(block_lines) < 2:
                continue
            offset = block_offset(page.lines, plain, margin)
            if offset is not None and offset > 8:
                report["indented_paragraphs"].append(
                    {
                        "page": page.number,
                        "offset": round(offset, 1),
                        "preview": block.text[:160],
                    }
                )


def _new_report():
    return {
        "removed_pages": [],
        "removed_nav_lines": 0,
        "full_page_figures": [],
        "missing_separators": [],
        "unmatched_calls": [],
        "unmatched_superscripts": [],
        "orphan_notes": [],
        "removed_notes_headings": [],
        "missing_offsets": [],
        "extended_quotes": [],
        "extended_callouts": [],
        "pages_joined": [],
        "previous_without_note": [],
        "callout_pages": [],
        "note_pairs": [],
        "indented_paragraphs": [],
        "headings": [],
        "repaired_notes": [],
        "removed_running_titles": [],
        "marked_quotations": [],
        "words": {},
    }


def assemble_pages(
    records,
    *,
    raw_pages=None,
    lines_by_page=None,
    margins=None,
    pdf=None,
    images_dir=None,
    title=None,
    scanned=False,
):
    """Assemble page records into Markdown and a report.

    records is a list of dictionaries with page, kind and markdown. raw_pages is
    the text layer of every page of the book. lines_by_page gives the printed
    lines of every page. pdf is needed only when a page contains a figure.
    title is the title of the book. scanned tells that raw_pages comes from OCR.
    """
    ordered = sorted(records, key=lambda item: int(item["page"]))
    maximum = max((int(item["page"]) for item in ordered), default=0)
    raw_pages = list(raw_pages or [""] * maximum)
    while len(raw_pages) < maximum:
        raw_pages.append("")
    report = _new_report()
    adjustments = []
    pages = [
        Page(
            number=int(item["page"]),
            kind=item.get("kind") or "body",
            markdown=item.get("markdown") or "",
            source_markdown=item.get("markdown") or "",
            lines=_lines_for(lines_by_page, int(item["page"])),
        )
        for item in ordered
    ]
    kept_pages = filter_pages(pages, report, adjustments)
    if pdf is not None and images_dir is not None:
        for page in kept_pages:
            if "![](figure)" in page.markdown:
                pdf_page = pdf[page.number - 1]
                try:
                    page.markdown = replace_figures(
                        page.markdown,
                        page.number,
                        pdf_page,
                        images_dir,
                        report,
                    )
                finally:
                    pdf_page.close()
    counts = book_words(raw_pages)
    for page in kept_pages:
        page.blocks = split_blocks(page.markdown, page.lines, counts, adjustments)
    repair_notes(kept_pages, raw_pages, scanned, report, adjustments)
    notes, notes_by_page = _collect_notes(kept_pages, counts, report, adjustments)
    if margins is None:
        margins = _margins_for(lines_by_page, kept_pages)
    remove_running_titles(kept_pages, title, scanned, report, adjustments)
    mark_quotations(kept_pages, margins, report)
    _scan_calls(kept_pages, notes, report)
    _remove_notes_headings(kept_pages, notes_by_page, report, adjustments)
    apply_style(kept_pages, notes, raw_pages, report)
    report["callout_pages"] = sorted(
        {
            page.number
            for page in kept_pages
            if any(block.kind == "callout" for block in page.blocks)
        }
    )
    _find_indented_paragraphs(kept_pages, margins, report)
    source_headings = []
    for page in kept_pages:
        for block in page.blocks:
            if block.kind != "heading":
                continue
            match = re.match(r"^(#{1,6})\s+(.*)$", block.text.strip())
            if match:
                source_headings.append(
                    {
                        "page": page.number,
                        "level": len(match.group(1)),
                        "text": match.group(2).strip(),
                    }
                )
    report["headings"] = source_headings
    document_blocks = join_pages(
        kept_pages, lines_by_page, counts, margins, report, adjustments
    )
    document_markdown = render_blocks(document_blocks)
    matched_notes = sorted(
        (note for note in notes if note.matched),
        key=lambda note: int(note.new_label),
    )
    orphan_notes = [note for note in notes if not note.matched]
    note_blocks = []
    for note in matched_notes:
        note_blocks.append(_render_note(note))
    for note in orphan_notes:
        note.new_label = f"p{note.page}-{note.label}"
        note_blocks.append(_render_note(note))
    if note_blocks:
        notes_markdown = "\n\n".join(note_blocks)
        if document_markdown:
            document_markdown = document_markdown + "\n\n" + notes_markdown
        else:
            document_markdown = notes_markdown
    document_markdown = apply_dollar_style(document_markdown).strip() + "\n"
    page_words, book_words_count = check_words(kept_pages, document_markdown, adjustments)
    report["words"] = {"pages": page_words, "book": book_words_count}
    report["kept_pages"] = [page.number for page in kept_pages]
    return document_markdown, report
