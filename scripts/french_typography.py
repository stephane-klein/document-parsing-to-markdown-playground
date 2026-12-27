#!/usr/bin/env python3
"""Apply French typography rules to French Markdown documents."""

import re

NARROW_NO_BREAK_SPACE = "\u202f"
NO_BREAK_SPACE = "\u00a0"

_PROTECTED_RE = re.compile(
    r"```[\s\S]*?```"
    r"|~~~[\s\S]*?~~~"
    r"|`[^`\n]*`"
    r"|<[^>\n]+>"
    r"|&(?:[A-Za-z][A-Za-z0-9]+|#\d+|#x[0-9A-Fa-f]+);"
    r"|!\[[^\]]*\]\([^)]*\)"
    r"|\[[^\]]+\]\([^)]*\)"
    r"|\[\^[^\]]+\]:?"
    r"|https?://[^\s)>]+"
    r"|\$[^$\n]+\$"
)
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x01")
_FRONTMATTER_RE = re.compile(r"\A---\n[\s\S]*?\n---\n")
_LANGUAGE_RE = re.compile(r"^language:\s*['\"]?([A-Za-z-]+)", re.MULTILINE)


def _protect(text):
    protected = []

    def replace(match):
        protected.append(match.group(0))
        return f"\x00{len(protected) - 1}\x01"

    masked = _PROTECTED_RE.sub(replace, text)

    def restore(match):
        return protected[int(match.group(1))]

    return masked, restore


def apply_french_typography(text):
    masked, restore = _protect(text)

    count = 0
    replacements = [
        (r"[ \t]+([,.])", r"\1"),
        (r"[ \t]+»", NO_BREAK_SPACE + "»"),
        (r"(?<=\S)»", NO_BREAK_SPACE + "»"),
        (r"«[ \t]+", "«" + NO_BREAK_SPACE),
        (r"«(?=[^\s\u00a0\u202f])", "«" + NO_BREAK_SPACE),
        (r"[ \t]+([;!?])", NARROW_NO_BREAK_SPACE + r"\1"),
        (
            r"(?<![ \t\u00a0\u202f\n])([;!?])",
            NARROW_NO_BREAK_SPACE + r"\1",
        ),
        (r"(\S)[ \t]*:(?!\d)", r"\1" + NO_BREAK_SPACE + ":"),
        (r"(\S)[ \t]*([%€])", r"\1" + NO_BREAK_SPACE + r"\2"),
        (r"\b([Nn])\s+[Oo]\s+(\d+)", r"\1° \2"),
        (r"(?<=[A-Za-zÀ-ÖØ-öø-ÿŒœ])'(?=[A-Za-zÀ-ÖØ-öø-ÿŒœ])", "’"),
    ]
    for pattern, replacement in replacements:
        masked, applied = re.subn(pattern, replacement, masked)
        count += applied

    restored = _PLACEHOLDER_RE.sub(restore, masked)
    return restored, count


def normalize_markdown_typography(markdown):
    """Apply French typography when the frontmatter language is French."""
    frontmatter_match = _FRONTMATTER_RE.match(markdown)
    if frontmatter_match is None:
        return markdown, 0
    frontmatter = frontmatter_match.group(0)
    language_match = _LANGUAGE_RE.search(frontmatter)
    if language_match is None:
        return markdown, 0
    if not language_match.group(1).lower().startswith("fr"):
        return markdown, 0
    body = markdown[len(frontmatter) :]
    normalized, count = apply_french_typography(body)
    return frontmatter + normalized, count
