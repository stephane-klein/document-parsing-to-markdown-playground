#!/usr/bin/env python3
"""Clean a converted book with one LLM call and add YAML frontmatter."""

import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import yaml

from model_pricing import estimate_cost, load_pricing

PROMPT_VERSION = "marker-llm-cleanup-v3"
DEFAULT_ENDPOINT = "https://opencode.ai/zen/go/v1/chat/completions"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_SESSION = "document-parsing-to-markdown-playground/0.1"
REASONING_EFFORT = os.environ.get("MARKER_LLM_REASONING_EFFORT", "").strip() or None
REASONING_LABEL = REASONING_EFFORT or "default"
CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "marker-llm-cleanup"

SYSTEM_PROMPT = (
    "You clean the Markdown output of a converted PDF book. "
    "The user sends a JSON object with filename, filename_hints and blocks. "
    "Each block has an integer id, a type and a text preview or the full text. "
    "Choose the editorial blocks and page furniture to remove: cover, half-title, "
    "title pages, the same author page, legal and copyright mentions, printing "
    "mentions, table of contents, publisher advertisements, and running headers "
    "repeated through the body. Keep all authorial content: prefaces, forewords, "
    "introductions, chapters, conclusions, postfaces, notes, bibliographies and "
    "appendices. Keep thematic breaks (`---`) inside the body: they mark section "
    "breaks. Keep every image block (`![...]`) inside the body: images are "
    "extracted figures. Keep the first occurrence of a part title when it "
    "opens a real part, and remove only later repeated running headers. "
    "Also extract bibliographic metadata from the filename hints and from the "
    "front and back blocks. "
    "Return JSON only, with keys metadata, drop_ranges, drop_block_ids and reason. "
    "drop_ranges is a list of inclusive [start, end] block id pairs. "
    "drop_block_ids is a list of isolated block ids. "
    "metadata has keys title, authors (list of strings), publisher, edition, "
    "publication_year (integer or null), translators (list of strings), "
    "printing_year (integer or null), book_identifier (string) and language "
    "(ISO code or null). Use null for unknown scalar values and [] for unknown "
    "lists. Never return ranges that remove every block."
)

_FILENAME_HINTS_RE = re.compile(
    r"^(?P<title>.+?)\{(?P<author>[^}]+)\}"
    r"\((?P<year>\d{4}),\s*(?P<publisher>[^)]+)\)"
    r"\{(?P<identifier>[^}]+)\}"
)


def _progress(message):
    print(f"[marker-llm] {message}", file=sys.stderr, flush=True)


def _filename_hints(input_path):
    stem = Path(input_path).name
    match = _FILENAME_HINTS_RE.match(stem)
    if match is None:
        return {}
    return {
        "title": match.group("title").strip(),
        "author": match.group("author").strip(),
        "publication_year": int(match.group("year")),
        "publisher": match.group("publisher").strip(),
        "book_identifier": match.group("identifier").strip(),
    }


def _split_blocks(markdown):
    text = markdown.strip()
    raw_blocks = re.split(r"\n[ \t]*\n+", text) if text else []
    body_blocks = []
    footnote_blocks = []
    for block in raw_blocks:
        if re.match(r"^\[\^[^\]]+\]:", block.lstrip()):
            footnote_blocks.append(block)
        else:
            body_blocks.append(block)
    return body_blocks, footnote_blocks


def _block_type(block):
    stripped = block.lstrip()
    if stripped.startswith("#"):
        return "heading"
    if stripped.startswith(">"):
        return "quote"
    if re.fullmatch(r"[-*_]{3,}", stripped):
        return "separator"
    if stripped.startswith("!["):
        return "image"
    return "paragraph"


def _blocks_payload(body_blocks):
    total = len(body_blocks)
    payload = []
    for index, block in enumerate(body_blocks):
        kind = _block_type(block)
        text = block.strip()
        full = index < 35 or index >= total - 25 or kind == "heading"
        if full:
            if len(text) > 4000:
                text = text[:4000].rstrip() + "..."
        elif len(text) > 180:
            text = text[:180].rstrip() + "..."
        payload.append({"id": index, "type": kind, "text": text})
    return payload


def _usage_summary(usage):
    if not isinstance(usage, dict):
        return {}
    summary = {}
    keys = ("prompt_tokens", "completion_tokens", "total_tokens", "cost")
    for key in keys:
        if key in usage:
            summary[key] = usage[key]
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        summary["prompt_tokens_details"] = details
    opencode = usage.get("opencode")
    if isinstance(opencode, dict):
        summary["opencode"] = opencode
    return summary


def _format_tokens(usage):
    total = usage.get("total_tokens")
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    if total is None:
        return None
    parts = []
    if prompt is not None:
        parts.append(f"{prompt} in")
    if completion is not None:
        parts.append(f"{completion} out")
    suffix = f": {', '.join(parts)}" if parts else ""
    return f"{total} tokens{suffix}"


def _parse_json(content):
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    return json.loads(content)


def _call_llm(payload, model, endpoint):
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is missing; run this task through fnox exec"
        )

    request_payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(payload, ensure_ascii=False),
            },
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    if REASONING_EFFORT:
        request_payload["reasoning_effort"] = REASONING_EFFORT
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": DEFAULT_SESSION,
    }
    if "opencode.ai" in endpoint:
        headers["x-opencode-session"] = os.environ.get(
            "MARKER_LLM_SESSION", DEFAULT_SESSION
        )

    request = urllib.request.Request(
        endpoint,
        data=json.dumps(request_payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        body = json.loads(response.read().decode("utf-8"))

    content = body["choices"][0]["message"]["content"]
    result = _parse_json(content)
    if not isinstance(result, dict):
        raise ValueError("LLM response is not a JSON object")
    return result, _usage_summary(body.get("usage"))


def _resolve_cleanup(payload, model, endpoint, on_miss=None, price_for_call=None):
    cache_input = {
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "payload": payload,
    }
    if REASONING_EFFORT:
        cache_input["reasoning_effort"] = REASONING_EFFORT
    cache_key = hashlib.sha256(
        json.dumps(cache_input, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    cache_file = CACHE_DIR / f"{cache_key}.json"

    no_cache = os.environ.get("MARKER_LLM_NO_CACHE") == "1"
    if not no_cache and cache_file.exists():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        return (
            cached["response"],
            True,
            cached.get("usage", {}),
            0.0,
            cached.get("pricing"),
        )

    if on_miss is not None:
        on_miss()
    called_at = datetime.now(timezone.utc)
    result, usage = _call_llm(payload, model, endpoint)
    estimated_cost = None
    pricing_info = None
    if price_for_call is not None:
        price = price_for_call(called_at)
        if price is not None:
            pricing_info = price.to_dict()
            cost = estimate_cost(price, usage)
            if cost is not None:
                estimated_cost = round(cost, 6)

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps(
            {
                "model": model,
                "prompt_version": PROMPT_VERSION,
                "reasoning_effort": REASONING_LABEL,
                "payload": payload,
                "response": result,
                "usage": usage,
                "estimated_cost_usd": estimated_cost,
                "pricing": pricing_info,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return result, False, usage, estimated_cost, pricing_info


class _CleanDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


def _clean_string(value):
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"\s+", " ", value).strip()
    return cleaned or None


def _clean_list(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        cleaned = _clean_string(item)
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _clean_year(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        match = re.search(r"\b(1\d{3}|20\d{2})\b", value)
        if match:
            return int(match.group(1))
    return None


def _normalize_metadata(raw, hints):
    raw = raw if isinstance(raw, dict) else {}
    title = _clean_string(raw.get("title")) or _clean_string(hints.get("title"))
    authors = _clean_list(raw.get("authors"))
    if not authors and hints.get("author"):
        authors = [hints["author"]]
    return {
        "title": title,
        "authors": authors,
        "publisher": _clean_string(raw.get("publisher"))
        or _clean_string(hints.get("publisher")),
        "edition": _clean_string(raw.get("edition")),
        "publication_year": _clean_year(raw.get("publication_year"))
        or _clean_year(hints.get("publication_year")),
        "translators": _clean_list(raw.get("translators")),
        "printing_year": _clean_year(raw.get("printing_year")),
        "book_identifier": _clean_string(raw.get("book_identifier"))
        or _clean_string(hints.get("book_identifier")),
        "language": _clean_string(raw.get("language")),
    }


def _select_drops(result, body_blocks):
    block_count = len(body_blocks)
    dropped = set()
    drop_ranges = result.get("drop_ranges") or []
    drop_ids = result.get("drop_block_ids") or []
    image_ids = {
        index
        for index, block in enumerate(body_blocks)
        if _block_type(block) == "image"
    }
    if not isinstance(drop_ranges, list) or not isinstance(drop_ids, list):
        raise ValueError("drop_ranges and drop_block_ids must be lists")
    for item in drop_ranges:
        if (
            not isinstance(item, (list, tuple))
            or len(item) != 2
            or not all(isinstance(value, int) and not isinstance(value, bool) for value in item)
        ):
            raise ValueError(f"invalid drop range: {item!r}")
        start, end = item
        if start < 0 or end < start or end >= block_count:
            raise ValueError(f"drop range out of bounds: {item!r}")
        dropped.update(range(start, end + 1))
    for item in drop_ids:
        if not isinstance(item, int) or isinstance(item, bool):
            raise ValueError(f"invalid drop block id: {item!r}")
        if item < 0 or item >= block_count:
            raise ValueError(f"drop block id out of bounds: {item!r}")
        if _block_type(body_blocks[item]) == "separator":
            continue
        dropped.add(item)
    dropped.difference_update(image_ids)
    if dropped and len(dropped) >= block_count:
        raise ValueError("the LLM response drops every block")
    return dropped


def cleanup_markdown(markdown, input_path, output_dir=None):
    hints = _filename_hints(input_path)
    body_blocks, footnote_blocks = _split_blocks(markdown)
    if not body_blocks:
        raise ValueError("The Markdown has no blocks to clean")
    block_count = len(body_blocks)

    model = os.environ.get("MARKER_LLM_MODEL", DEFAULT_MODEL)
    endpoint = os.environ.get("MARKER_LLM_ENDPOINT", DEFAULT_ENDPOINT)
    payload = {
        "filename": Path(input_path).name,
        "filename_hints": hints,
        "blocks": _blocks_payload(body_blocks),
    }
    pricing = load_pricing(
        endpoint,
        warn=lambda message: _progress(f"pricing unavailable: {message}"),
    )
    provider = pricing.provider if pricing is not None else None
    _progress(
        f"cleanup: model {model}, provider {provider or 'unknown'}, "
        f"reasoning {REASONING_LABEL}"
    )

    started = time.perf_counter()
    try:
        result, cached, usage, estimated_cost, pricing_info = _resolve_cleanup(
            payload,
            model,
            endpoint,
            on_miss=lambda: _progress(
                f"cleanup: querying {model} with {block_count} block(s)..."
            ),
            price_for_call=lambda called_at: (
                pricing.price_at(model, called_at) if pricing is not None else None
            ),
        )
    except Exception as error:
        raise RuntimeError(f"cleanup request failed: {error}") from error
    elapsed = time.perf_counter() - started

    dropped = _select_drops(result, body_blocks)
    metadata = _normalize_metadata(result.get("metadata"), hints)
    kept = [block for index, block in enumerate(body_blocks) if index not in dropped]
    if not kept:
        raise ValueError("The cleanup left no content block")

    title = metadata["title"]
    if title is None:
        first_heading = next(
            (
                re.sub(r"^#+\s*", "", block.lstrip()).strip()
                for block in kept
                if block.lstrip().startswith("#")
            ),
            None,
        )
        title = first_heading or "Untitled"
        metadata["title"] = title

    if kept and re.match(r"^#\s+", kept[0]):
        first_title = re.sub(r"^#\s+", "", kept[0]).strip()
        if first_title == title:
            kept = kept[1:]

    frontmatter = yaml.dump(
        metadata,
        Dumper=_CleanDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        indent=2,
    ).rstrip()
    parts = [f"---\n{frontmatter}\n---", f"# {title}"]
    parts.extend(kept)
    if footnote_blocks:
        parts.extend(footnote_blocks)
    cleaned = "\n\n".join(parts).rstrip() + "\n"

    reason = _clean_string(result.get("reason")) or ""
    report = {
        "prompt_version": PROMPT_VERSION,
        "model": model,
        "provider": provider,
        "reasoning_effort": REASONING_LABEL,
        "cached": cached,
        "metadata": metadata,
        "drop_ranges": result.get("drop_ranges") or [],
        "drop_block_ids": result.get("drop_block_ids") or [],
        "dropped_blocks": [
            {
                "id": index,
                "type": _block_type(body_blocks[index]),
                "preview": body_blocks[index].replace("\n", " ")[:160],
            }
            for index in sorted(dropped)
        ],
        "kept_block_count": len(kept),
        "reason": reason,
        "duration_ms": round(elapsed * 1000),
        "usage": usage,
        "estimated_cost_usd": estimated_cost,
        "pricing": pricing_info,
    }

    if cached:
        _progress(
            f"cleanup: cache hit, {len(dropped)} block(s) dropped, "
            f"{len(kept)} kept ({elapsed:.2f}s, no API tokens)"
        )
    else:
        tokens = _format_tokens(usage)
        cost_text = ""
        if estimated_cost is not None:
            cost_text = f", ~${estimated_cost:.6f}"
        tokens_text = f", {tokens}" if tokens else ""
        _progress(
            f"cleanup: {len(dropped)} block(s) dropped, {len(kept)} kept "
            f"({elapsed:.2f}s{tokens_text}{cost_text})"
        )

    if output_dir is not None:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
    return cleaned, report


def cleanup_markdown_file(markdown_path, input_path, report_path=None):
    markdown_path = Path(markdown_path)
    markdown = markdown_path.read_text(encoding="utf-8")
    cleaned, report = cleanup_markdown(markdown, input_path)
    markdown_path.write_text(cleaned, encoding="utf-8")
    if report_path is None:
        report_path = markdown_path.with_name(
            f"{markdown_path.stem}_llm_cleanup.json"
        )
    Path(report_path).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: marker_llm_cleanup.py <markdown>", file=sys.stderr)
        sys.exit(2)
    path = Path(sys.argv[1])
    input_pdf = os.environ.get("MARKER_INPUT_PATH", "")
    cleanup_markdown_file(path, input_pdf or path.name)
