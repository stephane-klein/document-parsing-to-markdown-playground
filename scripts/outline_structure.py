#!/usr/bin/env python3
"""Restore the heading hierarchy of converted Markdown from PDF bookmarks."""

import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)\s*$")
_CHAPTER_PREFIX_RE = re.compile(
    r"^(?:(?:chapitre|preface|prologue|epilogue|introduction|conclusion|"
    r"avant propos|postface|partie|livre)(?: \d+| [ivxlcdm]+)?)$"
)
_ORDINAL_ARTIFACT_RE = re.compile(r"\b([ivx]+)\s+e\b")
_LIGATURES = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE"})

MIN_MATCH_SCORE = 0.88
MAX_LOOKAHEAD = 12
MAX_GROUP = 4


def _normalize(text):
    text = unicodedata.normalize("NFKD", text.translate(_LIGATURES))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    text = " ".join(text.split())
    return _ORDINAL_ARTIFACT_RE.sub(r"\1e", text)


def _sentence_case(text):
    result = []
    seen_letter = False
    for char in text:
        if char.isalpha():
            if not seen_letter:
                result.append(char.upper())
                seen_letter = True
            else:
                result.append(char.lower())
        else:
            result.append(char)
    return "".join(result)


def _is_chapter_prefix(text):
    return bool(_CHAPTER_PREFIX_RE.match(_normalize(text)))


def _merge_group(texts):
    texts = [text.strip() for text in texts if text.strip()]
    if not texts:
        return ""
    if len(texts) == 1:
        return texts[0]
    if _is_chapter_prefix(texts[0]):
        return f"{_sentence_case(texts[0])} - {' '.join(texts[1:])}"
    return " ".join(texts)


def _match_score(outline_text, group_text):
    if not outline_text or not group_text:
        return 0.0
    if outline_text == group_text:
        return 1.0

    score = SequenceMatcher(None, outline_text, group_text).ratio()
    outline_tokens = outline_text.split()
    group_tokens = group_text.split()
    if outline_tokens and group_tokens:
        common_prefix = 0
        for left, right in zip(outline_tokens, group_tokens):
            if left != right:
                break
            common_prefix += 1
        shorter = min(len(outline_tokens), len(group_tokens))
        coverage = common_prefix / shorter if shorter else 0.0
        if common_prefix >= 3 and coverage >= 0.8:
            score = max(score, 0.82 + 0.16 * coverage)

    if outline_text.startswith(group_text + " ") or group_text.startswith(
        outline_text + " "
    ):
        score = max(score, 0.95)
    return min(score, 1.0)


def _read_outline(pdf_path):
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []

    try:
        document = pdfium.PdfDocument(str(pdf_path))
    except Exception:
        return []

    entries = []
    try:
        for bookmark in document.get_toc():
            try:
                title = bookmark.get_title() or ""
                level = int(bookmark.level)
            except Exception:
                continue
            entries.append({"level": level, "title": title})
    except Exception:
        entries = []
    finally:
        try:
            document.close()
        except Exception:
            pass
    return entries


def _parse_headings(lines):
    frontmatter_end = -1
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                frontmatter_end = index
                break

    headings = []
    in_fence = False
    for index, line in enumerate(lines):
        if index <= frontmatter_end:
            continue
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _HEADING_RE.match(line)
        if match is None:
            continue
        text = match.group(2).strip()
        if not text:
            continue
        headings.append(
            {
                "line": index,
                "level": len(match.group(1)),
                "text": text,
                "norm": _normalize(text),
            }
        )
    return headings


def apply_outline_structure(markdown, pdf_path):
    """Return Markdown with heading levels restored from the PDF bookmarks."""
    lines = markdown.splitlines()
    all_headings = _parse_headings(lines)

    title_heading = None
    if all_headings and all_headings[0]["level"] == 1:
        title_heading = all_headings.pop(0)

    bookmarks = _read_outline(pdf_path)
    report = {
        "pdf": Path(pdf_path).name,
        "outline_empty": not bookmarks,
        "book_title": title_heading["text"] if title_heading else None,
        "outline_entries": len(bookmarks),
        "matched_count": 0,
        "merged_groups": 0,
        "matched_groups": [],
        "unmatched_bookmarks": [],
        "unmatched_headings": [],
    }
    if not bookmarks:
        return markdown, report

    headings = all_headings
    used_indices = set()
    matches = []
    cursor = 0
    for bookmark in bookmarks:
        outline_text = _normalize(bookmark["title"])
        if not outline_text:
            report["unmatched_bookmarks"].append(
                {"bookmark_level": bookmark["level"], "title": bookmark["title"]}
            )
            continue

        best = None
        limit = min(len(headings), cursor + MAX_LOOKAHEAD)
        for start in range(cursor, limit):
            max_size = min(MAX_GROUP, len(headings) - start)
            for size in range(1, max_size + 1):
                group_indices = range(start, start + size)
                if any(index in used_indices for index in group_indices):
                    continue
                group = headings[start : start + size]
                group_text = " ".join(
                    heading["norm"] for heading in group if heading["norm"]
                )
                score = _match_score(outline_text, group_text)
                if score < MIN_MATCH_SCORE:
                    continue
                key = (score, -start, -size)
                if best is None or key > best["key"]:
                    best = {
                        "key": key,
                        "start": start,
                        "size": size,
                        "level": bookmark["level"],
                        "title": bookmark["title"],
                    }

        if best is None:
            report["unmatched_bookmarks"].append(
                {"bookmark_level": bookmark["level"], "title": bookmark["title"]}
            )
            continue

        start = best["start"]
        size = best["size"]
        if _is_chapter_prefix(headings[start]["text"]):
            next_index = start + size
            next_text = (
                headings[next_index]["text"].lstrip()
                if next_index < len(headings)
                else ""
            )
            if next_text.startswith("("):
                size += 1

        group = headings[start : start + size]
        heading_level = min(6, max(2, 2 + best["level"]))
        merged_title = _merge_group([heading["text"] for heading in group])
        matches.append(
            {
                "start": start,
                "size": size,
                "level": heading_level,
                "merged_title": merged_title,
                "bookmark_level": best["level"],
                "bookmark_title": best["title"],
            }
        )
        for index in range(start, start + size):
            used_indices.add(index)
        cursor = start + size

    report["matched_count"] = len(matches)
    report["merged_groups"] = sum(1 for match in matches if match["size"] > 1)
    for match in matches:
        group = headings[match["start"] : match["start"] + match["size"]]
        report["matched_groups"].append(
            {
                "bookmark_level": match["bookmark_level"],
                "bookmark_title": match["bookmark_title"],
                "markdown_titles": [heading["text"] for heading in group],
                "heading_level": match["level"],
                "merged_title": match["merged_title"],
            }
        )

    results = {}
    for match in matches:
        start = match["start"]
        results[start] = {
            "level": match["level"],
            "text": match["merged_title"],
            "delete": False,
        }
        for index in range(start + 1, start + match["size"]):
            results[index] = {
                "level": match["level"],
                "text": headings[index]["text"],
                "delete": True,
            }

    current_level = None
    for index, heading in enumerate(headings):
        if index in results:
            if not results[index]["delete"]:
                current_level = results[index]["level"]
            continue
        level = 2 if current_level is None else min(6, current_level + 1)
        results[index] = {"level": level, "text": heading["text"], "delete": False}
        report["unmatched_headings"].append(
            {
                "line": heading["line"] + 1,
                "title": heading["text"],
                "heading_level": level,
            }
        )

    replacements = {}
    delete_lines = set()
    for index, result in results.items():
        heading = headings[index]
        if result["delete"]:
            line_index = heading["line"]
            delete_lines.add(line_index)
            if line_index + 1 < len(lines) and not lines[line_index + 1].strip():
                delete_lines.add(line_index + 1)
            elif line_index > 0 and not lines[line_index - 1].strip():
                delete_lines.add(line_index - 1)
            continue
        new_line = "#" * result["level"] + " " + result["text"]
        if new_line != lines[heading["line"]]:
            replacements[heading["line"]] = new_line

    new_lines = []
    for index, line in enumerate(lines):
        if index in delete_lines:
            continue
        new_lines.append(replacements.get(index, line))
    normalized = "\n".join(new_lines)
    if markdown.endswith("\n"):
        normalized += "\n"
    return normalized, report


def apply_outline_structure_file(markdown_path, pdf_path, report_path=None):
    markdown_path = Path(markdown_path)
    markdown = markdown_path.read_text(encoding="utf-8")
    normalized, report = apply_outline_structure(markdown, pdf_path)
    if normalized != markdown:
        markdown_path.write_text(normalized, encoding="utf-8")
    if report_path is None:
        report_path = markdown_path.with_name(f"{markdown_path.stem}_outline.json")
    Path(report_path).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report
