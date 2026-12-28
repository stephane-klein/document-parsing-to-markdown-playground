import html
import re
import statistics
import unicodedata
from collections import defaultdict

import pypdfium2 as pdfium


def _normalize_char(char):
    if char in ("œ", "Œ"):
        return "oe"
    if char in ("æ", "Æ"):
        return "ae"
    normalized = []
    for part in unicodedata.normalize("NFKD", char):
        if unicodedata.combining(part):
            continue
        part = part.lower()
        if part.isascii() and part.isalnum():
            normalized.append(part)
    return "".join(normalized)


_HTML_TAG_RE = re.compile(r"<[^>\n]{1,200}>")
_MD_LINK_DEST_RE = re.compile(r"\]\([^)\n]*\)")


def _iter_text_without_html_tags(text):
    index = 0
    while index < len(text):
        if text[index] == "<":
            match = _HTML_TAG_RE.match(text, index)
            if match:
                index = match.end()
                continue
        if text[index] == "]":
            match = _MD_LINK_DEST_RE.match(text, index)
            if match:
                index = match.end()
                continue
        yield index, text[index]
        index += 1


def normalize_text(text):
    return "".join(
        _normalize_char(char) for _, char in _iter_text_without_html_tags(text or "")
    )


def normalize_with_map(text):
    chars = []
    mapping = []
    for index, char in _iter_text_without_html_tags(text or ""):
        for part in _normalize_char(char):
            chars.append(part)
            mapping.append(index)
    return "".join(chars), mapping


def clean_html_text(raw):
    if not raw:
        return ""
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", text).strip()


def page_char_records(textpage):
    records = []
    for index in range(textpage.count_chars()):
        char = textpage.get_text_range(index, 1)
        left, bottom, right, top = textpage.get_charbox(index)
        records.append(
            {
                "ch": char,
                "l": left,
                "b": bottom,
                "r": right,
                "t": top,
                "h": top - bottom,
            }
        )
    return records


def median_char_height_in_marker_box(chars, page_height, left, top, right, bottom):
    heights = []
    for char in chars:
        if not char["ch"].strip() or char["h"] <= 0:
            continue
        x = (char["l"] + char["r"]) / 2
        y = page_height - (char["b"] + char["t"]) / 2
        if left <= x <= right and top <= y <= bottom:
            heights.append(char["h"])
    if not heights:
        return None
    return statistics.median(heights)


def _superscript_flags(chars):
    flags = [False] * len(chars)
    ocr_one_flags = [False] * len(chars)
    for index, char in enumerate(chars):
        if char["ch"].isdigit():
            is_ocr_one = False
        elif char["ch"] in ("I", "l"):
            is_ocr_one = True
        else:
            continue

        def collect_letters(stop_at_newline):
            letters = []
            cursor = index - 1
            steps = 0
            while cursor >= 0 and len(letters) < 4 and steps < 30:
                candidate = chars[cursor]
                if stop_at_newline and candidate["ch"] in "\r\n":
                    break
                if candidate["ch"].isalpha() and candidate["h"] > 0:
                    letters.append(candidate)
                cursor -= 1
                steps += 1

            cursor = index + 1
            steps = 0
            while cursor < len(chars) and len(letters) < 8 and steps < 30:
                candidate = chars[cursor]
                if stop_at_newline and candidate["ch"] in "\r\n":
                    break
                if candidate["ch"].isalpha() and candidate["h"] > 0:
                    letters.append(candidate)
                cursor += 1
                steps += 1
            return letters

        letters = collect_letters(is_ocr_one)
        if len(letters) < 3 and is_ocr_one:
            letters = collect_letters(False)
        if len(letters) < 3:
            continue

        baseline = statistics.median(letter["b"] for letter in letters)
        height = statistics.median(letter["h"] for letter in letters)
        if height <= 0:
            continue
        if char["b"] > baseline + 0.15 * height and char["h"] < 0.92 * height:
            flags[index] = True
            ocr_one_flags[index] = is_ocr_one
    return flags, ocr_one_flags


def detect_pdf_footnote_calls(pdf_path, page_indices=None):
    pdf = pdfium.PdfDocument(str(pdf_path))
    if page_indices is None:
        page_indices = range(len(pdf))

    calls = []
    for page_index in page_indices:
        textpage = pdf[int(page_index)].get_textpage()
        chars = page_char_records(textpage)
        flags, ocr_one_flags = _superscript_flags(chars)
        full_text = "".join(char["ch"] for char in chars)

        index = 0
        while index < len(chars):
            if not flags[index]:
                index += 1
                continue

            start = index
            digits = []
            is_ocr_one = False
            while index < len(chars) and flags[index]:
                char = chars[index]["ch"]
                if char.isdigit():
                    digits.append(char)
                elif char in ("I", "l"):
                    digits.append("1")
                    is_ocr_one = True
                else:
                    break
                index += 1

            number = "".join(digits)
            if not number:
                continue

            previous_char = next(
                (
                    char["ch"]
                    for char in reversed(chars[:start])
                    if not char["ch"].isspace()
                ),
                "",
            )
            next_char = next(
                (
                    char["ch"]
                    for char in chars[index:]
                    if not char["ch"].isspace()
                ),
                "",
            )
            if previous_char.isdigit() or next_char.isdigit():
                continue

            before = normalize_text(full_text[max(0, start - 80) : start])[-30:]
            after = normalize_text(full_text[index : index + 80])[:30]
            call = {
                "number": number,
                "page": int(page_index) + 1,
                "before": before,
                "after": after,
            }
            if is_ocr_one:
                call["ocr_one"] = True
            calls.append(call)
    return calls


def _find_call_span(markdown, norm_md, mapping, call, used_spans):
    before = call["before"]
    after = call["after"]
    number = call["number"]

    before_lengths = sorted({len(before), 24, 18, 14, 10, 7, 5}, reverse=True)
    after_lengths = sorted(
        {len(after), 24, 18, 14, 10, 7, 5, 0}, reverse=True
    )

    for before_length in before_lengths:
        if before_length > len(before):
            continue
        before_part = before[-before_length:] if before_length else ""
        for after_length in after_lengths:
            if after_length > len(after):
                continue
            after_part = after[:after_length] if after_length else ""
            pattern = before_part + number + after_part

            search_from = 0
            while True:
                position = norm_md.find(pattern, search_from)
                if position == -1:
                    break
                number_start = position + len(before_part)
                number_end = number_start + len(number)
                original_start = mapping[number_start]
                original_end = mapping[number_end - 1] + 1
                overlap = any(
                    not (original_end <= start or original_start >= end)
                    for start, end in used_spans
                )
                fragment = markdown[original_start:original_end]
                if not overlap and re.fullmatch(
                    r"[\d\s\u202f\u2009\u00b9\u00b2\u00b3\u2070-\u2079]+",
                    fragment,
                ):
                    if (
                        original_start >= 5
                        and markdown[original_start - 5 : original_start] == "<sup>"
                        and markdown[original_end : original_end + 6] == "</sup>"
                    ):
                        original_start -= 5
                        original_end += 6
                    if (
                        original_start > 0
                        and markdown[original_start - 1] == "["
                        and markdown[original_end : original_end + 1] == "]"
                    ):
                        link_dest = re.match(
                            r"\]\([^)\n]*\)", markdown[original_end:]
                        )
                        if link_dest:
                            original_start -= 1
                            original_end += link_dest.end()
                    return original_start, original_end
                search_from = position + 1
    return None


def _find_artifact_call_span(markdown, norm_md, mapping, call, used_spans):
    before = call["before"]
    after = call["after"]

    before_lengths = sorted({len(before), 24, 18, 14, 10, 7, 5}, reverse=True)
    after_lengths = sorted({len(after), 24, 18, 14, 10, 7, 5}, reverse=True)

    for before_length in before_lengths:
        if before_length > len(before):
            continue
        before_part = before[-before_length:] if before_length else ""
        for after_length in after_lengths:
            if after_length > len(after):
                continue
            after_part = after[:after_length] if after_length else ""
            pattern = re.compile(
                re.escape(before_part) + r"(?P<number>\d)" + re.escape(after_part)
            )
            for match in pattern.finditer(norm_md):
                number_start = match.start("number")
                number_end = match.end("number")
                original_start = mapping[number_start]
                original_end = mapping[number_end - 1] + 1
                if markdown[original_start - 2 : original_start] != "^{":
                    continue
                original_start -= 2
                if markdown[original_end : original_end + 1] == "}":
                    original_end += 1
                if any(
                    not (original_end <= start or original_start >= end)
                    for start, end in used_spans
                ):
                    continue
                return original_start, original_end
    return None


def _strip_note_number(content, number):
    content = re.sub(r"^(?:\s*<span[^>]*></span>)+", "", content).lstrip()
    content = re.sub(r"^#{1,6}\s*", "", content).lstrip()
    emphasis = re.match(r"^(\*+)(?=\s*(?:\d+|[lI])[.)]\s*)", content)
    if emphasis:
        marker = emphasis.group(1)
        remainder = content[len(marker) :].lstrip()
        plain_emphasized = re.match(
            rf"^{re.escape(number)}[.)]\s*", remainder
        )
        if plain_emphasized:
            return marker + remainder[plain_emphasized.end() :]
        if str(number) == "1":
            ocr_one_emphasized = re.match(r"^[lI][.)]\s*", remainder)
            if ocr_one_emphasized:
                return marker + remainder[ocr_one_emphasized.end() :]
    link = re.match(r"^\[([^\]]*)\]\([^)]*\)\s*", content)
    if link:
        label = re.sub(r"<[^>]+>", "", link.group(1))
        content = label + content[link.end():]
    plain = re.match(rf"^\s*{re.escape(number)}[.)]\s*", content)
    if plain:
        return re.sub(
            rf"^\s*{re.escape(number)}[.)]\s*", "", content, count=1
        )
    if str(number) == "1":
        ocr_one = re.match(r"^\s*[lI][.)]\s*", content)
        if ocr_one:
            return content[ocr_one.end() :]
    linked = re.match(rf"^\[(\s*){re.escape(number)}[.)]\s*", content)
    if linked:
        return "[" + content[linked.end() :]
    return content


def _candidate_paragraphs(markdown, needle):
    norm_md, mapping = normalize_with_map(markdown)
    position = 0
    seen_spans = set()
    while True:
        position = norm_md.find(needle, position)
        if position == -1:
            break
        original = mapping[position]
        start = markdown.rfind("\n\n", 0, original)
        start = 0 if start == -1 else start + 2
        end = markdown.find("\n\n", original)
        if end == -1:
            end = len(markdown)
        span = (start, end)
        position += 1
        if span in seen_spans:
            continue
        seen_spans.add(span)
        paragraph = markdown[start:end].strip()
        if needle in normalize_text(paragraph):
            yield start, end, paragraph


def _choose_paragraph(candidates, used_spans, after_position):
    candidates = [
        candidate
        for candidate in candidates
        if not any(
            not (candidate[1] <= used_start or candidate[0] >= used_end)
            for used_start, used_end in used_spans or []
        )
    ]
    if not candidates:
        return None
    if after_position is not None:
        return min(
            candidates,
            key=lambda candidate: (
                0
                if candidate[0] >= after_position
                else 1,
                abs(candidate[0] - after_position),
                candidate[0],
            ),
        )
    return min(candidates, key=lambda candidate: candidate[0])


def _extract_paragraph_containing(
    markdown, normalized_text, used_spans=None, after_position=None
):
    exact = [
        candidate
        for candidate in _candidate_paragraphs(markdown, normalized_text)
        if normalize_text(candidate[2]) == normalized_text
    ]
    chosen = _choose_paragraph(exact, used_spans, after_position)
    if chosen is not None:
        return chosen

    if len(normalized_text) < 20:
        return None
    lengths = [80, 60, 40, 25, 15]
    seen = set()
    for length in lengths:
        if length <= 0 or length > len(normalized_text) or length in seen:
            continue
        seen.add(length)
        needle = normalized_text[:length]
        candidates = list(_candidate_paragraphs(markdown, needle))
        chosen = _choose_paragraph(candidates, used_spans, after_position)
        if chosen is not None:
            return chosen
    return None


def split_inline_note_paragraphs(markdown, notes):
    work = markdown
    for note in notes:
        if not note.get("inline"):
            continue
        note_text = (note.get("text") or "").strip()
        needle = normalize_text(note_text)
        if len(needle) < 4:
            continue
        expected_last = note_text[-1] if note_text else ""
        norm_md, mapping = normalize_with_map(work)
        match_length = len(needle)
        search_from = 0
        chosen = None
        while True:
            position = norm_md.find(needle, search_from)
            if position == -1:
                break
            search_from = position + 1
            start = mapping[position]
            end = mapping[position + match_length - 1] + 1
            if end < len(work) and work[end].isalnum():
                continue
            paragraph_start = work.rfind("\n\n", 0, start)
            paragraph_start = (
                0 if paragraph_start == -1 else paragraph_start + 2
            )
            while (
                paragraph_start < start
                and work[paragraph_start] in "\r\n"
            ):
                paragraph_start += 1
            if not work[paragraph_start:start].strip():
                continue
            paragraph_end = work.find("\n\n", end)
            if paragraph_end == -1:
                paragraph_end = len(work)
            tail_end = end
            while (
                tail_end < paragraph_end
                and not work[tail_end].isspace()
            ):
                tail_end += 1
            raw_segment = work[start:tail_end].strip()
            if (
                expected_last
                and expected_last in ".,;:!?)]»"
                and raw_segment
                and not raw_segment.rstrip("*_ ").endswith(expected_last)
            ):
                continue
            chosen = (
                start,
                paragraph_start,
                paragraph_end,
                tail_end,
            )
            break
        if chosen is None:
            continue
        start, paragraph_start, paragraph_end, tail_end = chosen
        before = work[paragraph_start:start]
        after = work[tail_end:paragraph_end]
        if after and not any(character.isalnum() for character in after):
            note_segment = work[start:paragraph_end].strip()
            body_segment = before.rstrip()
        else:
            note_segment = work[start:tail_end].strip()
            body_segment = (before.rstrip() + " " + after.strip()).strip()
        for marker in ("***", "**", "*"):
            if (
                body_segment.endswith(marker)
                and not body_segment.endswith("\\" + marker)
                and not note_segment.startswith(marker)
                and body_segment.count(marker) % 2 == 1
            ):
                body_segment = body_segment[: -len(marker)].rstrip()
                note_segment = marker + note_segment
                break
        work = (
            work[:paragraph_start]
            + body_segment
            + "\n\n"
            + note_segment
            + work[paragraph_end:]
        )
    return work


def normalize_footnotes(markdown, calls, notes):
    markdown = split_inline_note_paragraphs(markdown, notes)
    notes_by_number = defaultdict(list)
    note_pages_by_number = defaultdict(set)
    note_pages = set()
    for note in notes:
        notes_by_number[str(note["number"])].append(note)
        note_pages_by_number[str(note["number"])].add(note.get("page"))
        note_pages.add(note.get("page"))

    used_spans = []
    used_note_ids = set()
    replacements = []
    matched_call_indices = set()
    norm_md, mapping = normalize_with_map(markdown)
    page_local_matching = any(call.get("ocr_one") for call in calls)

    for call_index, call in enumerate(calls):
        number = str(call["number"])
        if not notes_by_number.get(number):
            continue
        if (
            call.get("ocr_one")
            and call.get("page") not in note_pages_by_number.get(number, set())
        ):
            continue
        span = _find_call_span(markdown, norm_md, mapping, call, used_spans)
        if span is None:
            span = _find_artifact_call_span(
                markdown, norm_md, mapping, call, used_spans
            )
        if span is None:
            continue
        call_page = call.get("page")
        candidates = notes_by_number[number]
        if call_page is None:
            note = candidates.pop(0)
        else:
            if page_local_matching and call_page in note_pages:
                candidate_indices = [
                    index
                    for index in range(len(candidates))
                    if candidates[index].get("page") == call_page
                ]
                if not candidate_indices:
                    continue
            else:
                candidate_indices = list(range(len(candidates)))
            best_index = min(
                candidate_indices,
                key=lambda index: abs(
                    (candidates[index].get("page") or call_page) - call_page
                ),
            )
            note = candidates.pop(best_index)
        used_spans.append(span)
        used_note_ids.add(id(note))
        matched_call_indices.add(call_index)
        replacements.append(
            {
                "id": str(len(replacements) + 1),
                "number": number,
                "note": note,
                "span": span,
            }
        )

    replacements.sort(key=lambda item: item["span"][0], reverse=True)
    work = markdown
    for replacement in replacements:
        start, end = replacement["span"]
        work = work[:start] + f"[^{replacement['id']}]" + work[end:]

    replacements_ascending = list(reversed(replacements))

    link_pattern = re.compile(r"\[(\d+)\]\(#page-[^)\n]*\)")
    link_replacements = []
    for match in link_pattern.finditer(work):
        number = match.group(1)
        if not notes_by_number.get(number):
            continue
        note = notes_by_number[number].pop(0)
        used_note_ids.add(id(note))
        new_id = str(len(replacements_ascending) + len(link_replacements) + 1)
        link_replacements.append(
            {
                "start": match.start(),
                "end": match.end(),
                "id": new_id,
                "number": number,
                "note": note,
                "span": None,
            }
        )
    for item in reversed(link_replacements):
        work = work[: item["start"]] + f"[^{item['id']}]" + work[item["end"] :]
    for item in link_replacements:
        replacements_ascending.append(
            {
                "id": item["id"],
                "number": item["number"],
                "note": item["note"],
                "span": None,
            }
        )

    tag_pattern = re.compile(r"<sup>\s*(\d+)\s*</sup>")
    tag_replacements = []
    for match in tag_pattern.finditer(work):
        number = match.group(1)
        if not notes_by_number.get(number):
            continue
        note = notes_by_number[number].pop(0)
        used_note_ids.add(id(note))
        new_id = str(len(replacements_ascending) + len(tag_replacements) + 1)
        tag_replacements.append(
            {
                "start": match.start(),
                "end": match.end(),
                "id": new_id,
                "number": number,
                "note": note,
                "span": None,
            }
        )
    for item in reversed(tag_replacements):
        work = work[: item["start"]] + f"[^{item['id']}]" + work[item["end"] :]
    for item in tag_replacements:
        replacements_ascending.append(
            {
                "id": item["id"],
                "number": item["number"],
                "note": item["note"],
                "span": None,
            }
        )

    definitions = []
    converted = []
    extracted_notes = []
    used_extraction_spans = []
    for replacement in replacements_ascending:
        note = replacement["note"]
        needle = normalize_text(note["text"])
        marker_text = f"[^{replacement['id']}]"
        marker_position = work.find(marker_text)
        if marker_position == -1:
            marker_position = None
        extracted = _extract_paragraph_containing(
            work,
            needle,
            used_spans=used_extraction_spans,
            after_position=marker_position,
        )
        if extracted is not None:
            start, end, paragraph = extracted
            used_extraction_spans.append((start, end))
            content = _strip_note_number(paragraph, replacement["number"])
            extracted_notes.append((start, end, replacement))
        else:
            content = _strip_note_number(note["text"], replacement["number"])
        continuations = [
            part.strip()
            for part in (note.get("continuations") or [])
            if part and part.strip()
        ]
        if continuations:
            content = f"{content.strip()} {' '.join(continuations)}"
        content = content.strip()
        if content:
            definitions.append((replacement["id"], content))
        converted.append(
            {
                "id": replacement["id"],
                "number": replacement["number"],
                "page": note.get("page"),
            }
        )

    if definitions:
        definitions_text = "\n\n".join(
            f"[^{note_id}]: {content}" for note_id, content in definitions
        )
        ordered_extractions = sorted(extracted_notes, key=lambda item: item[0])
        for start, end, _replacement in reversed(ordered_extractions):
            work = work[:start] + work[end:]

        work = work.rstrip() + "\n\n" + definitions_text
        work = work.rstrip() + "\n"
        work = re.sub(r"\n{3,}", "\n\n", work)

    report = {
        "calls_detected": len(calls),
        "notes_detected": len(notes),
        "converted": converted,
        "unmatched_calls": [
            call["number"]
            for index, call in enumerate(calls)
            if index not in matched_call_indices
        ],
        "unmatched_notes": [
            {
                "number": str(note.get("number")),
                "page": note.get("page"),
                "text": note.get("text") or "",
                "continuations": list(note.get("continuations") or []),
            }
            for note in notes
            if id(note) not in used_note_ids
        ],
    }
    return work, report
