"""Transcribe PDF pages with a vision model and check the words.

PDFium does not accept several threads. The main thread reads the PDF and draws
the page images. Worker threads only send HTTP requests.
"""

import base64
import hashlib
import http.client
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium

from model_pricing import estimate_cost
from page_join import body_margins, text_lines
from page_links import linked_notes
from page_prompt import (
    PROMPT_VERSION,
    RETRY_PREFIX,
    STRUCTURE_PREFIX,
    SYSTEM_PROMPT,
    USER_PREFIX,
)
from page_structure import note_lines, raised_numbers, structure_problems
from page_text import (
    furniture_keys,
    is_scanned,
    join_line_hyphens,
    page_differences,
    page_text,
    suspect_differences,
    vocabulary,
)

ENDPOINT = "https://opencode.ai/inference/go/openai/v1/chat/completions"
MODEL = "hy4-flash"
PROVIDER = "opencode-go"
DPI = 150
MAX_TOKENS = 6000
LONG_MAX_TOKENS = 12000
WORKERS = 5
MAX_CENTS = 25
MAX_IMAGES = 10
# One call, then three retries after 3, 6 and 9 seconds.
RETRY_WAITS = (3, 6, 9)
REQUEST_TIMEOUT = 180
USER_AGENT = "document-parsing-to-markdown-playground/0.1"

_KIND_RE = re.compile(r"^<!--\s*page:\s*([A-Za-z-]+)\s*-->\s*$")
_CODE_FENCE_RE = re.compile(r"^```[^\n]*\n(.*?)\n?```\s*$", re.S)


class FatalHTTPError(RuntimeError):
    """An error that stops the whole run."""


@dataclass
class PreparedBook:
    """The book data that every page of the book needs."""

    path: Path
    pdf: pdfium.PdfDocument
    raw_pages: list
    furniture: set
    counts: object
    scanned: bool
    lines: list
    margins: tuple
    links: list

    @property
    def name(self):
        return self.path.name

    @property
    def session_id(self):
        digest = hashlib.sha256(self.path.name.encode("utf-8")).hexdigest()
        return digest[:12]

    def close(self):
        self.pdf.close()


class Budget:
    """Track the spend of one run, in US dollars of usage."""

    def __init__(self, max_cents=MAX_CENTS):
        self.max_cents = float(max_cents)
        self.spent_usd = 0.0
        self.calls = 0

    @property
    def spent_cents(self):
        return self.spent_usd * 100

    def add(self, cost_usd, calls):
        self.spent_usd += cost_usd or 0.0
        self.calls += calls

    def exhausted(self):
        return self.spent_cents >= self.max_cents


def prepare_book(pdf_path):
    """Read the text, the running headers and the vocabulary of a PDF."""
    pdf_path = Path(pdf_path)
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        raw_pages = []
        book_lines = []
        for index in range(len(pdf)):
            page = pdf[index]
            try:
                raw_pages.append(page_text(page))
                book_lines.append(text_lines(page))
            finally:
                page.close()
        return PreparedBook(
            path=pdf_path,
            pdf=pdf,
            raw_pages=raw_pages,
            furniture=furniture_keys(raw_pages),
            counts=vocabulary(raw_pages),
            scanned=is_scanned(pdf),
            lines=book_lines,
            margins=body_margins(book_lines),
            links=linked_notes(pdf),
        )
    except Exception:
        pdf.close()
        raise


def render_page_data_url(pdf, page_number, dpi=DPI):
    """Draw one page in gray and return a PNG data URL. Main thread only."""
    page = pdf[page_number - 1]
    try:
        bitmap = page.render(scale=dpi / 72)
        try:
            image = bitmap.to_pil().convert("L")
        finally:
            bitmap.close()
    finally:
        page.close()
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    image.close()
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return "data:image/png;base64," + encoded


def strip_code_fence(text):
    """Remove the code fence when the model wrapped its whole answer in one."""
    text = text.strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1)
    return text


def parse_reply(content):
    """Return the page kind and the Markdown of the model answer."""
    text = strip_code_fence(content or "")
    lines = text.splitlines()
    kind = "body"
    if lines:
        match = _KIND_RE.match(lines[0].strip())
        if match:
            kind = match.group(1).lower()
            lines = lines[1:]
            while lines and not lines[0].strip():
                lines.pop(0)
    markdown = "\n".join(lines).strip()
    return kind, markdown


def _add_usage(total, usage):
    if not isinstance(usage, dict):
        return total
    for key, value in usage.items():
        if isinstance(value, dict):
            current = total.get(key)
            total[key] = _add_usage(current if isinstance(current, dict) else {}, value)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            total[key] = total.get(key, 0) + value
        elif key not in total:
            total[key] = value
    return total


def token_counts(usage):
    """Return (input, output, cached) tokens of a usage object."""
    if not isinstance(usage, dict):
        return 0, 0, 0
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if isinstance(prompt, (int, float)) and isinstance(completion, (int, float)):
        details = usage.get("prompt_tokens_details")
        cached = details.get("cached_tokens") or 0 if isinstance(details, dict) else 0
        return prompt, completion, cached
    opencode = usage.get("opencode")
    tokens = opencode.get("tokens") if isinstance(opencode, dict) else None
    if isinstance(tokens, dict):
        return (
            tokens.get("input") or 0,
            tokens.get("output") or 0,
            tokens.get("cache_read") or 0,
        )
    return 0, 0, 0


def _post_once(endpoint, headers, payload):
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _post_chat(endpoint, headers, payload):
    """Send one chat request and retry the errors that can pass."""
    waits = (0, *RETRY_WAITS)
    last_error = None
    for index, wait in enumerate(waits):
        if wait:
            time.sleep(wait)
        try:
            return _post_once(endpoint, headers, payload)
        except urllib.error.HTTPError as error:
            code = error.code
            try:
                detail = error.read().decode("utf-8", "replace")[:300]
            except Exception:
                detail = ""
            last_error = f"HTTP {code}"
            if code in (401, 403):
                raise FatalHTTPError(f"{last_error} from {endpoint}: {detail}") from error
            if code != 429 and not 500 <= code < 600:
                raise FatalHTTPError(f"{last_error} from {endpoint}: {detail}") from error
            if index == len(waits) - 1:
                raise FatalHTTPError(
                    f"{last_error} from {endpoint} after {len(waits)} tries: {detail}"
                ) from error
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            OSError,
            http.client.HTTPException,
        ) as error:
            last_error = str(error)
            if index == len(waits) - 1:
                raise FatalHTTPError(
                    f"network error after {len(waits)} tries: {error}"
                ) from error
    raise FatalHTTPError(last_error or "request failed")


def _call_model(text, png_data_url, *, model, endpoint, headers, price, max_tokens):
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": text},
                    {"type": "image_url", "image_url": {"url": png_data_url}},
                ],
            },
        ],
        "temperature": 0,
        "reasoning_effort": "none",
        "max_tokens": max_tokens,
    }
    started = time.perf_counter()
    body = _post_chat(endpoint, headers, payload)
    elapsed = time.perf_counter() - started
    choice = body["choices"][0]
    content = choice["message"].get("content") or ""
    finish_reason = choice.get("finish_reason")
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    cost = estimate_cost(price, usage) or 0.0
    return content, finish_reason, usage, cost, elapsed


def _transcribe_page(
    *,
    page,
    raw,
    furniture,
    counts,
    scanned,
    lines,
    notes_area,
    raised,
    margin,
    links,
    png_data_url,
    model,
    endpoint,
    headers,
    price,
    provider,
    prompt_version,
    dpi,
):
    """Transcribe one page and return (page JSON object, run statistics)."""
    base_text = USER_PREFIX + join_line_hyphens(raw)
    total_usage = {}
    total_cost = 0.0
    total_seconds = 0.0
    api_calls = 0

    def call(text, max_tokens):
        nonlocal api_calls, total_cost, total_seconds
        content, finish_reason, usage, cost, elapsed = _call_model(
            text,
            png_data_url,
            model=model,
            endpoint=endpoint,
            headers=headers,
            price=price,
            max_tokens=max_tokens,
        )
        api_calls += 1
        total_seconds += elapsed
        total_cost += cost
        _add_usage(total_usage, usage)
        return content, finish_reason

    def attempt(text):
        content, finish_reason = call(text, MAX_TOKENS)
        if finish_reason == "length":
            content, finish_reason = call(text, LONG_MAX_TOKENS)
        kind, markdown = parse_reply(content)
        return kind, markdown, finish_reason

    def structure_of(page_kind, page_markdown):
        return structure_problems(
            page_markdown,
            page_kind,
            lines,
            notes_area,
            raised,
            margin,
            links,
            page,
        )

    kind, markdown, finish_reason = attempt(base_text)
    differences = page_differences(raw, markdown, furniture)
    suspects = suspect_differences(differences, markdown, counts, scanned)
    structure = structure_of(kind, markdown)
    first_structure = list(structure)
    first_suspects = len(suspects)
    attempts = 1
    if suspects or structure:
        retry_text = base_text
        if suspects:
            lines_of_suspects = [
                f'- after "{item["before"]}": the text layer has "{item["pdf"]}", '
                f'the transcription has "{item["markdown"]}"'
                for item in suspects
            ]
            retry_text += RETRY_PREFIX + "\n".join(lines_of_suspects)
        if structure:
            retry_text += STRUCTURE_PREFIX + "\n".join(
                f"- {problem}" for problem in structure
            )
        retry_kind, retry_markdown, retry_finish = attempt(retry_text)
        retry_differences = page_differences(raw, retry_markdown, furniture)
        retry_suspects = suspect_differences(
            retry_differences, retry_markdown, counts, scanned
        )
        retry_structure = structure_of(retry_kind, retry_markdown)
        attempts = 2
        first_total = len(suspects) + len(structure)
        retry_total = len(retry_suspects) + len(retry_structure)
        if len(retry_suspects) <= len(suspects) and retry_total < first_total:
            kind, markdown, finish_reason = retry_kind, retry_markdown, retry_finish
            differences, suspects = retry_differences, retry_suspects
            structure = retry_structure
    if finish_reason == "length":
        suspects = list(suspects) + [
            {"kind": "truncated", "pdf": "", "markdown": "", "before": ""}
        ]
    result = {
        "page": page,
        "prompt_version": prompt_version,
        "model": model,
        "provider": provider,
        "dpi": dpi,
        "scanned": scanned,
        "kind": kind,
        "markdown": markdown,
        "attempts": attempts,
        "differences": differences,
        "suspects": suspects,
        "structure": structure,
        "first_structure": first_structure,
        "finish_reason": finish_reason,
        "usage": total_usage,
        "cost_usd": round(total_cost, 6),
        "seconds": round(total_seconds, 2),
    }
    stats = {"api_calls": api_calls, "first_suspects": first_suspects}
    return result, stats


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def _read_existing(path, model, prompt_version, dpi):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if (
        data.get("prompt_version") == prompt_version
        and data.get("model") == model
        and data.get("dpi") == dpi
    ):
        return data
    return None


def transcribe_book(
    book,
    page_numbers,
    path_for_page,
    *,
    model,
    endpoint,
    price,
    provider,
    budget,
    label=None,
    prompt_version=PROMPT_VERSION,
    dpi=DPI,
    workers=WORKERS,
    force=False,
    api_key=None,
    log=print,
):
    """Transcribe the pages of one prepared book.

    path_for_page(page_number) gives the output JSON path. The PDF is read and
    drawn only in this thread. The HTTP calls run in a small thread pool.
    """
    label = label or book.name
    if api_key is None:
        api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is missing; run this task through fnox exec")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    if "opencode.ai" in endpoint:
        headers["x-opencode-session"] = book.session_id

    unique_pages = list(dict.fromkeys(page_numbers))
    completed = set()
    todo = []
    summary = {
        "transcribed": 0,
        "skipped": 0,
        "missing": [],
        "cost_usd": 0.0,
        "api_calls": 0,
        "first_suspect_pages": 0,
        "suspect_pages": 0,
        "kind_counts": {},
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_tokens": 0,
        "error": None,
    }
    for page_number in unique_pages:
        if not 1 <= page_number <= len(book.pdf):
            raise ValueError(
                f"page {page_number} is outside {book.name} ({len(book.pdf)} pages)"
            )
        path = path_for_page(page_number)
        if not force and _read_existing(path, model, prompt_version, dpi) is not None:
            completed.add(page_number)
            summary["skipped"] += 1
            continue
        todo.append((page_number, path))

    pending = {}
    stop = False
    budget_logged = False
    executor = ThreadPoolExecutor(max_workers=workers)
    try:
        index = 0
        while True:
            while (
                index < len(todo)
                and len(pending) < MAX_IMAGES
                and not stop
                and not budget.exhausted()
            ):
                page_number, path = todo[index]
                index += 1
                png_data_url = render_page_data_url(book.pdf, page_number, dpi)
                page = book.pdf[page_number - 1]
                try:
                    notes_area = note_lines(page)
                    raised = [] if book.scanned else raised_numbers(page)
                finally:
                    page.close()
                future = executor.submit(
                    _transcribe_page,
                    page=page_number,
                    raw=book.raw_pages[page_number - 1],
                    furniture=book.furniture,
                    counts=book.counts,
                    scanned=book.scanned,
                    lines=book.lines[page_number - 1],
                    notes_area=notes_area,
                    raised=raised,
                    margin=book.margins[(page_number - 1) % 2],
                    links=book.links,
                    png_data_url=png_data_url,
                    model=model,
                    endpoint=endpoint,
                    headers=headers,
                    price=price,
                    provider=provider,
                    prompt_version=prompt_version,
                    dpi=dpi,
                )
                pending[future] = (page_number, path)
            if budget.exhausted() and index < len(todo) and not budget_logged:
                budget_logged = True
                log(
                    f"[page-llm] budget reached: {budget.spent_cents:.2f} cents "
                    f"of {budget.max_cents:g} cents"
                )
            if not pending:
                break
            finished, _ = wait(list(pending), return_when=FIRST_COMPLETED)
            for future in finished:
                page_number, path = pending.pop(future)
                try:
                    result, stats = future.result()
                except Exception as error:
                    if summary["error"] is None:
                        summary["error"] = str(error)
                    stop = True
                    log(f"[page-llm] {label} page {page_number}: error: {error}")
                    continue
                _write_json(path, result)
                completed.add(page_number)
                budget.add(result["cost_usd"], stats["api_calls"])
                summary["transcribed"] += 1
                summary["cost_usd"] += result["cost_usd"]
                summary["api_calls"] += stats["api_calls"]
                if stats["first_suspects"]:
                    summary["first_suspect_pages"] += 1
                if result["suspects"]:
                    summary["suspect_pages"] += 1
                kind = result["kind"]
                summary["kind_counts"][kind] = summary["kind_counts"].get(kind, 0) + 1
                input_tokens, output_tokens, cached_tokens = token_counts(
                    result["usage"]
                )
                summary["input_tokens"] += input_tokens
                summary["output_tokens"] += output_tokens
                summary["cached_tokens"] += cached_tokens
                log(
                    f"[page-llm] {label} page {page_number}: kind={kind}, "
                    f"attempts={result['attempts']}, "
                    f"suspects={len(result['suspects'])}, "
                    f"cost=${result['cost_usd']:.6f}, {result['seconds']:.1f}s"
                )
            if summary["error"] is not None:
                stop = True
                for future in list(pending):
                    if future.cancel():
                        pending.pop(future)
    finally:
        executor.shutdown(wait=True, cancel_futures=True)

    summary["missing"] = [
        page_number for page_number in unique_pages if page_number not in completed
    ]
    if summary["missing"]:
        log(f"[page-llm] missing pages for {label}:")
        for page_number in summary["missing"]:
            log(f"[page-llm]   page {page_number} -> {path_for_page(page_number)}")
    return summary
