// Transcribes PDF pages with a vision model and checks the words.

import { createHash } from "node:crypto";

import { roundTo } from "../lib/numbers.js";
import { encodePng, toGray } from "../lib/png.js";
import { splitLines, strip } from "../lib/text.js";
import { linkedNotes } from "./links.js";
import { bodyMargins, textLines } from "./lines.js";
import {
    furnitureKeys,
    isScanned,
    joinLineHyphens,
    pageDifferences,
    suspectDifferences,
    vocabulary,
} from "./page-text.js";
import { PROMPT_VERSION, RETRY_PREFIX, STRUCTURE_PREFIX, SYSTEM_PROMPT, USER_PREFIX } from "./prompts.js";
import { noteLines, raisedNumbers, structureProblems } from "./structure.js";

const DPI = 150;
const MAX_TOKENS = 6000;
const LONG_MAX_TOKENS = 12000;

// Reads what every page of the book needs: the text, the printed lines, the running
// headers and the vocabulary.
export function readBook(pdf) {
    const rawPages = [];
    const bookLines = [];

    for (let index = 0; index < pdf.pageCount; index += 1) {
        pdf.withPage(index, (page) => {
            rawPages.push(page.withText((text) => text.text()));
            bookLines.push(textLines(page));
        });
    }

    return {
        pdf,
        rawPages,
        bookLines,
        margins: bodyMargins(bookLines),
        furniture: furnitureKeys(rawPages),
        counts: vocabulary(rawPages),
        scanned: isScanned(pdf),
        links: linkedNotes(pdf),
    };
}

// Returns the page kind and the Markdown of the model answer.
export function parseReply(content) {
    const text = strip(content);
    const lines = splitLines(/^```[^\n]*\n(.*?)\n?```\s*$/su.exec(text)?.[1] ?? text);
    const kind = /^<!--\s*page:\s*([A-Za-z-]+)\s*-->$/u.exec(strip(lines[0] ?? ""))?.[1];

    return {
        kind: kind?.toLowerCase() ?? "body",
        markdown: strip(lines.slice(kind ? 1 : 0).join("\n")),
    };
}

function addUsage(total, usage) {
    for (const [key, value] of Object.entries(usage)) {
        if (typeof value === "number") total[key] = (total[key] ?? 0) + value;
        else if (value && typeof value === "object") total[key] = addUsage(total[key] ?? {}, value);
        else total[key] ??= value;
    }

    return total;
}

// Tells the model what to look at in its second transcription.
function retryText({ suspects, structure }) {
    const places = suspects.map(
        ({ before, pdf, markdown }) =>
            `- after "${before}": the text layer has "${pdf}", the transcription has "${markdown}"`,
    );
    const problems = structure.map((problem) => `- ${problem}`);

    return (
        (places.length > 0 ? RETRY_PREFIX + places.join("\n") : "") +
        (problems.length > 0 ? STRUCTURE_PREFIX + problems.join("\n") : "")
    );
}

// Transcribes one page. Returns a record that can be saved as JSON.
export async function transcribePage(book, pageNumber, llm) {
    const index = pageNumber - 1;
    const raw = book.rawPages[index];
    const context = book.pdf.withPage(index, (page) => ({
        image: encodePng(toGray(page.render(DPI / 72))),
        notesArea: noteLines(page),
        raised: book.scanned ? [] : raisedNumbers(page),
    }));
    const imageUrl = `data:image/png;base64,${context.image.toString("base64")}`;
    const total = { usage: {}, cost: 0, seconds: 0 };

    const ask = async (text, maxTokens) => {
        const answer = await llm.chat({
            messages: [
                { role: "system", content: SYSTEM_PROMPT },
                {
                    role: "user",
                    content: [
                        { type: "text", text },
                        { type: "image_url", image_url: { url: imageUrl } },
                    ],
                },
            ],
            maxTokens,
        });

        addUsage(total.usage, answer.usage);
        total.cost += answer.cost;
        total.seconds += answer.seconds;

        return answer;
    };
    const attempt = async (text) => {
        let answer = await ask(text, MAX_TOKENS);
        if (answer.finishReason === "length") answer = await ask(text, LONG_MAX_TOKENS);

        const reply = parseReply(answer.content);
        const differences = pageDifferences(raw, reply.markdown, book.furniture);

        return {
            ...reply,
            finishReason: answer.finishReason,
            differences,
            suspects: suspectDifferences(differences, reply.markdown, book.counts, book.scanned),
            structure: structureProblems({
                ...reply,
                lines: book.bookLines[index],
                notesArea: context.notesArea,
                raised: context.raised,
                margin: book.margins[index % 2],
                links: book.links,
                pageNumber,
            }),
        };
    };
    const countProblems = ({ suspects, structure }) => suspects.length + structure.length;

    const text = USER_PREFIX + joinLineHyphens(raw);
    const first = await attempt(text);
    let best = first;

    if (countProblems(first) > 0) {
        const second = await attempt(text + retryText(first));
        const isBetter =
            second.suspects.length <= first.suspects.length && countProblems(second) < countProblems(first);
        if (isBetter) best = second;
    }

    if (best.finishReason === "length") {
        best.suspects = [...best.suspects, { kind: "truncated", pdf: "", markdown: "", before: "" }];
    }

    return {
        page: pageNumber,
        prompt_version: PROMPT_VERSION,
        model: llm.model,
        dpi: DPI,
        scanned: book.scanned,
        kind: best.kind,
        markdown: best.markdown,
        attempts: countProblems(first) > 0 ? 2 : 1,
        differences: best.differences,
        suspects: best.suspects,
        structure: best.structure,
        first_structure: first.structure,
        finish_reason: best.finishReason,
        usage: total.usage,
        cost_usd: roundTo(total.cost, 6),
        seconds: roundTo(total.seconds, 2),
    };
}

const isCurrent = (record, model) =>
    record?.prompt_version === PROMPT_VERSION && record.model === model && record.dpi === DPI;

export const pageKey = (pageNumber) => `pages/${String(pageNumber).padStart(4, "0")}`;

// Transcribes several pages at the same time. Returns the records in page order.
//
// A page that is already in the cache is not paid again. When one page fails, the pages
// in progress still end and go to the cache. Then this function throws.
export async function transcribePages(book, pageNumbers, { llm, cache, onProgress, workers }) {
    const records = new Map();
    const waiting = [...pageNumbers];
    let failure = null;

    const work = async () => {
        while (waiting.length > 0 && !failure) {
            const page = waiting.shift();

            try {
                let record = await cache.get(pageKey(page));
                const isCached = isCurrent(record, llm.model);

                if (!isCached) {
                    llm.checkBudget();
                    record = await transcribePage(book, page, llm);
                    await cache.set(pageKey(page), record);
                }

                records.set(page, record);
                onProgress({ stage: "pages", page, done: records.size, total: pageNumbers.length, isCached, record });
            } catch (error) {
                failure ??= error;
            }
        }
    };

    await Promise.all(Array.from({ length: workers }, work));

    if (failure) throw failure;

    return pageNumbers.map((page) => records.get(page));
}

export const sessionOf = (fileName) => createHash("sha256").update(fileName).digest("hex").slice(0, 12);
