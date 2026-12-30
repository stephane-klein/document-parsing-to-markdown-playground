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

from footnote_normalizer import (
    _extract_paragraph_containing,
    _strip_note_number,
    normalize_text,
)
from model_pricing import estimate_cost, load_pricing

PROMPT_VERSION = "marker-llm-footnotes-v2"
DEFAULT_ENDPOINT = "https://opencode.ai/zen/go/v1/chat/completions"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_SESSION = "document-parsing-to-markdown-playground/0.1"
REASONING_EFFORT = os.environ.get("MARKER_LLM_REASONING_EFFORT", "").strip() or None
REASONING_LABEL = REASONING_EFFORT or "default"
CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "marker-llm-footnotes"

NOTE_START_RE = re.compile(r"^\s*(?:\d+|[lI])[.)]\s+")
CALLOUT_RE = re.compile(r"^\s*\[\^[^\]]+\]:")

SYSTEM_PROMPT = (
    "You locate missing footnote calls in a converted Markdown book. "
    "The user sends a JSON object with notes and blocks. "
    "Each note is a footnote definition left in the body because its call was "
    "not found. It has an id, a number, its text and its page. "
    "Each block is a body text block around the note. It has an integer id, "
    "a type and its text. "
    "Find the exact footnote location in one of the provided blocks. "
    "A footnote call is a small number attached to a word or punctuation, "
    "like 'ailleurs1,' or 'membres1,'. "
    "OCR sometimes reads the call 1 as l, I or an apostrophe (', ’), and "
    "sometimes drops the call entirely. "
    "When a block contains the call, set missing_call to false. "
    "Return quote as an exact excerpt from the block text that occurs once and "
    "contains the call. Return call as the exact call text in the block, for "
    "example '1', '2', 'l' or \"'\". "
    "Do not select ordinary numbers such as years, list numbers or already "
    "converted footnote markers. "
    "When no block contains any call character for the note, set missing_call "
    "to true. Return quote as a short exact unique excerpt ending at the word "
    "where the call belongs. Leave the following punctuation out of quote when "
    "possible. Return call as the note number. "
    "Choose only from the provided blocks. "
    "Return JSON only with a matches array. Each match has note_id, block_id, "
    "missing_call, quote, call and reason. "
    "Return an empty matches array for a note when no call location is clear. "
    "Do not guess."
)


def _progress(message):
    print(f"[marker-llm] {message}", file=sys.stderr, flush=True)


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


def _normalize_note_number(number):
    text = str(number or "").strip()
    if text in ("l", "I", "|", "'", "’", "‘", "`"):
        return "1"
    return text


def _clean_block_text(raw):
    text = html.unescape(raw or "")
    return text.strip()


def _block_type(text):
    stripped = text.lstrip()
    if stripped.startswith("#"):
        return "heading"
    if stripped.startswith(">"):
        return "quote"
    if re.fullmatch(r"[-*_]{3,}", stripped):
        return "separator"
    if stripped.startswith("!["):
        return "image"
    return "paragraph"


def _split_blocks(markdown):
    blocks = []
    position = 0
    for match in re.finditer(r"\n[ \t]*\n+", markdown):
        chunk = markdown[position : match.start()]
        if chunk.strip():
            leading = len(chunk) - len(chunk.lstrip())
            text = chunk.strip()
            blocks.append(
                {
                    "start": position + leading,
                    "end": position + leading + len(text),
                    "text": text,
                }
            )
        position = match.end()
    if markdown[position:].strip():
        chunk = markdown[position:]
        leading = len(chunk) - len(chunk.lstrip())
        text = chunk.strip()
        blocks.append(
            {
                "start": position + leading,
                "end": position + leading + len(text),
                "text": text,
            }
        )
    for block in blocks:
        block["type"] = _block_type(block["text"])
        block["is_note"] = bool(NOTE_START_RE.match(block["text"])) or bool(
            CALLOUT_RE.match(block["text"])
        )
    return blocks


def _block_for_span(blocks, start, end):
    for index, block in enumerate(blocks):
        if start < block["end"] and end > block["start"]:
            return index
    return None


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
    with urllib.request.urlopen(request, timeout=90) as response:
        body = json.loads(response.read().decode("utf-8"))

    content = body["choices"][0]["message"]["content"].strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    result = json.loads(content)
    if not isinstance(result, dict) or not isinstance(result.get("matches"), list):
        raise ValueError("LLM response does not contain a matches list")
    matches = []
    for item in result["matches"]:
        if not isinstance(item, dict):
            continue
        matches.append(
            {
                "note_id": str(item.get("note_id", "")),
                "block_id": item.get("block_id"),
                "missing_call": bool(item.get("missing_call", False)),
                "quote": str(item.get("quote", "")),
                "call": str(item.get("call", "")),
                "reason": str(item.get("reason", "")),
            }
        )
    return {"matches": matches}, _usage_summary(body.get("usage"))


def _resolve(payload, model, endpoint, on_miss=None, price_for_call=None):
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
        return (
            cached["response"],
            cache_key,
            True,
            cached.get("usage", {}),
            cached.get("estimated_cost_usd"),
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
    return result, cache_key, False, usage, estimated_cost, pricing_info


OCR_ONE_CALLS = ("'", "’", "‘", "`")


def _validated_match(match, block, expected_number):
    call = (match.get("call") or "").strip()
    missing_call = bool(match.get("missing_call"))
    quote = match.get("quote") or ""

    if missing_call:
        quote = quote.rstrip()
        if not quote or len(quote) > 350:
            return None
        if block["text"].count(quote) != 1:
            return None
        if call and _normalize_note_number(call) != expected_number:
            return None
        if "[^" in quote:
            return None
        local_start = block["text"].find(quote)
        local_end = local_start + len(quote)
        last_char = quote[-1]
        next_char = (
            block["text"][local_end]
            if local_end < len(block["text"])
            else ""
        )
        if last_char.isspace() or last_char in "([«-/":
            return None
        if next_char and next_char.isalnum():
            return None
        surrounding = block["text"][max(0, local_end - 2) : local_end + 2]
        if "[^" in surrounding:
            return None
        absolute_start = block["start"] + local_end
        return absolute_start, absolute_start, quote, call, True

    if _normalize_note_number(call) != expected_number:
        return None
    if not quote or block["text"].count(quote) != 1:
        return None
    if quote.count(call) != 1:
        return None
    local_call = quote.find(call)
    before = quote[local_call - 1] if local_call > 0 else ""
    after_index = local_call + len(call)
    after = quote[after_index] if after_index < len(quote) else ""
    if before.isdigit() or after.isdigit():
        return None
    if call in OCR_ONE_CALLS:
        if not before.isalpha():
            return None
        if after and (after.isalnum() or after in OCR_ONE_CALLS):
            return None
        if after and not (after.isspace() or after in ".,;:!?)»…"):
            return None
    block_offset = block["start"] + block["text"].find(quote)
    absolute_start = block_offset + local_call
    absolute_end = absolute_start + len(call)
    surrounding = block["text"][max(0, local_call - 2) : after_index + 1]
    if "[^" in surrounding:
        return None
    return absolute_start, absolute_end, quote, call, False


def resolve_unmatched_notes(markdown, report, input_path, output_dir):
    notes = report.get("unmatched_notes") or []
    if not notes:
        return markdown, report, None

    blocks = _split_blocks(markdown)
    note_candidates = []
    used_paragraph_spans = []
    for note_index, note in enumerate(notes):
        number = _normalize_note_number(note.get("number"))
        note_text = note.get("text") or ""
        if not note_text:
            continue
        extracted = _extract_paragraph_containing(
            markdown,
            normalize_text(note_text),
            used_spans=used_paragraph_spans,
        )
        if extracted is None:
            continue
        note_start, note_end, _paragraph = extracted
        used_paragraph_spans.append((note_start, note_end))
        block_index = _block_for_span(blocks, note_start, note_end)
        if block_index is None or not blocks[block_index]["is_note"]:
            continue
        note_candidates.append(
            {
                "note_index": note_index,
                "note_id": f"note-{note_index}",
                "number": number,
                "page": note.get("page"),
                "text": note.get("text") or "",
                "continuations": list(note.get("continuations") or []),
                "block_index": block_index,
                "paragraph_span": (note_start, note_end),
            }
        )

    if not note_candidates:
        return markdown, report, None

    model = os.environ.get("MARKER_LLM_MODEL", DEFAULT_MODEL)
    endpoint = os.environ.get("MARKER_LLM_ENDPOINT", DEFAULT_ENDPOINT)
    pricing = load_pricing(
        endpoint,
        warn=lambda message: _progress(f"pricing unavailable: {message}"),
    )
    provider = pricing.provider if pricing is not None else None
    _progress(
        f"footnotes: model {model}, provider {provider or 'unknown'}, "
        f"reasoning {REASONING_LABEL}"
    )
    _progress(f"footnotes: {len(note_candidates)} note candidate(s) found")

    calls_record = []
    accepted = []
    resolved_note_indices = set()
    total_tokens = 0
    total_cost = 0.0
    price_warned = False

    def price_for_call(called_at):
        nonlocal price_warned
        if pricing is None:
            return None
        price = pricing.price_at(model, called_at)
        if price is None and not price_warned:
            _progress(f"footnotes: no price found for model {model}")
            price_warned = True
        return price

    rounds = ((1, 8, 3), (2, 20, 5))
    global_group_no = 0
    for round_no, window_before, window_after in rounds:
        remaining = [
            candidate
            for candidate in note_candidates
            if candidate["note_index"] not in resolved_note_indices
        ]
        if not remaining:
            break

        groups = []
        for candidate in sorted(
            remaining, key=lambda item: item["block_index"]
        ):
            block_index = candidate["block_index"]
            window_start = max(0, block_index - window_before)
            window_end = min(len(blocks), block_index + window_after)
            if groups and window_start <= groups[-1]["window_end"]:
                group = groups[-1]
                group["window_end"] = max(group["window_end"], window_end)
                group["notes"].append(candidate)
            else:
                groups.append(
                    {
                        "window_start": window_start,
                        "window_end": window_end,
                        "notes": [candidate],
                    }
                )

        _progress(
            f"footnotes: pass {round_no}: {len(groups)} group(s), "
            f"window -{window_before}/+{window_after}"
        )
        for round_group_no, group in enumerate(groups, 1):
            global_group_no += 1
            group_notes = {note["note_id"]: note for note in group["notes"]}
            window_blocks = []
            block_models = {}
            for block_index in range(group["window_start"], group["window_end"]):
                block = blocks[block_index]
                if block["is_note"] or not block["text"]:
                    continue
                block_models[block_index] = block
                window_blocks.append(
                    {
                        "id": block_index,
                        "type": block["type"],
                        "text": block["text"][:4000],
                    }
                )
            if not window_blocks:
                continue
            payload = {
                "notes": [
                    {
                        "id": note["note_id"],
                        "number": note["number"],
                        "page": note["page"],
                        "text": note["text"][:1500],
                    }
                    for note in group["notes"]
                ],
                "blocks": window_blocks,
            }
            pages = sorted(
                {
                    str(note.get("page"))
                    for note in group["notes"]
                    if note.get("page") is not None
                }
            )
            page_label = ",".join(pages) if pages else "unknown"
            started = time.perf_counter()

            def on_miss(
                round_no=round_no,
                group_no=round_group_no,
                groups_total=len(groups),
                pages=page_label,
                count=len(window_blocks),
            ):
                _progress(
                    f"footnotes: pass {round_no} group {group_no}/{groups_total} "
                    f"(page {pages}): {count} block(s), querying {model}..."
                )

            try:
                (
                    result,
                    cache_key,
                    cached,
                    usage,
                    estimated_cost,
                    pricing_info,
                ) = _resolve(
                    payload,
                    model,
                    endpoint,
                    on_miss=on_miss,
                    price_for_call=price_for_call,
                )
            except Exception as error:
                _progress(
                    f"footnotes: pass {round_no} group {round_group_no}/"
                    f"{len(groups)} failed: {error}"
                )
                continue

            elapsed = time.perf_counter() - started
            group_matches = 0
            for match in result["matches"]:
                note_id = match["note_id"]
                note = group_notes.get(note_id)
                if note is None or note["note_index"] in resolved_note_indices:
                    continue
                try:
                    block_id = int(match["block_id"])
                except (TypeError, ValueError):
                    continue
                block = block_models.get(block_id)
                if block is None:
                    continue
                validated = _validated_match(match, block, note["number"])
                if validated is None:
                    continue
                (
                    absolute_start,
                    absolute_end,
                    quote,
                    call,
                    missing_call,
                ) = validated
                if any(
                    not (absolute_end <= item["start"] or absolute_start >= item["end"])
                    for item in accepted
                ):
                    continue
                if missing_call and any(
                    item["start"] == absolute_start
                    and item["end"] == absolute_end
                    for item in accepted
                ):
                    continue
                parsed = {
                    "note_id": note_id,
                    "note_index": note["note_index"],
                    "note": note,
                    "block_id": block_id,
                    "quote": quote,
                    "call": call,
                    "missing_call": missing_call,
                    "start": absolute_start,
                    "end": absolute_end,
                    "reason": match["reason"],
                }
                accepted.append(parsed)
                resolved_note_indices.add(note["note_index"])
                group_matches += 1

            action = (
                f"resolved {group_matches} note(s)"
                if group_matches
                else "no match"
            )
            tokens = _format_tokens(usage)
            cost_text = ""
            if not cached:
                total_tokens += usage.get("total_tokens") or 0
                cost = estimated_cost
                if cost is None and isinstance(usage.get("cost"), (int, float)):
                    cost = usage["cost"]
                if isinstance(cost, (int, float)):
                    total_cost += cost
                    cost_text = f", ~${cost:.6f}"
            label = (
                f"pass {round_no} group {round_group_no}/{len(groups)} "
                f"(page {page_label})"
            )
            if cached:
                _progress(
                    f"footnotes: {label}: cache hit, {action} "
                    f"({elapsed:.2f}s, no API tokens)"
                )
            else:
                tokens_text = f", {tokens}" if tokens else ""
                _progress(
                    f"footnotes: {label}: {action} "
                    f"({elapsed:.2f}s{tokens_text}{cost_text})"
                )
            calls_record.append(
                {
                    "cache_key": cache_key,
                    "cached": cached,
                    "duration_ms": round(elapsed * 1000),
                    "pass": round_no,
                    "group": global_group_no,
                    "pages": pages,
                    "note_ids": list(group_notes),
                    "block_ids": [item["id"] for item in window_blocks],
                    "matches": [
                        {
                            "note_id": item["note_id"],
                            "note_index": item["note_index"],
                            "block_id": item["block_id"],
                            "missing_call": item["missing_call"],
                            "quote": item["quote"],
                            "call": item["call"],
                            "reason": item["reason"],
                        }
                        for item in accepted
                        if item["note"] in group["notes"]
                    ],
                    "reason": result.get("reason", "")
                    if isinstance(result, dict)
                    else "",
                    "usage": usage,
                    "estimated_cost_usd": estimated_cost if not cached else 0.0,
                    "pricing": pricing_info if not cached else None,
                }
            )

    if not accepted:
        llm_report = {
            "endpoint": endpoint,
            "model": model,
            "provider": provider,
            "reasoning_effort": REASONING_LABEL,
            "prompt_version": PROMPT_VERSION,
            "calls": calls_record,
            "resolved": [],
            "estimated_cost_usd": round(total_cost, 6),
        }
        return markdown, report, llm_report

    existing_ids = [
        int(item["id"])
        for item in report.get("converted", [])
        if str(item.get("id", "")).isdigit()
    ]
    next_id = max(existing_ids) + 1 if existing_ids else 1
    accepted.sort(key=lambda item: (item["note"]["block_index"], item["start"]))
    replacements = []
    definitions = []
    new_converted = []
    for item in accepted:
        note_id = str(next_id)
        next_id += 1
        replacements.append((item["start"], item["end"], f"[^{note_id}]"))
        note = item["note"]
        content = _strip_note_number(item["note"]["text"], note["number"])
        continuations = [
            part.strip()
            for part in note.get("continuations") or []
            if part and part.strip()
        ]
        if continuations:
            content = f"{content.strip()} {' '.join(continuations)}"
        definitions.append(f"[^{note_id}]: {content.strip()}")
        new_converted.append(
            {
                "id": note_id,
                "number": note["number"],
                "page": note.get("page"),
            }
        )

    seen_paragraphs = []
    for item in accepted:
        note = item["note"]
        span_start, span_end = note["paragraph_span"]
        if any(
            not (span_end <= used_start or span_start >= used_end)
            for used_start, used_end in seen_paragraphs
        ):
            continue
        seen_paragraphs.append((span_start, span_end))
        replacements.append((span_start, span_end, ""))

    work = markdown
    for start, end, replacement in sorted(
        replacements, key=lambda item: item[0], reverse=True
    ):
        work = work[:start] + replacement + work[end:]
    work = work.rstrip() + "\n\n" + "\n\n".join(definitions) + "\n"
    work = re.sub(r"\n{3,}", "\n\n", work)

    report["converted"].extend(new_converted)
    matched_indices = {item["note_index"] for item in accepted}
    report["unmatched_notes"] = [
        note
        for index, note in enumerate(report.get("unmatched_notes") or [])
        if index not in matched_indices
    ]
    llm_report = {
        "endpoint": endpoint,
        "model": model,
        "provider": provider,
        "reasoning_effort": REASONING_LABEL,
        "prompt_version": PROMPT_VERSION,
        "calls": calls_record,
        "resolved": [
            {
                "id": new_item["id"],
                "number": new_item["number"],
                "page": new_item["page"],
                "block_id": item["block_id"],
                "missing_call": item["missing_call"],
                "quote": item["quote"],
                "call": item["call"],
                "reason": item["reason"],
            }
            for new_item, item in zip(new_converted, accepted)
        ],
        "estimated_cost_usd": round(total_cost, 6),
    }
    api_calls = sum(1 for call in calls_record if not call["cached"])
    cache_hits = sum(1 for call in calls_record if call["cached"])
    summary = (
        f"footnotes: done: {len(accepted)} resolved, "
        f"{len(report['unmatched_notes'])} still unmatched, "
        f"{api_calls} API call(s), {cache_hits} cache hit(s)"
    )
    if total_tokens:
        summary += f", {total_tokens} API tokens"
    if total_cost:
        summary += f", ~${total_cost:.6f}"
    _progress(summary)
    return work, report, llm_report


def resolve_unmatched_notes_file(markdown_path, report, input_path, output_dir):
    markdown = markdown_path.read_text(encoding="utf-8")
    updated, report, llm_report = resolve_unmatched_notes(
        markdown, report, input_path, output_dir
    )
    if updated != markdown:
        markdown_path.write_text(updated, encoding="utf-8")
    if llm_report is not None and output_dir is not None:
        output_root = Path(output_dir) / Path(input_path).stem
        if output_root.is_dir():
            record_path = output_root / f"{Path(input_path).stem}_llm_footnotes.json"
            record_path.write_text(
                json.dumps(llm_report, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    return report
