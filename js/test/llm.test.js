// Tests of the model client and of the page cache, with a local server and a small PDF.

import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, beforeEach, test } from "node:test";

import { BudgetError, LlmClient } from "../src/llm/client.js";
import { estimateCost } from "../src/llm/pricing.js";
import { convertPdf } from "../src/pdf/convert.js";

const PRICE = { input: 1, output: 2, cachedInput: 0.1 };
const METADATA = '{"title": "Un livre", "authors": ["A. Nonyme"], "language": "fr"}';

let server;
let endpoint;
let requests;
let statuses;

// Answers like the model: the metadata when the call wants JSON, a page if not.
const contentFor = (request) => (request.response_format ? METADATA : "<!-- page: body -->\n# Un\n\nBonjour");

before(async () => {
    server = createServer(async (request, response) => {
        const chunks = await request.toArray();
        requests.push(JSON.parse(Buffer.concat(chunks)));
        response.statusCode = statuses.shift() ?? 200;
        response.end(
            JSON.stringify({
                choices: [{ message: { content: contentFor(requests.at(-1)) }, finish_reason: "stop" }],
                usage: { prompt_tokens: 1000, completion_tokens: 500 },
            }),
        );
    });
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    endpoint = `http://127.0.0.1:${server.address().port}`;
});

after(() => server.close());

beforeEach(() => {
    requests = [];
    statuses = [];
});

const createClient = (options) =>
    new LlmClient({ apiKey: "test", price: PRICE, session: "test", endpoint, retryWaits: [0, 0], ...options });

const ask = (llm) => llm.chat({ messages: [], maxTokens: 10 });

// A PDF with one short text on each page.
function createPdf(pageCount) {
    const kids = Array.from({ length: pageCount }, (_, index) => `${4 + index * 2} 0 R`).join(" ");
    const objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        `<< /Type /Pages /Kids [${kids}] /Count ${pageCount} >>`,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ];

    for (let index = 0; index < pageCount; index += 1) {
        const text = "BT /F1 12 Tf 20 100 Td (Un) Tj 0 -30 Td (Bonjour) Tj ET";
        objects.push(
            `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << /Font << /F1 3 0 R >> >> /Contents ${5 + index * 2} 0 R >>`,
            `<< /Length ${text.length} >>\nstream\n${text}\nendstream`,
        );
    }

    let pdf = "%PDF-1.4\n";
    const offsets = objects.map((object, index) => {
        const offset = pdf.length;
        pdf += `${index + 1} 0 obj\n${object}\nendobj\n`;
        return `${String(offset).padStart(10, "0")} 00000 n \n`;
    });
    const start = pdf.length;
    pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${offsets.join("")}`;
    pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${start}\n%%EOF`;

    return Buffer.from(pdf);
}

function memoryCache() {
    const values = new Map();

    return { values, get: async (key) => values.get(key), set: async (key, value) => values.set(key, value) };
}

test("cost of a call", async () => {
    const llm = createClient();
    const answer = await ask(llm);

    assert.equal(answer.cost, 0.002);
    assert.equal(llm.spentCents, 0.2);
    assert.equal(estimateCost(PRICE, { prompt_tokens: 1000, prompt_tokens_details: { cached_tokens: 1000 } }), 0.0001);
});

test("tries again after a server error", async () => {
    statuses = [500, 429];
    await ask(createClient());
    assert.equal(requests.length, 3);
});

test("stops after the last try", async () => {
    statuses = [500, 500, 500];
    await assert.rejects(ask(createClient()), /does not answer: HTTP 500/u);
    assert.equal(requests.length, 3);
});

test("does not repeat a wrong request", async () => {
    statuses = [401];
    await assert.rejects(ask(createClient()), /HTTP 401/u);
    assert.equal(requests.length, 1);
});

test("a stop signal cancels the work", async () => {
    const llm = createClient({ signal: AbortSignal.abort() });

    await assert.rejects(ask(llm), { name: "AbortError" });
    assert.throws(() => llm.checkBudget(), { name: "AbortError" });
});

test("a finished page is not paid again", async () => {
    const cache = memoryCache();
    const pdf = createPdf(4);
    const options = { fileName: "livre.pdf", cache, workers: 1 };
    const pageCalls = () => requests.filter((request) => !request.response_format).length;

    await assert.rejects(convertPdf(pdf, { ...options, llm: createClient({ maxCents: 0.3 }) }), BudgetError);

    const paid = pageCalls();
    const stored = [...cache.values.keys()];
    assert.ok(stored.length > 0 && stored.length < 4, `${stored.length} pages are in the cache`);

    const seen = [];
    await convertPdf(pdf, { ...options, llm: createClient(), onProgress: (event) => seen.push(event) });

    const pages = seen.filter((event) => event.stage === "pages");
    assert.deepEqual(
        pages.map((event) => event.isCached),
        [1, 2, 3, 4].map((page) => page <= stored.length),
    );
    assert.equal(pageCalls(), (paid / stored.length) * 4);
});

test("converts a page range", async () => {
    const cache = memoryCache();
    const { metadata, sections, report } = await convertPdf(createPdf(4), {
        fileName: "livre.pdf",
        cache,
        llm: createClient(),
        pages: [2, 3],
    });

    assert.deepEqual(
        [...cache.values.keys()].filter((key) => key.startsWith("pages/")),
        ["pages/0002", "pages/0003"],
    );
    assert.equal(metadata.title, "Un livre");
    assert.equal(report.pages.transcribed, 2);
    assert.ok(sections[0].markdown.includes("Bonjour"));
});
