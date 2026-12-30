"""Find the heading levels of a book without usable PDF bookmarks."""

import hashlib
import json
import os
import re

from model_pricing import estimate_cost
from page_client import ENDPOINT, MODEL, USER_AGENT, _post_chat
from page_prompt import HEADINGS_PROMPT

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)\s*$")


def session_id(name):
    """Return the short session id used in the OpenCode header."""
    return hashlib.sha256(str(name).encode("utf-8")).hexdigest()[:12]


def table_of_contents(records):
    """Return the Markdown of the pages whose kind is toc."""
    parts = []
    for page in sorted(records):
        result = records[page]
        if (result.get("kind") or "").lower() != "toc":
            continue
        markdown = (result.get("markdown") or "").strip()
        if markdown:
            parts.append(markdown)
    return "\n\n".join(parts)


def headings_from_markdown(markdown):
    """Return the body headings of a book, excluding the book title."""
    headings = []
    in_fence = False
    title_seen = False
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _HEADING_RE.match(line)
        if match is None:
            continue
        level = len(match.group(1))
        text = match.group(2).strip()
        if not title_seen and level == 1:
            title_seen = True
            continue
        headings.append(
            {
                "id": len(headings),
                "page": 0,
                "level": level,
                "text": text,
            }
        )
    return headings


def _normalize(text):
    return re.sub(r"\s+", " ", text).strip().casefold()


def attach_pages(headings, source_headings):
    """Add the printed page number of each heading from the page blocks."""
    source = list(source_headings or [])
    index = 0
    for heading in headings:
        text = heading["text"]
        matched = None
        if index < len(source):
            if _normalize(source[index]["text"]) == _normalize(text):
                matched = (index, 1)
            else:
                for span in range(2, min(5, len(source) - index + 1)):
                    texts = [source[index + k]["text"] for k in range(span)]
                    candidates = [
                        texts[0] + " - " + " ".join(texts[1:]),
                        texts[0] + " " + " ".join(texts[1:]),
                        " ".join(texts),
                    ]
                    if any(_normalize(candidate) == _normalize(text) for candidate in candidates):
                        matched = (index, span)
                        break
        if matched is not None:
            start, span = matched
            heading["page"] = int(source[start + span - 1].get("page") or 0)
            index = start + span
            continue
        found = None
        for candidate_index in range(index, len(source)):
            if _normalize(source[candidate_index]["text"]) == _normalize(text):
                found = candidate_index
                break
        if found is not None:
            heading["page"] = int(source[found].get("page") or 0)
            index = found + 1
        elif source:
            heading["page"] = int(source[min(index, len(source) - 1)].get("page") or 0)
    return headings


def payload_headings(headings):
    return [
        {
            "id": item["id"],
            "page": item["page"],
            "level": item["level"],
            "text": item["text"],
        }
        for item in headings
    ]


def validate_levels(levels, headings):
    """Return (clean levels, error message)."""
    if not isinstance(levels, dict):
        return None, "levels is not a JSON object"
    clean = {}
    for heading in headings:
        heading_id = heading["id"]
        key = str(heading_id)
        if key in levels:
            value = levels[key]
        elif heading_id in levels:
            value = levels[heading_id]
        else:
            return None, f"missing id {heading_id}"
        if isinstance(value, bool) or not isinstance(value, int):
            return None, f"invalid level for id {heading_id}: {value!r}"
        if value < 0:
            return None, f"level out of range for id {heading_id}: {value}"
        # Markdown has six levels. A deeper heading gets the last one.
        clean[heading_id] = min(value, 6)
    zero_count = sum(1 for value in clean.values() if value == 0)
    if headings and zero_count > len(headings) / 5:
        return None, f"too many level 0: {zero_count}/{len(headings)}"
    return clean, None


def _parse_json(content):
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return json.loads(text)


def request_levels(
    toc_markdown,
    headings,
    *,
    model=MODEL,
    endpoint=ENDPOINT,
    api_key=None,
    session_name="page-headings",
    price=None,
    max_tokens=6000,
):
    """Ask the model for the level of each heading.

    Return (levels or None, info dictionary).
    """
    api_key = api_key or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is missing; run this task through fnox exec")
    user_payload = {
        "table_of_contents": toc_markdown,
        "headings": payload_headings(headings),
    }
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": HEADINGS_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        "temperature": 0,
        "reasoning_effort": "none",
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    if "opencode.ai" in endpoint:
        headers["x-opencode-session"] = session_id(session_name)
    response = _post_chat(endpoint, headers, body)
    usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
    cost = estimate_cost(price, usage) if price is not None else 0.0
    choice = response["choices"][0]
    content = choice["message"].get("content") or ""
    info = {
        "model": model,
        "endpoint": endpoint,
        "usage": usage,
        "cost_usd": round(cost or 0.0, 6),
    }
    try:
        result = _parse_json(content)
    except (ValueError, TypeError) as error:
        info["valid"] = False
        info["error"] = f"invalid JSON: {error}"
        return None, info
    if not isinstance(result, dict):
        info["valid"] = False
        info["error"] = "response is not a JSON object"
        return None, info
    levels, error = validate_levels(result.get("levels"), headings)
    if error is not None:
        info["valid"] = False
        info["error"] = error
        return None, info
    info["valid"] = True
    info["error"] = None
    return levels, info


def apply_levels(markdown, levels):
    """Replace heading levels in Markdown. Level 0 gives a paragraph."""
    lines = markdown.splitlines()
    result = []
    in_fence = False
    title_seen = False
    heading_index = 0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            result.append(line)
            continue
        if in_fence:
            result.append(line)
            continue
        match = _HEADING_RE.match(line)
        if match is None:
            result.append(line)
            continue
        level = len(match.group(1))
        text = match.group(2)
        if not title_seen and level == 1:
            title_seen = True
            result.append(line)
            continue
        if heading_index not in levels:
            raise ValueError(f"no level for heading {heading_index}")
        new_level = levels[heading_index]
        if new_level == 0:
            result.append(text)
        else:
            result.append("#" * new_level + " " + text)
        heading_index += 1
    output = "\n".join(result)
    if markdown.endswith("\n"):
        output += "\n"
    return output


def apply_to_markdown(markdown, toc_markdown, source_headings, **kwargs):
    """Find heading levels and apply them. Return (markdown, report)."""
    headings = headings_from_markdown(markdown)
    attach_pages(headings, source_headings)
    if not headings:
        return markdown, {
            "applied": False,
            "count": 0,
            "error": "no headings",
            "levels": {},
        }
    levels, info = request_levels(toc_markdown, headings, **kwargs)
    report = dict(info)
    report["count"] = len(headings)
    report["headings"] = payload_headings(headings)
    if levels is None:
        report["applied"] = False
        report["levels"] = {}
        return markdown, report
    updated = apply_levels(markdown, levels)
    report["applied"] = True
    report["levels"] = {str(key): value for key, value in sorted(levels.items())}
    return updated, report
