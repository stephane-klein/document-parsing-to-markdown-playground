// Finds the price of a model in the models.dev catalog, and estimates a cost.

export const CATALOG_URL = "https://models.dev/api.json";

// Returns the price in dollars for one million tokens, or null when it is unknown.
export function findPrice(catalog, provider, model) {
    const cost = catalog?.[provider]?.models?.[model]?.cost;

    if (!Number.isFinite(cost?.input) || !Number.isFinite(cost?.output)) return null;

    return { input: cost.input, output: cost.output, cachedInput: cost.cache_read ?? 0 };
}

// OpenCode gives the billed tokens in usage.opencode. Other providers do not.
export function countTokens(usage) {
    const billed = usage?.opencode?.tokens;

    if (billed) return { input: billed.input ?? 0, cached: billed.cache_read ?? 0, output: billed.output ?? 0 };

    const cached = usage?.prompt_tokens_details?.cached_tokens ?? 0;

    return {
        input: Math.max((usage?.prompt_tokens ?? 0) - cached, 0),
        cached,
        output: usage?.completion_tokens ?? 0,
    };
}

export function estimateCost(price, usage) {
    const { input, cached, output } = countTokens(usage);

    return (input * price.input + cached * price.cachedInput + output * price.output) / 1_000_000;
}
