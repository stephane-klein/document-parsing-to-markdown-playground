"""Write headings, signatures and ordinals in the style of the other books."""

import difflib
import re
import unicodedata
from collections import Counter, defaultdict

from page_join import find_line
from page_text import FORMULA_RE, join_line_hyphens, words

_MAX_WORDS = 30
_SHIFT = 36
_LETTERS_RE = re.compile(r"[^\W\d_]+")
_ROMAN_RE = re.compile(r"(?=.)(X{0,3})(IX|IV|V?I{0,3})")
# A capital is normal at the start of a sentence, so it proves nothing there.
_SENTENCE_START_RE = re.compile(r"(?:^|[.!?…:«»“”\"(\[—–•-])\s*$")
# A capital starts a heading. It also follows a number: "II - ", "1.2 ", "a) ".
_HEADING_START_RE = re.compile(
    r"(?:^|[.!?…]"
    r"|^\W*(?:[^\W\d_]+\s+)?(?:[IVXLC]+|\d+|[A-H])\s*[.):–—-]+"
    r"|^\W*\d+(?:\.\d+)+\s)[\s«“\"(*]*$",
    re.I,
)


# The end of an ordinal or an abbreviation, printed above the line. It follows a
# number, a Roman number or one capital. So a note call never looks like it.
_RAISED_RE = re.compile(
    r"\b(\d+|[IVXLC]+|[ivxlc]+|[A-Z])"
    r"(?:<sup>([^\W\d_]{1,4})</sup>|([ᵈᵉᵍʰˡᵐⁿʳˢᵗ]{1,4}))(?![^\W_])"
)
_RAISED = set("e er ers re res ère ème èmes me mes lle lles gr nd nde st rd th".split())


def plain_ordinals(markdown):
    """Write XVIIIᵉ, 1<sup>er</sup> and M<sup>me</sup> as XVIIIe, 1er and Mme."""

    def replace(match):
        letters = unicodedata.normalize("NFKC", match.group(2) or match.group(3))
        return match.group(1) + letters if letters in _RAISED else match.group(0)

    return _RAISED_RE.sub(replace, markdown)


_DOLLAR_RE = re.compile(FORMULA_RE.pattern + r"|(?<!\\)\$", re.S)
_TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-{3,}:?\s*\|)+\s*$")


def escape_dollars(markdown):
    """Write \\$ for a dollar amount. Leave the formulas between $ alone."""
    return _DOLLAR_RE.sub(
        lambda match: match.group(0) if len(match.group(0)) > 1 else "\\$", markdown
    )


def with_table_header(markdown):
    """Give a header to a Markdown table that has none.

    A table whose printed header is on the previous page arrives without a row
    like |---|---|. The viewer then shows its lines as text. Add an empty header
    row and this separator line.
    """
    lines = markdown.split("\n")
    result, index = [], 0
    while index < len(lines):
        if not lines[index].lstrip().startswith("|"):
            result.append(lines[index])
            index += 1
            continue
        end = index
        while end < len(lines) and lines[end].lstrip().startswith("|"):
            end += 1
        table = lines[index:end]
        if len(table) < 2 or not _TABLE_SEP_RE.match(table[1].strip()):
            columns = table[0].strip().strip("|").count("|") + 1
            table = [
                "|" + "|".join("  " for _ in range(columns)) + "|",
                "|" + "|".join("---" for _ in range(columns)) + "|",
            ] + table
        result.extend(table)
        index = end
    return "\n".join(result)


def _starts_with(line, letters):
    # Small capitals can cut a name into pieces, so compare the letters.
    printed = "".join(words(line["text"]))
    if len(printed) < min(3, len(letters)):
        return False
    matcher = difflib.SequenceMatcher(None, printed, letters[: len(printed)])
    return matcher.ratio() >= 0.6


def is_signature(lines, text, before):
    """Tell if the last paragraph of a quotation is its signature.

    text is the last paragraph of the quotation. before is the paragraph above
    it, on the same page. Both are plain text. lines comes from text_lines().
    A signature is short, and it starts further right than the quotation.
    """
    wanted = words(text)
    if not wanted or len(wanted) > _MAX_WORDS or re.match(r"\s*[«“\"]", text):
        return False
    start = find_line(lines, words(before), from_end=False)
    if start is None:
        return False
    for index in range(start + 1, len(lines)):
        if _starts_with(lines[index], "".join(wanted)):
            left = min(line["left"] for line in lines[start:index])
            return lines[index]["left"] > left + _SHIFT
    return False


def _name_case(match):
    word = match.group(0)
    if word in ("DE", "DU", "DES"):
        return word.lower()
    if _ROMAN_RE.fullmatch(word):
        return word
    return word[0] + word[1:].lower()


def signature_line(markdown):
    """Return the signature on one line, such as: -- Karl Marx, *Le Capital*."""
    text = re.sub(r"\s+", " ", markdown.replace("\\\n", " ")).strip()
    text = re.sub(r"^[-–—]+\s*", "", text)
    text = re.sub(r"(?<!\*)\* \*(?!\*)", " ", text)
    author, comma, work = text.partition(",")
    if is_capitals(author):
        author = re.sub(r"[^\W\d_]{2,}", _name_case, author)
    return f"-- {author}{comma}{work}"


def is_capitals(text):
    """Tell if a text is printed in capitals."""
    letters = [char for char in text if char.isalpha()]
    return len(letters) >= 4 and sum(c.isupper() for c in letters) >= 0.8 * len(letters)


def _without_accents(word):
    text = unicodedata.normalize("NFKD", word.lower())
    return "".join(char for char in text if not unicodedata.combining(char))


def word_forms(raw_pages):
    """Count how the text of the book writes each word."""
    forms = defaultdict(Counter)
    for raw in raw_pages:
        lines = join_line_hyphens(raw).splitlines()[2:-2]
        text = " ".join(line for line in lines if not is_capitals(line))
        for match in _LETTERS_RE.finditer(text):
            word = match.group(0)
            before = text[max(0, match.start() - 4) : match.start()]
            if word.islower() or not _SENTENCE_START_RE.search(before):
                forms[_without_accents(word)][word] += 1
    return forms


def heading_case(text, forms):
    """Return a heading printed in capitals as a normal sentence.

    forms comes from word_forms(). Some books print no accent on the capitals.
    So a heading without any accent takes the most frequent form of each word.
    """
    if not is_capitals(text):
        return text
    has_accents = _without_accents(text) != text.lower()

    def replace(match):
        word = match.group(0)
        known = forms.get(_without_accents(word), {})
        same = {form: n for form, n in known.items() if form.lower() == word.lower()}
        choices = same if has_accents and same else known
        if _ROMAN_RE.fullmatch(word):
            form = word
        elif choices:
            form = max(choices, key=choices.get)
        else:
            form = word.lower()
        if _HEADING_START_RE.search(text[: match.start()]):
            form = form[0].upper() + form[1:]
        return form

    return _LETTERS_RE.sub(replace, text)
