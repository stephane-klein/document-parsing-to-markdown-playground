// Calls a chat model through an OpenAI-compatible endpoint, and counts the cost.

import { estimateCost } from "./pricing.js";

export const ENDPOINT = "https://opencode.ai/inference/go/openai/v1/chat/completions";
export const PROVIDER = "opencode-go";
export const MODEL = "hy4-flash";

const USER_AGENT = "document-parsing-to-markdown-playground/0.1";
const TIMEOUT_MS = 180_000;
// One call, then three other tries after 3, 6 and 9 seconds.
const RETRY_WAITS_MS = [3000, 6000, 9000];

export class BudgetError extends Error {}

const sleep = (duration) => new Promise((resolve) => setTimeout(resolve, duration));
const canRetry = (status) => status === 429 || status >= 500;

// Reads JSON that the model can wrap in a code fence.
function parseJson(content) {
    try {
        return JSON.parse(content.trim().replace(/^```(?:json)?\s*|\s*```$/gu, ""));
    } catch {
        return null;
    }
}

export class LlmClient {
    #apiKey;
    #endpoint;
    #price;
    #session;
    #signal;
    #waits;

    // price is { input, output, cachedInput }, in dollars for one million tokens.
    // session groups the calls of one book, so the provider can cache the prompt.
    constructor({
        apiKey,
        price,
        session,
        maxCents = 25,
        endpoint = ENDPOINT,
        model = MODEL,
        signal,
        retryWaits = RETRY_WAITS_MS,
    }) {
        if (!apiKey) throw new Error("The API key of the model is missing");
        if (!price) throw new Error(`The price of ${model} is unknown`);

        this.#apiKey = apiKey;
        this.#endpoint = endpoint;
        this.#price = price;
        this.#session = session;
        this.#signal = signal;
        this.#waits = retryWaits;
        this.model = model;
        this.maxCents = maxCents;
        this.spentCents = 0;
        this.calls = 0;
    }

    // Call this before a new piece of work, never in the middle of one: a page needs up to
    // four calls, and a stop between two of them loses the first ones.
    checkBudget() {
        this.#signal?.throwIfAborted();

        if (this.spentCents >= this.maxCents) {
            throw new BudgetError(
                `Budget reached: ${this.spentCents.toFixed(2)} cents of ${this.maxCents} cents. Run again to continue.`,
            );
        }
    }

    async #post(payload) {
        for (let attempt = 0; ; attempt += 1) {
            const isLast = attempt === this.#waits.length;
            let problem;

            try {
                const timeout = AbortSignal.timeout(TIMEOUT_MS);
                const response = await fetch(this.#endpoint, {
                    method: "POST",
                    headers: {
                        Authorization: `Bearer ${this.#apiKey}`,
                        "Content-Type": "application/json",
                        "User-Agent": USER_AGENT,
                        "x-opencode-session": this.#session,
                    },
                    body: JSON.stringify(payload),
                    signal: this.#signal ? AbortSignal.any([this.#signal, timeout]) : timeout,
                });

                if (response.ok) return await response.json();

                problem = new Error(`HTTP ${response.status}: ${(await response.text()).slice(0, 300)}`);
                if (!canRetry(response.status)) throw Object.assign(problem, { isFinal: true });
            } catch (error) {
                this.#signal?.throwIfAborted();
                if (error.isFinal) throw error;
                problem = error;
            }

            if (isLast) throw new Error(`The model does not answer: ${problem.message}`, { cause: problem });

            await sleep(this.#waits[attempt]);
        }
    }

    async chat({ messages, maxTokens, isJson = false }) {
        const startedAt = performance.now();
        const body = await this.#post({
            model: this.model,
            messages,
            temperature: 0,
            reasoning_effort: "none",
            max_tokens: maxTokens,
            ...(isJson ? { response_format: { type: "json_object" } } : {}),
        });
        const [choice] = body.choices;
        const cost = estimateCost(this.#price, body.usage);

        this.calls += 1;
        this.spentCents += cost * 100;

        return {
            content: choice.message.content ?? "",
            finishReason: choice.finish_reason,
            usage: body.usage ?? {},
            cost,
            seconds: (performance.now() - startedAt) / 1000,
        };
    }

    // Sends an object and reads a JSON object. data is null when the answer is not JSON.
    async askJson({ system, user, maxTokens }) {
        const answer = await this.chat({
            messages: [
                { role: "system", content: system },
                { role: "user", content: JSON.stringify(user) },
            ],
            maxTokens,
            isJson: true,
        });

        return { ...answer, data: parseJson(answer.content) };
    }
}
