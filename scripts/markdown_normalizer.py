#!/usr/bin/env python3
"""Normalize structural artefacts in converted Markdown."""

import re
import unicodedata

_ROMAN_RE = re.compile(
    r"^M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$"
)
_ASTERISK_ORNAMENT_RE = re.compile(r"^(?:\\?\*[\s\\*]*)+$")
_SUPERSCRIPT_ARTIFACT_RE = re.compile(r"\^\{3\.")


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


def _is_isolated(lines, index):
    before = index == 0 or not lines[index - 1].strip()
    after = index + 1 >= len(lines) or not lines[index + 1].strip()
    return before and after


def _is_ornament(line):
    stripped = line.strip()
    if stripped.startswith("#"):
        stripped = stripped.lstrip("#").strip()
    if not stripped:
        return False
    if _ASTERISK_ORNAMENT_RE.match(stripped):
        return True

    letters = [char for char in stripped if char.isalpha()]
    if not letters or len(stripped) > 4:
        return False
    return all(
        "LATIN" not in unicodedata.name(char, "") for char in letters
    )


def normalize_markdown(markdown):
    """Return the normalized Markdown and a report of applied rules."""
    trailing_newline = markdown.endswith("\n")
    lines = markdown.splitlines()
    result = []
    report = {
        "chapters_merged": 0,
        "separators": 0,
        "superscripts_repaired": 0,
    }

    index = 0
    while index < len(lines):
        line = lines[index]

        numeral_match = re.match(
            r"^(?:##[ \t]+)?([IVXLCDMivxlcdm]+)$", line.strip()
        )
        if numeral_match:
            next_index = index + 1
            while next_index < len(lines) and not lines[next_index].strip():
                next_index += 1
            if (
                next_index > index + 1
                and next_index < len(lines)
                and lines[next_index].startswith("## ")
                and _is_isolated(lines, index)
                and (
                    next_index + 1 >= len(lines)
                    or not lines[next_index + 1].strip()
                )
            ):
                numeral = numeral_match.group(1).upper()
                if _ROMAN_RE.match(numeral):
                    title = lines[next_index][3:].strip()
                    result.append(f"## {numeral} - {_sentence_case(title)}")
                    report["chapters_merged"] += 1
                    index = next_index + 1
                    continue

        if _is_isolated(lines, index) and _is_ornament(line):
            result.append("---")
            report["separators"] += 1
            index += 1
            continue

        result.append(line)
        index += 1

    normalized = "\n".join(result)
    normalized, count = _SUPERSCRIPT_ARTIFACT_RE.subn("¹.", normalized)
    report["superscripts_repaired"] = count
    if trailing_newline:
        normalized += "\n"
    return normalized, report
