#!/usr/bin/env python3
"""Normalize structural artefacts in converted Markdown."""

import re
import unicodedata

_ROMAN_RE = re.compile(
    r"^M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$"
)
_ASTERISK_ORNAMENT_RE = re.compile(r"^(?:\\?\*[\s\\*]*)+$")
_SUPERSCRIPT_ARTIFACT_RE = re.compile(r"\^\{3\.")
_QUOTED_HEADING_RE = re.compile(r"^((?:>[ \t]*)+)#{1,6}[ \t]+(.+?)\s*$")
_HEADING_RE = re.compile(r"^(#{1,6}[ \t]+)(.+?)\s*$")
_LEADIN_LABEL_RE = re.compile(
    r"^((?:>[ \t]*)*)((?:<span[^>]*></span>)*)"
    r"((?:D[ée]finition|D[ée]monstration|Th[ée]or[èe]me|Proposition|Lemme|"
    r"Corollaire|Remarque)\b[^:\n]{0,80}:)[ \t]+(.+)$",
    re.IGNORECASE,
)
_SPEAKER_LABEL_RE = re.compile(
    r"^((?:>[ \t]*)+)((?:<span[^>]*></span>)*)"
    r"([A-ZÀ-ÖØ-Þ][^\s:]{0,30}"
    r"(?:[ \t]+[A-ZÀ-ÖØ-Þ][^\s:]{0,30}){0,2})"
    r"([ \t\u00a0\u202f]*:)[ \t]+(.+)$"
)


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


def _is_mostly_uppercase(text):
    letters = [
        char for char in text if char.isalpha() and (char.isupper() or char.islower())
    ]
    if len(letters) < 3:
        return False
    uppercase = sum(1 for char in letters if char.isupper())
    return uppercase / len(letters) >= 0.8


def _is_sentence_heading(title):
    stripped = title.strip()
    return stripped.endswith(".") and len(stripped.split()) >= 4


def _is_attribution_line(line):
    stripped = line.lstrip()
    if not stripped.startswith(">"):
        return False
    content = stripped[1:].strip()
    content = re.sub(r"^(?:<span[^>]*></span>\s*)+", "", content)
    return content.startswith("-- ") or content.startswith("— ")


def _merge_blockquote_paragraphs(lines):
    merged = []
    count = 0
    index = 0
    while index < len(lines):
        line = lines[index]
        merged.append(line)
        if line.lstrip().startswith(">") and not _is_attribution_line(line):
            lookahead = index + 1
            blanks = 0
            while lookahead < len(lines) and not lines[lookahead].strip():
                blanks += 1
                lookahead += 1
            if (
                blanks
                and lookahead < len(lines)
                and lines[lookahead].lstrip().startswith(">")
            ):
                merged.append(">")
                count += 1
                index = lookahead
                continue
        index += 1
    return merged, count


def _is_plain_paragraph(line):
    stripped = line.lstrip()
    if not stripped:
        return False
    if stripped.startswith(("#", ">", "|", "```", "---", "<", "[")):
        return False
    if re.match(r"^(?:[-*+]\s|\d+[.)]\s)", stripped):
        return False
    return True


def _is_isolated(lines, index):
    before = index == 0 or not lines[index - 1].strip()
    after = index + 1 >= len(lines) or not lines[index + 1].strip()
    return before and after


def _is_ornament(line):
    stripped = re.sub(r"(?:<span[^>]*></span>)+", "", line).strip()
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
        "quoted_headings_bolded": 0,
        "uppercase_headings_lowercased": 0,
        "false_headings_demoted": 0,
        "leadin_labels_bolded": 0,
        "speaker_labels_bolded": 0,
        "blockquote_paragraphs_merged": 0,
    }

    index = 0
    while index < len(lines):
        line = lines[index]

        leadin = _LEADIN_LABEL_RE.match(line)
        if leadin:
            prefix, spans, label, body = leadin.groups()
            result.append(
                f"{prefix}{spans}**{label.strip()}** {body.strip()}"
            )
            report["leadin_labels_bolded"] += 1
            index += 1
            continue

        speaker = _SPEAKER_LABEL_RE.match(line)
        if speaker:
            prefix, spans, label, colon, body = speaker.groups()
            result.append(
                f"{prefix}{spans}**{label}{colon}** {body.strip()}"
            )
            report["speaker_labels_bolded"] += 1
            index += 1
            continue

        quoted_heading = _QUOTED_HEADING_RE.match(line)
        if quoted_heading:
            prefix, title = quoted_heading.groups()
            title = title.strip()
            if _is_mostly_uppercase(title):
                title = _sentence_case(title)
                report["uppercase_headings_lowercased"] += 1
            result.append(f"{prefix}**{title}**")
            report["quoted_headings_bolded"] += 1
            index += 1
            continue

        if _is_isolated(lines, index) and _is_ornament(line):
            result.append("---")
            report["separators"] += 1
            index += 1
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            prefix, title = heading.groups()
            if _is_mostly_uppercase(title):
                title = _sentence_case(title)
                report["uppercase_headings_lowercased"] += 1
            if _is_sentence_heading(title):
                next_index = index + 1
                while next_index < len(lines) and not lines[next_index].strip():
                    next_index += 1
                if next_index < len(lines) and _is_plain_paragraph(
                    lines[next_index]
                ):
                    result.append(title + " " + lines[next_index].strip())
                    report["false_headings_demoted"] += 1
                    index = next_index + 1
                    continue
                result.append(title)
                report["false_headings_demoted"] += 1
                index += 1
                continue
            result.append(prefix + title)
            index += 1
            continue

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

        result.append(line)
        index += 1

    result, merged = _merge_blockquote_paragraphs(result)
    report["blockquote_paragraphs_merged"] = merged
    normalized = "\n".join(result)
    normalized, count = _SUPERSCRIPT_ARTIFACT_RE.subn("¹.", normalized)
    report["superscripts_repaired"] = count
    if trailing_newline:
        normalized += "\n"
    return normalized, report
