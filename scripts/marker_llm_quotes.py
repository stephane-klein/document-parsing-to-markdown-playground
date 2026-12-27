import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from marker.processors import BaseProcessor
from marker.schema import BlockTypes
from marker.schema.document import Document

from model_pricing import estimate_cost, load_pricing

PROMPT_VERSION = "marker-llm-quotes-v1"
DEFAULT_ENDPOINT = "https://opencode.ai/zen/go/v1/chat/completions"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_SESSION = "document-parsing-to-markdown-playground/0.1"
REASONING_EFFORT = os.environ.get("MARKER_LLM_REASONING_EFFORT", "").strip() or None
REASONING_LABEL = REASONING_EFFORT or "default"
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
    "reasoning_effort": REASONING_LABEL,
    "prompt_version": PROMPT_VERSION,
    "calls": [],
}


def _progress(message):
    print(f"[marker-llm] {message}", file=sys.stderr, flush=True)


def _clean_text(raw):
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))
    return re.sub(r"\s+", " ", text).strip()[:1500]


def _block_text(block, document=None):
    raw = getattr(block, "html", None) or getattr(block, "text", "") or ""
    if not raw and document is not None:
        try:
            raw = block.raw_text(document)
        except Exception:
            raw = ""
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


def _window_for_zone(blocks, start, end, document=None):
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
                "text": _block_text(block, document),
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
    if REASONING_EFFORT:
        payload["reasoning_effort"] = REASONING_EFFORT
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


def _resolve_include(window, model, endpoint, on_miss=None, price_for_call=None):
    cache_input = {
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "window": window,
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
        if price_for_call is not None and (
            "estimated_cost_usd" not in cached or "pricing" not in cached
        ):
            called_at = datetime.fromtimestamp(
                cache_file.stat().st_mtime, tz=timezone.utc
            )
            price = price_for_call(called_at)
            pricing_info = price.to_dict() if price is not None else None
            estimated_cost = None
            if price is not None:
                cost = estimate_cost(price, cached.get("usage", {}))
                if cost is not None:
                    estimated_cost = round(cost, 6)
            cached["estimated_cost_usd"] = estimated_cost
            cached["pricing"] = pricing_info
            cache_file.write_text(
                json.dumps(cached, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        result = {
            "include": cached["response"]["include"],
            "reason": cached["response"].get("reason", ""),
        }
        return (
            result,
            cache_key,
            True,
            cached.get("usage", {}),
            cached.get("estimated_cost_usd"),
            cached.get("pricing"),
        )

    if on_miss is not None:
        on_miss()
    called_at = datetime.now(timezone.utc)
    result, usage = _call_llm(window, model, endpoint)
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
                "window": window,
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
    return result, cache_key, False, usage, estimated_cost, pricing_info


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

    pricing = load_pricing(
        endpoint,
        warn=lambda message: _progress(f"pricing unavailable: {message}"),
    )
    provider = pricing.provider if pricing is not None else None
    RUN_RECORD["provider"] = provider
    _progress(
        f"model: {model}, provider: {provider or 'unknown'}, "
        f"reasoning: {REASONING_LABEL}"
    )
    _progress(f"{len(zones)} quote zone(s) found")

    model_price_warned = False

    def price_for_call(called_at):
        nonlocal model_price_warned
        if pricing is None:
            return None
        price = pricing.price_at(model, called_at)
        if price is None and not model_price_warned:
            _progress(f"pricing: no price found for model {model}")
            model_price_warned = True
        return price

    for zone_no, (start, end) in enumerate(zones, 1):
        window = _window_for_zone(blocks, start, end, document)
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
            (
                result,
                cache_key,
                cached,
                usage,
                estimated_cost,
                pricing_info,
            ) = _resolve_include(
                window,
                model,
                endpoint,
                on_miss=on_miss,
                price_for_call=price_for_call,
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
        cost_text = ""
        if not cached:
            if estimated_cost is not None:
                cost_text = f", ~${estimated_cost:.6f}"
            else:
                cost = usage.get("cost")
                if isinstance(cost, (int, float)) and cost:
                    cost_text = f", ${cost}"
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

        if cached:
            recorded_cost = 0.0
            recorded_price = None
        else:
            recorded_cost = estimated_cost
            recorded_price = pricing_info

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
                "estimated_cost_usd": recorded_cost,
                "pricing": recorded_price,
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
        cost = call.get("estimated_cost_usd")
        if not isinstance(cost, (int, float)):
            cost = usage.get("cost")
        if isinstance(cost, (int, float)):
            total_cost += cost
    RUN_RECORD["estimated_cost_usd"] = round(total_cost, 6)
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
        summary += f", ~${total_cost:.6f}"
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
