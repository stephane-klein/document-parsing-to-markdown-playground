// Finds the title, the authors and the publisher of a book. One model call reads the
// first and the last pages.

import { splitSpaces, strip } from "../lib/text.js";
import { countWords } from "./page-text.js";

const PROMPT_VERSION = "metadata-v1";
const MAX_START = 12000;
const MAX_END = 4000;
const MAX_TOKENS = 1000;

const SYSTEM_PROMPT = `You find the bibliographic metadata of a book. You receive the name of its file, its first pages and its last pages.

- Trust the pages more than the file name. Use the file name when the pages say nothing.
- Copy the names and the titles exactly, with a normal case when they are printed in capitals.
- Use null for an unknown value and [] for an unknown list.
- The language is an ISO code, such as "fr".
- The book_identifier is the ISBN of this edition.

Return JSON only: {"title": "", "authors": [""], "publisher": "", "edition": null, "publication_year": 2020, "translators": [], "printing_year": null, "book_identifier": null, "language": "fr"}.`;

const cleanText = (value) => (typeof value === "string" ? splitSpaces(value).join(" ") : "") || null;
const cleanList = (value) => [...new Set([value ?? []].flat().map(cleanText).filter(Boolean))];

function cleanYear(value) {
    const year = /\b(1\d{3}|20\d{2})\b/u.exec(String(value ?? ""))?.[1];

    return year ? Number(year) : null;
}

export const cleanMetadata = (raw) => ({
    title: cleanText(raw?.title),
    authors: cleanList(raw?.authors),
    publisher: cleanText(raw?.publisher),
    edition: cleanText(raw?.edition),
    publication_year: cleanYear(raw?.publication_year),
    translators: cleanList(raw?.translators),
    printing_year: cleanYear(raw?.printing_year),
    book_identifier: cleanText(raw?.book_identifier),
    language: cleanText(raw?.language),
});

// Returns the pages up to the second page with a long text, and the last two pages.
function readEdges(records) {
    const long = records.filter((record) => record.kind === "body" && countWords(record.markdown) > 150);
    const last = (long[1] ?? long[0] ?? records.at(-1)).page;
    const join = (pages) => pages.map((record) => strip(record.markdown)).join("\n\n");

    return {
        first_pages: join(records.filter((record) => record.page <= last)).slice(0, MAX_START),
        last_pages: join(records.slice(-2)).slice(-MAX_END),
    };
}

export async function findMetadata(records, { fileName, llm, cache }) {
    const cached = await cache.get("metadata");

    if (cached?.metadata) return cached;

    const answer = await llm.askJson({
        system: SYSTEM_PROMPT,
        user: { file_name: fileName, ...readEdges(records) },
        maxTokens: MAX_TOKENS,
    });

    if (!answer.data) throw new Error("The model gave no metadata");

    const metadata = cleanMetadata(answer.data);
    metadata.title ??= fileName.replace(/\.[^.]+$/u, "");

    const result = { prompt_version: PROMPT_VERSION, model: llm.model, metadata, cost_usd: answer.cost };
    await cache.set("metadata", result);

    return result;
}
