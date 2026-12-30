"""Match footnote calls with note texts, without any PDF link."""

import re
import unicodedata
from array import array
from collections import Counter, defaultdict

_EQUAL = 10
_EQUAL_FAR = 7
_ONE_CHANGED = 4
_ONE_LOST = 3
_SHARED_NAME = 3
_WORD_RE = re.compile(r"[^\W\d_]{4,}")


def _names(text):
    """Return the words that start with a capital, without their accents."""
    found = set()
    for word in _WORD_RE.findall(text):
        if word[0].isupper():
            plain = unicodedata.normalize("NFKD", word.lower())
            found.add("".join(c for c in plain if not unicodedata.combining(c)))
    return found


def _notes_by_page(page_texts, note_texts):
    """Return {page: notes that share a rare name with the text of this page}."""
    names = {page: _names(text) for page, text in page_texts.items()}
    counts = Counter(name for found in names.values() for name in found)
    limit = max(3, 0.03 * len(names))
    notes = defaultdict(set)
    for index, text in enumerate(note_texts):
        for name in _names(text):
            if 0 < counts[name] <= limit:
                notes[name].add(index)
    return {
        page: set().union(*(notes[name] for name in found if name in notes))
        for page, found in names.items()
    }


def _digit_score(call, text):
    """Give points to two different numbers, when only one digit is wrong."""
    if len(call) == len(text) >= 2:
        return _ONE_CHANGED if sum(map(str.__ne__, call, text)) == 1 else 0
    short, long = sorted((call, text), key=len)
    if len(long) != len(short) + 1:
        return 0
    cuts = (long[:k] + long[k + 1 :] for k in range(len(long)))
    return _ONE_LOST if short in cuts else 0


def match_notes(calls, texts, section=(), page_texts=None, note_texts=None):
    """Return {call index: text index}.

    calls and texts are lists of (page, number) in reading order. The number is
    the printed one, as a string. section holds the pages of the notes sections.
    page_texts gives the text of each page. note_texts gives the text of each
    note, in the order of texts.

    Notes on the same page match first. The other notes match in reading order,
    with the best total of points. The same number gives the most points. The
    model can also read a number badly. So a number with one wrong digit still
    gives some points, and so does a rare name that stands both in the note and
    on the page of the call.
    """
    pairs = {}
    free = defaultdict(list)
    for index, key in enumerate(texts):
        free[key].append(index)
    for index, key in enumerate(calls):
        if free[key]:
            pairs[index] = free[key].pop(0)
    used = set(pairs.values())
    left = [index for index in range(len(calls)) if index not in pairs]
    right = [index for index in range(len(texts)) if index not in used]
    # A book with footnotes keeps each text near its call.
    reach = 1 if len(pairs) > 0.8 * len(calls) else float("inf")
    shared = _notes_by_page(page_texts or {}, note_texts or [])

    def score(call, text):
        call_page, call_number = calls[call]
        text_page, text_number = texts[text]
        distance = text_page - call_page
        if not 0 <= distance <= reach:
            return 0
        is_near = text_page in section or distance <= 1
        if call_number == text_number:
            return _EQUAL if is_near else _EQUAL_FAR
        if not (is_near and call_number.isdigit() and text_number.isdigit()):
            return 0
        points = _digit_score(call_number, text_number)
        return points + _SHARED_NAME * (text in shared.get(call_page, ()))

    rows, columns = len(left), len(right)
    best = [array("i", bytes(4 * (columns + 1))) for _ in range(rows + 1)]
    for i in range(rows - 1, -1, -1):
        row, below = best[i], best[i + 1]
        for j in range(columns - 1, -1, -1):
            points = score(left[i], right[j])
            row[j] = max(below[j], row[j + 1], points and points + below[j + 1])
    i = j = 0
    while i < rows and j < columns:
        points = score(left[i], right[j])
        if points and best[i][j] == points + best[i + 1][j + 1]:
            pairs[left[i]] = right[j]
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs
