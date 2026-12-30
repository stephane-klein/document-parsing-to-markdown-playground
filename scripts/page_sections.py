"""Split an assembled book into one Markdown file per section.

Each file must be readable alone. So it holds the notes that it calls, and their
numbers start at 1. This module makes no model call.
"""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

import yaml

from page_text import markdown_to_text, words

MAX_WORDS = 15000

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_CALL_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
_NOTE_RE = re.compile(r"^\[\^([^\]\s]+)\]:\s*")
_ORPHAN_RE = re.compile(r"p(\d+)-(.+)")
_OP_CIT_RE = re.compile(r"\b(?:op|loc)\.\s*cit\b", re.I)
_NAME_RE = re.compile(r"\b[A-ZÀ-Þ][\w’'-]{3,}")
_NOT_NAMES = {"Voir", "Pour", "Dans", "Selon", "Comme", "From", "With"}


@dataclass
class Section:
    title: str
    lines: list
    parent: str = None
    notes: list = field(default_factory=list)


def _plain(title):
    return markdown_to_text(_CALL_RE.sub("", title)).strip()


def _count(lines):
    return len(words(markdown_to_text("\n".join(lines))))


def split_book(markdown):
    """Return (frontmatter, title, body lines, {label: note lines})."""
    match = re.match(r"---\n(.*?)\n---\n+# ([^\n]*)\n", markdown, re.S)
    if match is None:
        raise ValueError("the book has no YAML frontmatter or no title")
    lines = markdown[match.end() :].strip("\n").split("\n")
    first = next(
        (index for index, line in enumerate(lines) if _NOTE_RE.match(line)), len(lines)
    )
    notes = {}
    for line in lines[first:]:
        label = _NOTE_RE.match(line)
        if label:
            if label.group(1) in notes:
                raise ValueError(f"note {label.group(1)} is written twice")
            current = notes[label.group(1)] = [line]
        elif not line.strip() or line.startswith("    "):
            current.append(line)
        else:
            raise ValueError(f"text after the notes: {line[:60]!r}")
    return yaml.safe_load(match.group(1)), match.group(2), lines[:first], notes


def _cut(lines, level):
    """Cut before each heading of this level."""
    parts = [[]]
    for line in lines:
        heading = _HEADING_RE.match(line)
        if heading and len(heading.group(1)) == level:
            parts.append([])
        parts[-1].append(line)
    return [part for part in parts if any(line.strip() for line in part)]


def _split_heading(part):
    heading = _HEADING_RE.match(part[0])
    return (heading.group(2), part[1:]) if heading else (None, part)


def _is_empty(part):
    return bool(_HEADING_RE.match(part[0])) and not any(x.strip() for x in part[1:])


def cut_sections(body, book_title, max_words=MAX_WORDS):
    """Cut at each `##`. Cut a very long section at each `###` too."""
    parts = []
    for part in _cut(body, 2):
        title, _ = _split_heading(part)
        pieces = _cut(part, 3) if _count(part) > max_words else [part]
        # A text before the first heading belongs to the whole section.
        parts += [(piece, title if index else None) for index, piece in enumerate(pieces)]
    sections, waiting = [], []
    for index, (part, parent) in enumerate(parts):
        title, lines = _split_heading(part)
        # A heading without text joins the next one: "Foundation 1 - The title".
        if _is_empty(part) and index + 1 < len(parts):
            waiting.append(title)
            continue
        title = " - ".join([*waiting, title or book_title])
        waiting = []
        level = len(_HEADING_RE.match(part[0]).group(1)) if part[0][:1] == "#" else 2
        # The title of the file is the only heading of level 1.
        lines = [
            line[level - 1 :] if _HEADING_RE.match(line) else line for line in lines
        ]
        sections.append(Section(title, lines, parent and _plain(parent)))
    return sections


def _orphan_page(label, note_pairs):
    """Return the page where the call of a note without call should stand.

    A footnote is on the page of its call. An endnote is far from it. So use the
    call of the closest number, on the same page of notes or on the page before.
    """
    page, number = _ORPHAN_RE.fullmatch(label).groups()
    page = int(page)
    near = [
        pair
        for pair in note_pairs
        if page - 1 <= pair["note_page"] <= page
        and number.isdigit()
        and str(pair["note_label"]).isdigit()
    ]
    if not near:
        return page
    best = min(
        near,
        key=lambda pair: (
            abs(int(pair["note_label"]) - int(number)),
            page - pair["note_page"],
        ),
    )
    return best["call_page"]


def _section_of_page(sections, page, headings):
    """Return the last section that starts on this page or before it."""
    position, found = 0, 0
    for index, section in enumerate(sections):
        title = _plain(section.title).casefold()
        for place in range(position, len(headings)):
            text = _plain(headings[place]["text"]).casefold()
            if text and title.endswith(text):
                position = place + 1
                if headings[place]["page"] <= page:
                    found = index
                break
    return found


def _full_reference(label, order, notes):
    """Return the most probable earlier note that an "op. cit." note points to."""
    text = "\n".join(notes[label])
    names = set(_NAME_RE.findall(text[: _OP_CIT_RE.search(text).start()]))
    names -= _NOT_NAMES
    best, score = None, 0
    for other in order[: order.index(label)]:
        candidate = "\n".join(notes[other])
        shared = len(names & set(_NAME_RE.findall(candidate)))
        if shared >= max(score, 1) and not _OP_CIT_RE.search(candidate):
            best, score = other, shared
    return best


def _slug(text):
    text = unicodedata.normalize("NFKD", text.replace("œ", "oe").replace("Œ", "OE"))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return text[:80].strip("-") or "section"


def _word_counts(text):
    return Counter(words(markdown_to_text(re.sub(r"\[\^[^\]\s]+\]:?", "", text))))


def _check(book, files):
    """Check that no word is lost, and that calls and notes go in pairs."""
    total = Counter()
    for name, content in files.items():
        text = content.split("\n---\n", 1)[1]
        total += _word_counts(text)
        calls = _CALL_RE.findall(text)
        labels = [m.group(1) for m in map(_NOTE_RE.match, text.split("\n")) if m]
        numbered = [label for label in labels if not _ORPHAN_RE.fullmatch(label)]
        if calls != numbered or numbered != [str(n + 1) for n in range(len(numbered))]:
            raise ValueError(f"{name}: calls and notes do not match")
    if total != book:
        raise ValueError(
            f"section word check failed: missing={dict(book - total)} "
            f"added={dict(total - book)}"
        )


def write_sections(markdown, headings=(), note_pairs=(), max_words=MAX_WORDS):
    """Return ({file name: content}, report)."""
    metadata, book_title, body, notes = split_book(markdown)
    sections = cut_sections(body, book_title, max_words)
    owner, order = {}, []
    for index, section in enumerate(sections):
        for label in _CALL_RE.findall("\n".join([section.title, *section.lines])):
            if label not in notes or label in owner:
                raise ValueError(f"note {label} is missing or called twice")
            owner[label] = index
            order.append(label)
            section.notes.append(label)
    for label in notes:
        if label not in owner:
            page = _orphan_page(label, note_pairs)
            owner[label] = _section_of_page(sections, page, list(headings))
            sections[owner[label]].notes.append(label)

    width = max(2, len(str(len(sections))))
    files, report = {}, {"files": [], "distant_references": []}
    for index, section in enumerate(sections):
        called = [label for label in section.notes if label in order]
        numbers = {label: str(n) for n, label in enumerate(called, start=1)}

        def renumber(text):
            return re.sub(
                r"\[\^([^\]\s]+)\]",
                lambda match: f"[^{numbers.get(match.group(1), match.group(1))}]",
                text,
            )

        title = _plain(section.title)
        name = f"{index + 1:0{width}d}-{_slug(title)}.md"
        header = {"title": title, "book_title": metadata.get("title") or book_title}
        if section.parent:
            header["part"] = section.parent
        header.update(order=index + 1, language=metadata.get("language"))
        text = "\n".join([f"# {section.title}", "", *section.lines]).strip()
        blocks = [text, *("\n".join(notes[label]).strip() for label in section.notes)]
        content = renumber("\n\n".join(blocks)).replace("](images/", "](../images/")
        content = re.sub(r"\n{3,}", "\n\n", content)
        front = yaml.safe_dump(header, allow_unicode=True, sort_keys=False, width=1000)
        files[name] = f"---\n{front}---\n\n{content}\n"
        report["files"].append(
            {
                "file": name,
                "words": _count(section.lines),
                "notes": {numbers.get(label, label): label for label in section.notes},
            }
        )
        for label in called:
            if not _OP_CIT_RE.search("\n".join(notes[label])):
                continue
            source = _full_reference(label, order, notes)
            if source is None or owner[source] != index:
                report["distant_references"].append(
                    {
                        "file": name,
                        "note": numbers[label],
                        "text": _NOTE_RE.sub("", notes[label][0])[:120],
                        "probable_reference": source
                        and _NOTE_RE.sub("", "\n".join(notes[source]).strip())[:300],
                    }
                )
    book = _word_counts("\n".join([*body, *(x for note in notes.values() for x in note)]))
    if not _HEADING_RE.match(body[0]):
        # The text before the first heading takes the title of the book.
        book += _word_counts(book_title)
    _check(book, files)
    return files, report
