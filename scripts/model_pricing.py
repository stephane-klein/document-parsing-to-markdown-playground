#!/usr/bin/env python3
"""Estimate LLM call costs from public model price catalogs.

The pricing logic follows youtube-to-markdown src/pricing.js.
"""

import argparse
import json
import os
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

MODELS_DEV_URL = "https://models.dev/api.json"
LITELLM_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/"
    "model_prices_and_context_window.json"
)

CACHE_TTL_SECONDS = 24 * 60 * 60
FETCH_TIMEOUT_SECONDS = 8
CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "pricing"
USER_AGENT = (
    "Mozilla/5.0 (compatible; "
    "document-parsing-to-markdown-playground/0.1)"
)

CATALOGS = (
    ("models-dev.json", MODELS_DEV_URL),
    ("litellm.json", LITELLM_URL),
)

# models.dev lists the current OpenCode URLs. Older clients still call the
# /zen/ paths, so map both forms to the catalog provider id.
OPENCODE_PROVIDER_ALIASES = (
    ("/zen/go/", "opencode-go"),
    ("/inference/go/", "opencode-go"),
    ("/zen/", "opencode"),
    ("/inference/", "opencode"),
)


@dataclass(frozen=True)
class ModelPrice:
    input: float
    output: float
    cached_input: Optional[float]
    peak: Optional[bool]
    source: str
    provider: str

    def to_dict(self):
        return {
            "provider": self.provider,
            "source": self.source,
            "peak": self.peak,
            "input_per_million": self.input,
            "output_per_million": self.output,
            "cached_input_per_million": self.cached_input,
        }


class Pricing:
    def __init__(self, provider_id, provider, litellm_models):
        self.provider = provider_id
        self._provider = provider
        self._litellm_models = litellm_models or {}

    def price_at(self, model_id, at=None):
        if at is None:
            at = datetime.now(timezone.utc)
        elif at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        else:
            at = at.astimezone(timezone.utc)
        entry = self._litellm_models.get(model_id)
        if isinstance(entry, dict):
            price = _litellm_price(entry, at, self.provider)
            if price is not None:
                return price
        model = (self._provider.get("models") or {}).get(model_id)
        return _models_dev_price(model, self.provider)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _normalize_url(url):
    return url.strip().rstrip("/")


def _normalize_endpoint(endpoint):
    base = _normalize_url(endpoint)
    suffix = "/chat/completions"
    if base.endswith(suffix):
        base = base[: -len(suffix)]
    return _normalize_url(base)


def _fetch_text(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8")


def _write_cache(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _load_cached_text(url, path):
    try:
        if time.time() - path.stat().st_mtime < CACHE_TTL_SECONDS:
            return path.read_text(encoding="utf-8")
    except OSError:
        pass

    try:
        text = _fetch_text(url)
    except Exception as error:
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            raise error
    _write_cache(path, text)
    return text


def _find_provider(catalog, base):
    candidates = [base]
    if base.endswith("/v1"):
        candidates.append(base[: -len("/v1")])
    for provider_id, provider in catalog.items():
        if not isinstance(provider, dict):
            continue
        api = provider.get("api")
        if isinstance(api, str) and _normalize_url(api) in candidates:
            return provider_id, provider
    if (urlparse(base).hostname or "").lower() == "opencode.ai":
        for marker, provider_id in OPENCODE_PROVIDER_ALIASES:
            provider = catalog.get(provider_id)
            if marker in base and isinstance(provider, dict):
                return provider_id, provider
    return None, None


def _index_litellm(catalog):
    providers = {}
    if not isinstance(catalog, dict):
        return providers
    for key, entry in catalog.items():
        if not isinstance(entry, dict):
            continue
        provider = entry.get("litellm_provider")
        if not isinstance(provider, str):
            continue
        models = providers.setdefault(provider, {})
        name = key.rsplit("/", 1)[-1] if "/" in key else key
        models.setdefault(name, entry)
        models.setdefault(key, entry)
    return providers


def _to_minutes(value):
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _is_within_range(minutes, start, end):
    if start == end:
        return True
    if start < end:
        return start <= minutes < end
    return minutes >= start or minutes < end


def _is_off_peak(windows, at):
    weekday = at.isoweekday()
    minutes = at.hour * 60 + at.minute
    for window in windows or []:
        if not isinstance(window, dict):
            continue
        if weekday not in (window.get("weekdays") or []):
            continue
        ranges = window.get("hours_utc")
        if not isinstance(ranges, list):
            ranges = [ranges]
        for value in ranges:
            if not isinstance(value, str) or "-" not in value:
                continue
            start, end = value.split("-", 1)
            if _is_within_range(minutes, _to_minutes(start), _to_minutes(end)):
                return True
    return False


def _per_million(per_token):
    return per_token * 1_000_000 if _is_number(per_token) else None


def _litellm_price(entry, at, provider):
    off_peak_settings = entry.get("off_peak_pricing")
    has_off_peak = isinstance(off_peak_settings, dict)
    off_peak = has_off_peak and _is_off_peak(
        off_peak_settings.get("windows"), at
    )
    rates = off_peak_settings if off_peak else entry
    input_rate = _per_million(rates.get("input_cost_per_token"))
    output_rate = _per_million(rates.get("output_cost_per_token"))
    if input_rate is None or output_rate is None:
        return None
    cached_token = rates.get("cache_read_input_token_cost")
    if cached_token is None:
        cached_token = rates.get("input_cost_per_token_cache_hit")
    cached_rate = _per_million(cached_token)
    return ModelPrice(
        input=input_rate,
        output=output_rate,
        cached_input=cached_rate,
        peak=(not off_peak) if has_off_peak else None,
        source="litellm",
        provider=provider,
    )


def _models_dev_price(model, provider):
    if not isinstance(model, dict):
        return None
    cost = model.get("cost")
    if not isinstance(cost, dict):
        return None
    input_rate = cost.get("input")
    output_rate = cost.get("output")
    if not _is_number(input_rate) or not _is_number(output_rate):
        return None
    cached_rate = cost.get("cache_read")
    if not _is_number(cached_rate):
        cached_rate = 0
    return ModelPrice(
        input=float(input_rate),
        output=float(output_rate),
        cached_input=float(cached_rate),
        peak=None,
        source="models.dev",
        provider=provider,
    )


def _usage_tokens(usage):
    if not isinstance(usage, dict):
        return None
    opencode = usage.get("opencode")
    billed = opencode.get("tokens") if isinstance(opencode, dict) else None
    if isinstance(billed, dict):
        input_tokens = billed.get("input")
        output_tokens = billed.get("output")
        if _is_number(input_tokens) and _is_number(output_tokens):
            cached_tokens = billed.get("cache_read")
            if not _is_number(cached_tokens):
                cached_tokens = 0
            return input_tokens, cached_tokens, output_tokens
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    if not _is_number(prompt_tokens) or not _is_number(completion_tokens):
        return None
    cached_tokens = 0
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict) and _is_number(details.get("cached_tokens")):
        cached_tokens = details["cached_tokens"]
    return max(prompt_tokens - cached_tokens, 0), cached_tokens, completion_tokens


def estimate_cost(price, usage):
    if price is None:
        return None
    tokens = _usage_tokens(usage)
    if tokens is None:
        return None
    input_tokens, cached_tokens, output_tokens = tokens
    cached_rate = price.cached_input if price.cached_input is not None else 0
    return (
        (input_tokens / 1_000_000) * price.input
        + (cached_tokens / 1_000_000) * cached_rate
        + (output_tokens / 1_000_000) * price.output
    )


def load_pricing(endpoint, *, warn=None):
    if not endpoint:
        return None
    base = _normalize_endpoint(endpoint)
    try:
        models_dev_text = _load_cached_text(
            MODELS_DEV_URL, CACHE_DIR / "models-dev.json"
        )
        catalog = json.loads(models_dev_text)
    except Exception as error:
        if warn:
            warn(f"price catalog unavailable ({error})")
        return None
    provider_id, provider = _find_provider(catalog, base)
    if provider is None:
        if warn:
            warn(f"no price provider matches endpoint {base}")
        return None
    litellm_models = None
    try:
        litellm_text = _load_cached_text(LITELLM_URL, CACHE_DIR / "litellm.json")
        litellm_providers = _index_litellm(json.loads(litellm_text))
        litellm_models = litellm_providers.get(provider_id)
        if litellm_models is None:
            litellm_models = litellm_providers.get(provider_id.replace("-", "_"))
    except Exception:
        litellm_models = None
    return Pricing(provider_id, provider, litellm_models)


def refresh_pricing(force=False):
    cache_dir = CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    print(f"pricing cache: {cache_dir}")
    failures = 0
    now = time.time()
    for name, url in CATALOGS:
        path = cache_dir / name
        if not force:
            try:
                if now - path.stat().st_mtime < CACHE_TTL_SECONDS:
                    print(f"  {name}: up to date")
                    continue
            except OSError:
                pass
        try:
            text = _fetch_text(url)
        except Exception as error:
            print(f"  {name}: failed ({error})")
            failures += 1
            continue
        _write_cache(path, text)
        size = len(text.encode("utf-8"))
        print(f"  {name}: downloaded ({size} bytes)")
    return 0 if failures == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Manage cached model price catalogs"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    refresh = commands.add_parser(
        "refresh", help="Download price catalogs into the cache"
    )
    refresh.add_argument(
        "--force",
        action="store_true",
        help="Download even when the cache is fresh",
    )
    args = parser.parse_args(argv)
    if args.command == "refresh":
        return refresh_pricing(force=args.force)
    return 2


if __name__ == "__main__":
    sys.exit(main())
