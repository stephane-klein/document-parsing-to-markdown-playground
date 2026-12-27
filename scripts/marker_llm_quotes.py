import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from marker.processors import BaseProcessor
from marker.schema import BlockTypes
from marker.schema.document import Document

PROMPT_VERSION = "marker-llm-quotes-v1"
DEFAULT_ENDPOINT = "https://opencode.ai/zen/go/v1/chat/completions"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_SESSION = "document-parsing-to-markdown-playground/0.1"
CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "marker-llm-quotes"

ALLOWED_BLOCK_TYPES = {
    BlockTypes.Text,
    BlockTypes.TextInlineMath,
    BlockTypes.SectionHeader,
}

SYSTEM_PROMPT = (
    "You annotate the block structure of a parsed PDF book. "
    "The user sends a JSON object with consecutive blocks in reading order. "
    "Blocks tagged quoted=true were already detected as a blockquote by layout geometry. "
    "The other blocks are candidates around that blockquote. "
    "Decide which unquoted blocks belong to the same blockquote, such as the title of a quoted article. "
    "Do not include the author's own sentence that introduces or comments on the quote. "
    "Only select ids of unquoted blocks whose type is SectionHeader, Text or TextInlineMath. "
    "Return only a JSON object with keys include (an array of block ids) and reason (a short string). "
    "Return an empty include array when no other block belongs to the blockquote."
)

RUN_RECORD = {
    "endpoint": os.environ.get("MARKER_LLM_ENDPOINT", DEFAULT_ENDPOINT),
    "model": os.environ.get("MARKER_LLM_MODEL", DEFAULT_MODEL),
    "prompt_version": PROMPT_VERSION,
    "calls": [],
}


def _progress(message):
    print(f"[marker-llm] {message}", file=sys.stderr, flush=True)


def _clean_text(raw):
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))
    return re.sub(r"\s+", " ", text).strip()[:1500]


def _block_text(block):
    raw = getattr(block, "html", None) or getattr(block, "text", "") or ""
    return _clean_text(raw)


def _ordered_blocks(document):
    ordered = []
    for page in document.pages:
        for block_id in page.structure or []:
            block = page.get_block(block_id)
            if block is None or block.removed or block.ignore_for_output:
                continue
            ordered.append(block)
    return ordered


def _window_for_zone(blocks, start, end):
    indices = []
    for index in range(max(0, start - 3), start):
        indices.append(index)
    for index in range(start, min(end + 1, start + 2)):
        indices.append(index)
    for index in range(max(start, end - 1), end + 1):
        indices.append(index)
    for index in range(end + 1, min(len(blocks), end + 4)):
        indices.append(index)

    window = []
    seen = set()
    for index in indices:
        if index in seen:
            continue
        seen.add(index)
        block = blocks[index]
        window.append(
            {
                "id": str(block.id),
                "type": block.block_type.name,
                "quoted": bool(getattr(block, "blockquote", False)),
                "text": _block_text(block),
            }
        )
    return window


def _page_span(blocks, start, end):
    pages = sorted({block.id.page_id for block in blocks[start : end + 1]})
    if len(pages) == 1:
        return str(pages[0])
    return f"{pages[0]}-{pages[-1]}"


def _usage_summary(usage):
    if not isinstance(usage, dict):
        return {}
    keys = ("prompt_tokens", "completion_tokens", "total_tokens", "cost")
    return {key: usage[key] for key in keys if key in usage}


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


def _call_llm(window, model, endpoint):
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is missing; run this task through fnox exec"
        )

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps({"blocks": window}, ensure_ascii=False),
            },
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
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
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        body = json.loads(response.read().decode("utf-8"))

    content = body["choices"][0]["message"]["content"].strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    result = json.loads(content)
    if not isinstance(result, dict) or not isinstance(result.get("include"), list):
        raise ValueError("LLM response does not contain an include list")
    return (
        {
            "include": [item for item in result["include"] if isinstance(item, str)],
            "reason": str(result.get("reason", "")),
        },
        _usage_summary(body.get("usage")),
    )


def _resolve_include(window, model, endpoint, on_miss=None):
    cache_input = {
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "window": window,
    }
    cache_key = hashlib.sha256(
        json.dumps(cache_input, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    cache_file = CACHE_DIR / f"{cache_key}.json"

    if cache_file.exists():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        result = {
            "include": cached["response"]["include"],
            "reason": cached["response"].get("reason", ""),
        }
        return result, cache_key, True, cached.get("usage", {})

    if on_miss is not None:
        on_miss()
    result, usage = _call_llm(window, model, endpoint)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps(
            {
                "model": model,
                "prompt_version": PROMPT_VERSION,
                "window": window,
                "response": result,
                "usage": usage,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return result, cache_key, False, usage


def contextualize_quotes(document):
    model = os.environ.get("MARKER_LLM_MODEL", DEFAULT_MODEL)
    endpoint = os.environ.get("MARKER_LLM_ENDPOINT", DEFAULT_ENDPOINT)
    blocks = _ordered_blocks(document)
    quoted = [bool(getattr(block, "blockquote", False)) for block in blocks]

    zones = []
    index = 0
    while index < len(blocks):
        if not quoted[index]:
            index += 1
            continue
        start = index
        while index + 1 < len(blocks) and quoted[index + 1]:
            index += 1
        zones.append((start, index))
        index += 1

    if not zones:
        _progress("no quote zone found")
        return

    _progress(f"{len(zones)} quote zone(s) found")

    for zone_no, (start, end) in enumerate(zones, 1):
        window = _window_for_zone(blocks, start, end)
        pages = _page_span(blocks, start, end)
        eligible = {
            entry["id"]
            for entry in window
            if not entry["quoted"]
            and entry["type"] in {"Text", "TextInlineMath", "SectionHeader"}
        }
        if not eligible:
            _progress(
                f"zone {zone_no}/{len(zones)} (page(s) {pages}): no ambiguous block, skipped"
            )
            continue

        started = time.perf_counter()

        def on_miss(zone_no=zone_no, total=len(zones), pages=pages, count=len(window)):
            _progress(
                f"zone {zone_no}/{total} (page(s) {pages}): {count} blocks, querying {model}..."
            )

        try:
            result, cache_key, cached, usage = _resolve_include(
                window, model, endpoint, on_miss=on_miss
            )
        except Exception as error:
            _progress(
                f"zone {zone_no}/{len(zones)} (page(s) {pages}): quote resolution failed: {error}"
            )
            continue

        elapsed = time.perf_counter() - started
        selected = [block_id for block_id in result["include"] if block_id in eligible]
        dropped = [block_id for block_id in result["include"] if block_id not in eligible]
        by_id = {str(block.id): block for block in blocks}
        for block_id in selected:
            block = by_id[block_id]
            if getattr(block, "blockquote", False):
                continue
            if block.block_type in ALLOWED_BLOCK_TYPES:
                if block.block_type == BlockTypes.SectionHeader:
                    object.__setattr__(block, "blockquote", True)
                    object.__setattr__(block, "blockquote_level", 1)
                else:
                    block.blockquote = True
                    block.blockquote_level = 1

        action = (
            f"included {len(selected)} block(s)"
            if selected
            else "no block included"
        )
        tokens = _format_tokens(usage)
        cost = usage.get("cost")
        cost_text = f", ${cost}" if isinstance(cost, (int, float)) and cost else ""
        if cached:
            _progress(
                f"zone {zone_no}/{len(zones)} (page(s) {pages}): cache hit, {action} ({elapsed:.2f}s, no API tokens)"
            )
        else:
            ids = f" [{', '.join(selected)}]" if selected else ""
            tokens_text = f", {tokens}" if tokens else ""
            _progress(
                f"zone {zone_no}/{len(zones)} (page(s) {pages}): {action}{ids} "
                f"({elapsed:.2f}s{tokens_text}{cost_text})"
            )

        RUN_RECORD["calls"].append(
            {
                "cache_key": cache_key,
                "cached": cached,
                "duration_ms": round(elapsed * 1000),
                "usage": usage,
                "window_ids": [entry["id"] for entry in window],
                "include": selected,
                "dropped": dropped,
                "reason": result["reason"],
            }
        )

    api_calls = sum(1 for call in RUN_RECORD["calls"] if not call["cached"])
    cache_hits = sum(1 for call in RUN_RECORD["calls"] if call["cached"])
    included = sum(len(call["include"]) for call in RUN_RECORD["calls"])
    total_tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_cost = 0.0
    for call in RUN_RECORD["calls"]:
        if call["cached"]:
            continue
        usage = call.get("usage") or {}
        total_tokens += usage.get("total_tokens") or 0
        prompt_tokens += usage.get("prompt_tokens") or 0
        completion_tokens += usage.get("completion_tokens") or 0
        cost = usage.get("cost")
        if isinstance(cost, (int, float)):
            total_cost += cost
    summary = (
        f"done: {len(zones)} zone(s), {api_calls} API call(s), "
        f"{cache_hits} cache hit(s), {included} block(s) included"
    )
    if total_tokens:
        summary += (
            f", {total_tokens} API tokens "
            f"({prompt_tokens} in, {completion_tokens} out)"
        )
    else:
        summary += ", 0 API tokens"
    if total_cost:
        summary += f", ${total_cost}"
    _progress(summary)


class ContextualBlockquoteProcessor(BaseProcessor):
    """Resolve ambiguous quote boundaries with an LLM."""

    def __init__(self, config):
        super().__init__(config)

    def __call__(self, document: Document):
        contextualize_quotes(document)


def write_run_record(output_dir, input_path):
    if not RUN_RECORD["calls"]:
        return
    output_root = Path(output_dir) / Path(input_path).stem
    if not output_root.is_dir():
        return
    record_path = output_root / f"{Path(input_path).stem}_llm_quotes.json"
    record_path.write_text(
        json.dumps(RUN_RECORD, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
