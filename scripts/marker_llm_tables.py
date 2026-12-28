import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pypdfium2 as pdfium

from model_pricing import estimate_cost, load_pricing

PROMPT_VERSION = "marker-llm-tables-v1"
DEFAULT_ENDPOINT = "https://opencode.ai/zen/go/v1/chat/completions"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_SESSION = "document-parsing-to-markdown-playground/0.1"
REASONING_EFFORT = os.environ.get("MARKER_LLM_REASONING_EFFORT", "").strip() or None
REASONING_LABEL = REASONING_EFFORT or "default"
CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "marker-llm-tables"

TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
SEPARATOR_CELL_RE = re.compile(r"^\s*:?-{2,}:?\s*$")

SYSTEM_PROMPT = (
    "You verify OCR cells in a Markdown table against the PDF text layer. "
    "The user sends a JSON object with markdown_table, candidate_conflicts, "
    "pdf_page and pdf_text. "
    "candidate_conflicts lists cells where the Markdown table and the PDF "
    "text disagree. Each candidate has row, col, markdown and pdf values. "
    "Row is the zero-based index among table rows, counting the header and "
    "excluding the separator row. Col is the zero-based cell index. "
    "Use the row context and pdf_text to decide the correct cell value. "
    "Return JSON only with a fixes array. Each fix has row, col, value and "
    "reason. Only return a fix for a listed candidate cell and only when the "
    "PDF text clearly gives the correct value. Do not include pipes or line "
    "breaks in value. Return an empty fixes array when no fix is clear."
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


def _normalize_cell(text):
    text = re.sub(r"\[\^\d+\]", "", text or "")
    text = text.replace("\\_", "_")
    text = text.replace("*", "").replace("`", "")
    return re.sub(r"\s+", "", text.replace("\u00a0", " "))


def _parse_markdown_tables(lines):
    tables = []
    index = 0
    while index < len(lines):
        if not TABLE_LINE_RE.match(lines[index]):
            index += 1
            continue
        start = index
        while index < len(lines) and TABLE_LINE_RE.match(lines[index]):
            index += 1
        end = index - 1
        rows = []
        for line_index in range(start, end + 1):
            parts = lines[line_index].split("|")
            if len(parts) < 3:
                continue
            cells = parts[1:-1]
            separator = all(
                SEPARATOR_CELL_RE.match(cell) for cell in cells
            )
            rows.append(
                {
                    "line_index": line_index,
                    "cells": cells,
                    "values": [cell.strip() for cell in cells],
                    "separator": separator,
                }
            )
        content_rows = [
            row for row in rows if not row["separator"]
        ]
        if len(content_rows) >= 2:
            tables.append(
                {
                    "start_line": start,
                    "end_line": end,
                    "rows": content_rows,
                }
            )
    return tables


def _pdf_page_lines(pdf_path):
    pdf = pdfium.PdfDocument(str(pdf_path))
    pages = []
    for index in range(len(pdf)):
        raw = pdf[index].get_textpage().get_text_range()
        lines = []
        for line in re.split(r"[\r\n]+", raw):
            cleaned = re.sub(r"[ \t\u00a0]+", " ", line).strip()
            if cleaned:
                lines.append(cleaned)
        pages.append(lines)
    return pages


def _align_table(table, pages):
    rows = table["rows"]
    best_page = None
    best_alignment = None
    best_score = None
    for page_index, page_lines in enumerate(pages):
        aligned = {}
        exact_count = 0
        total_matches = 0
        for row_index, row in enumerate(rows):
            nonempty = [
                (column, value)
                for column, value in enumerate(row["values"])
                if value
            ]
            if len(nonempty) < 2:
                continue
            expected = [
                _normalize_cell(value) for _, value in nonempty
            ]
            required = max(2, len(nonempty) - 2)
            best_line = None
            for line in page_lines:
                tokens = line.split()
                if len(tokens) != len(nonempty):
                    continue
                normalized = [
                    _normalize_cell(token) for token in tokens
                ]
                matches = sum(
                    1
                    for left, right in zip(expected, normalized)
                    if left == right
                )
                if matches < required:
                    continue
                if best_line is None or matches > best_line[0]:
                    best_line = (matches, line, tokens)
            if best_line is None:
                continue
            matches, line, tokens = best_line
            mismatches = []
            for position, ((column, value), token) in enumerate(
                zip(nonempty, tokens)
            ):
                if expected[position] == _normalize_cell(token):
                    continue
                mismatches.append(
                    {
                        "row": row_index,
                        "col": column,
                        "markdown": value,
                        "pdf": token,
                        "line": line,
                    }
                )
            aligned[row_index] = mismatches
            total_matches += matches
            if not mismatches:
                exact_count += 1
        score = (len(aligned), exact_count, total_matches)
        if best_score is None or score > best_score:
            best_score = score
            best_page = page_index
            best_alignment = aligned
    if best_page is None or not best_alignment:
        return None
    if best_score[0] < 2:
        return None
    conflicts = []
    for row_index in sorted(best_alignment):
        conflicts.extend(best_alignment[row_index])
    return best_page, conflicts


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
    with urllib.request.urlopen(request, timeout=120) as response:
        body = json.loads(response.read().decode("utf-8"))

    content = body["choices"][0]["message"]["content"].strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    result = json.loads(content)
    if not isinstance(result, dict) or not isinstance(result.get("fixes"), list):
        raise ValueError("LLM response does not contain a fixes list")
    fixes = []
    for item in result["fixes"]:
        if not isinstance(item, dict):
            continue
        fixes.append(
            {
                "row": item.get("row"),
                "col": item.get("col"),
                "value": str(item.get("value", "")),
                "reason": str(item.get("reason", "")),
            }
        )
    return {"fixes": fixes}, _usage_summary(body.get("usage"))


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


def _apply_fixes(lines, table, fixes):
    accepted = []
    allowed = {(item["row"], item["col"]) for item in fixes["candidates"]}
    for item in fixes["response"]["fixes"]:
        row = item.get("row")
        col = item.get("col")
        if (
            not isinstance(row, int)
            or isinstance(row, bool)
            or not isinstance(col, int)
            or isinstance(col, bool)
        ):
            continue
        if (row, col) not in allowed:
            continue
        value = item.get("value", "").strip()
        if not value or len(value) > 200:
            continue
        if "\n" in value or "\r" in value or "|" in value:
            continue
        if row < 0 or row >= len(table["rows"]):
            continue
        row_info = table["rows"][row]
        values = row_info["values"]
        if col < 0 or col >= len(values):
            continue
        old_value = values[col]
        if value == old_value:
            continue
        line_index = row_info["line_index"]
        cells = lines[line_index].split("|")
        cell_index = col + 1
        if cell_index >= len(cells) - 1:
            continue
        cell = cells[cell_index]
        if old_value and old_value in cell:
            cells[cell_index] = cell.replace(old_value, value, 1)
        else:
            cells[cell_index] = f" {value} "
        lines[line_index] = "|".join(cells)
        row_info["cells"] = cells[1:-1]
        row_info["values"] = [cell.strip() for cell in row_info["cells"]]
        accepted.append(
            {
                "row": row,
                "col": col,
                "old": old_value,
                "new": value,
                "reason": item.get("reason", ""),
            }
        )
    return accepted


def resolve_table_fixes(markdown, input_path, output_dir=None):
    lines = markdown.splitlines()
    tables = _parse_markdown_tables(lines)
    if not tables:
        return markdown, None
    try:
        pages = _pdf_page_lines(input_path)
    except Exception as error:
        _progress(f"tables: PDF text layer unavailable: {error}")
        return markdown, None

    candidates = []
    for table_index, table in enumerate(tables, 1):
        alignment = _align_table(table, pages)
        if alignment is None:
            continue
        page_index, conflicts = alignment
        if not conflicts:
            continue
        table_text = "\n".join(
            lines[table["start_line"] : table["end_line"] + 1]
        )
        page_text = "\n".join(pages[page_index])[:6000]
        candidates.append(
            {
                "table_index": table_index,
                "table": table,
                "page": page_index + 1,
                "table_text": table_text,
                "pdf_text": page_text,
                "conflicts": conflicts,
            }
        )

    if not candidates:
        return markdown, None

    model = os.environ.get("MARKER_LLM_MODEL", DEFAULT_MODEL)
    endpoint = os.environ.get("MARKER_LLM_ENDPOINT", DEFAULT_ENDPOINT)
    pricing = load_pricing(
        endpoint,
        warn=lambda message: _progress(f"pricing unavailable: {message}"),
    )
    provider = pricing.provider if pricing is not None else None
    _progress(
        f"tables: model {model}, provider {provider or 'unknown'}, "
        f"reasoning {REASONING_LABEL}"
    )
    _progress(
        f"tables: {len(candidates)} table(s) with conflicting cell(s)"
    )

    calls_record = []
    applied = []
    total_tokens = 0
    total_cost = 0.0
    price_warned = False

    def price_for_call(called_at):
        nonlocal price_warned
        if pricing is None:
            return None
        price = pricing.price_at(model, called_at)
        if price is None and not price_warned:
            _progress(f"tables: no price found for model {model}")
            price_warned = True
        return price

    for candidate in candidates:
        table = candidate["table"]
        payload = {
            "markdown_table": candidate["table_text"],
            "candidate_conflicts": [
                {
                    "row": item["row"],
                    "col": item["col"],
                    "markdown": item["markdown"],
                    "pdf": item["pdf"],
                }
                for item in candidate["conflicts"]
            ],
            "pdf_page": candidate["page"],
            "pdf_text": candidate["pdf_text"],
        }
        started = time.perf_counter()

        def on_miss(candidate=candidate, count=len(candidate["conflicts"])):
            _progress(
                f"tables: table {candidate['table_index']} "
                f"(page {candidate['page']}): {count} conflict(s), "
                f"querying {model}..."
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
                f"tables: table {candidate['table_index']} failed: {error}"
            )
            continue

        elapsed = time.perf_counter() - started
        accepted = _apply_fixes(
            lines,
            table,
            {
                "candidates": candidate["conflicts"],
                "response": result,
            },
        )
        applied.extend(accepted)
        action = (
            f"fixed {len(accepted)} cell(s)"
            if accepted
            else "no fix"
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
        if cached:
            _progress(
                f"tables: table {candidate['table_index']} "
                f"(page {candidate['page']}): cache hit, {action} "
                f"({elapsed:.2f}s, no API tokens)"
            )
        else:
            tokens_text = f", {tokens}" if tokens else ""
            _progress(
                f"tables: table {candidate['table_index']} "
                f"(page {candidate['page']}): {action} "
                f"({elapsed:.2f}s{tokens_text}{cost_text})"
            )
        calls_record.append(
            {
                "cache_key": cache_key,
                "cached": cached,
                "duration_ms": round(elapsed * 1000),
                "table_index": candidate["table_index"],
                "page": candidate["page"],
                "conflicts": candidate["conflicts"],
                "fixes": accepted,
                "reason": result.get("reason", "")
                if isinstance(result, dict)
                else "",
                "usage": usage,
                "estimated_cost_usd": estimated_cost if not cached else 0.0,
                "pricing": pricing_info if not cached else None,
            }
        )

    work = "\n".join(lines)
    if markdown.endswith("\n"):
        work += "\n"
    report = {
        "endpoint": endpoint,
        "model": model,
        "provider": provider,
        "reasoning_effort": REASONING_LABEL,
        "prompt_version": PROMPT_VERSION,
        "calls": calls_record,
        "fixes": applied,
        "estimated_cost_usd": round(total_cost, 6),
    }
    api_calls = sum(1 for call in calls_record if not call["cached"])
    cache_hits = sum(1 for call in calls_record if call["cached"])
    summary = (
        f"tables: done: {len(applied)} cell(s) fixed, "
        f"{api_calls} API call(s), {cache_hits} cache hit(s)"
    )
    if total_tokens:
        summary += f", {total_tokens} API tokens"
    if total_cost:
        summary += f", ~${total_cost:.6f}"
    _progress(summary)
    return work, report
