"""Read the text layer of a PDF and compare it with a transcription.

The text layer is the reference for the words. The page image is the reference
for the structure. This module never changes a transcription. It only reports
the differences.
"""

import difflib
import html
import re
import unicodedata
from collections import Counter

import pypdfium2.raw as pdfium_c

# PDFium writes U+FFFE for a hyphen at the end of a line.
LINE_HYPHEN_RE = re.compile(r"[\ufffe\u00ad]\s*")
# A dollar sign is often a currency in these books. A formula has no space inside
# its dollar signs, and it needs a LaTeX sign or a single letter.
FORMULA_RE = re.compile(
    r"\$\$.+?\$\$"
    r"|(?<![\\$\w])\$(?=\S)(?=[^$\n]*[\\^_=<>])[^$\n]+(?<=\S)\$(?![\d$])"
    r"|(?<![\\$\w])\$[A-Za-z]\$(?![\d$])",
    re.S,
)
_WORD_RE = re.compile(r"[^\W\d_]+|\d+")
_EDGE_LINES = 2
_MIN_REPEATS = 3
_LONG_RUN = 4


def page_text(page):
    """Return the raw text layer of one page."""
    textpage = page.get_textpage()
    try:
        return textpage.get_text_range()
    finally:
        textpage.close()


def join_line_hyphens(raw):
    """Join the words that a line break cuts. The prompt uses this text."""
    return LINE_HYPHEN_RE.sub("", raw)


def image_share(page):
    """Return the part of the page that images cover, from 0 to 1."""
    left, bottom, right, top = page.get_cropbox()
    area = 0
    for item in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=4):
        x1, y1, x2, y2 = item.get_bounds()
        width = min(x2, right) - max(x1, left)
        height = min(y2, top) - max(y1, bottom)
        area += max(0, width) * max(0, height)
    return min(1, area / ((right - left) * (top - bottom)))


def is_scanned(pdf):
    """Tell if the book is a scan: images cover most of its pages."""
    step = max(1, len(pdf) // 40)
    shares = [image_share(pdf[index]) for index in range(0, len(pdf), step)]
    return sum(share >= 0.5 for share in shares) > len(shares) / 2


def words(text):
    """Split a text into comparable words. Accents matter, case does not."""
    text = unicodedata.normalize("NFKC", text.replace("\u00ad", "")).lower()
    text = text.replace("œ", "oe").replace("æ", "ae")
    return _WORD_RE.findall(text)


def vocabulary(raw_pages):
    """Count every word of the book."""
    counts = Counter()
    for raw in raw_pages:
        counts.update(words(join_line_hyphens(raw)))
    return counts


def _line_key(line):
    text = unicodedata.normalize("NFKD", line.lower())
    text = "".join(char for char in text if char.isalnum())
    return re.sub(r"\d+", "#", text)


def _edge_lines(raw):
    lines = [line for line in raw.splitlines() if line.strip()]
    if len(lines) <= 2 * _EDGE_LINES:
        return lines
    return lines[:_EDGE_LINES] + lines[-_EDGE_LINES:]


def furniture_keys(raw_pages):
    """Find the running headers, running footers and page numbers of a book."""
    counts = Counter()
    for raw in raw_pages:
        counts.update({_line_key(line) for line in _edge_lines(raw)})
    return {key for key, count in counts.items() if key and count >= _MIN_REPEATS}


def _furniture_words(raw, keys):
    found = Counter()
    for line in _edge_lines(raw):
        if _line_key(line) in keys:
            found.update(words(line))
    return found


def markdown_to_text(markdown):
    """Remove the Markdown syntax and the formulas. Keep every printed word."""
    text = re.sub(r"<!--.*?-->", " ", markdown, flags=re.S)
    text = FORMULA_RE.sub(" ", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)\n]*\)", r" \1 ", text)
    text = re.sub(r"\[![A-Z]+\]", " ", text)
    text = text.replace("[^previous]:", " ")
    text = re.sub(r"\[\^([^\]]+)\]:?", r" \1 ", text)
    text = re.sub(r"\]\([^)\n]*\)", " ", text)
    text = re.sub(r"</?(?:sup|sub|i|b|em|strong)>", "", text)
    text = re.sub(r"<[^>\n]+>", " ", text)
    return re.sub(r"[*\\`]", "", html.unescape(text))


def page_differences(raw, markdown, furniture):
    """List the words that differ between the text layer and the Markdown.

    A word that only moved on the page is not a difference. A lost running
    header is not a difference.
    """
    left = words(join_line_hyphens(raw))
    right = words(markdown_to_text(markdown))
    lost = Counter(left) - Counter(right) - _furniture_words(raw, furniture)
    added = Counter(right) - Counter(left)
    differences = []
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal" or "".join(left[i1:i2]) == "".join(right[j1:j2]):
            continue
        pdf = [word for word in left[i1:i2] if lost[word] > 0]
        written = [word for word in right[j1:j2] if added[word] > 0]
        if not pdf and not written:
            continue
        kind = "changed" if pdf and written else "lost" if pdf else "added"
        before = " ".join(left[max(0, i1 - 4) : i1])
        differences.append(
            {
                "kind": kind,
                "pdf": " ".join(pdf),
                "markdown": " ".join(written),
                "before": before,
            }
        )
    return differences


def _is_word(word):
    return len(word) >= 3 and word.isalpha()


def suspect_differences(differences, markdown, counts, scanned):
    """Keep the differences that need a second transcription.

    In a digital book, every difference is suspect. In a scan, the text layer
    has reading errors. A difference is suspect only when the PDF word is known
    in the book and the word of the model is less frequent, or when several
    words in a row are missing or invented.
    """
    has_figure = "](figure)" in markdown
    has_formula = bool(FORMULA_RE.search(markdown))
    suspects = []
    for item in differences:
        pdf, written = item["pdf"].split(), item["markdown"].split()
        if item["kind"] == "lost" and has_figure:
            continue
        if item["kind"] == "lost" and has_formula and not any(map(_is_word, pdf)):
            continue
        if not scanned:
            suspects.append(item)
            continue
        known = [word for word in pdf if _is_word(word) and counts[word] >= 2]
        if item["kind"] == "lost":
            suspect = len(pdf) >= _LONG_RUN or bool(known)
        elif item["kind"] == "added":
            suspect = len(written) >= _LONG_RUN or any(map(_is_word, written))
        else:
            best = max((counts[word] for word in known), default=0)
            suspect = any(counts[word] < best for word in written if word.isalpha())
        if suspect:
            suspects.append(item)
    return suspects
