// The command line: node src/cli.js <book.pdf or book.epub>

import { readFile } from "node:fs/promises";
import { basename, extname, join } from "node:path";
import { parseArgs } from "node:util";

import { diskCache, readPrice, writeBook } from "./disk.js";
import { convertEpub } from "./epub/convert.js";
import { epubFiles } from "./epub/files.js";
import { range } from "./lib/numbers.js";
import { LlmClient, MODEL, PROVIDER } from "./llm/client.js";
import { convertPdf } from "./pdf/convert.js";
import { pdfFiles } from "./pdf/files.js";
import { sessionOf } from "./pdf/transcribe.js";

const ROOT = join(import.meta.dirname, "../..");

const HELP = `Usage: node src/cli.js <book.pdf or book.epub> [options]

  --pages 1-20       convert only these pages of a PDF
  --max-cents 25     stop at this budget, in cents
  --workers 5        number of pages at the same time
  --no-llm           EPUB only: make no model call
  --output <dir>     directory of the result`;

function readPages(value) {
    if (value === undefined) return undefined;

    const [first, last = first] = value.split("-").map(Number);

    if (!(first >= 1 && last >= first)) throw new Error(`Wrong page range: ${value}`);

    return range(first, last + 1);
}

function showProgress({ stage, page, done, total, isCached, record, message }) {
    if (stage !== "pages") {
        console.log(message ?? stage);
    } else if (!isCached) {
        const problems = record.suspects.length + record.structure.length;
        const details = `${record.kind}, ${problems} problems, ${(record.cost_usd * 100).toFixed(3)} cents`;
        console.log(`page ${page} (${done}/${total}): ${details}`);
    }
}

async function main() {
    const { positionals, values } = parseArgs({
        allowPositionals: true,
        options: {
            pages: { type: "string" },
            "max-cents": { type: "string", default: "25" },
            workers: { type: "string", default: "5" },
            "no-llm": { type: "boolean", default: false },
            output: { type: "string" },
            help: { type: "boolean", default: false },
        },
    });
    const [path] = positionals;

    if (values.help || !path) {
        console.log(HELP);
        return;
    }

    const fileName = basename(path);
    const isPdf = extname(path).toLowerCase() === ".pdf";
    const method = isPdf ? "page-llm-js" : "epub-js";
    const output = values.output ?? join(ROOT, "outputs", basename(path, extname(path)), method);
    const pages = readPages(values.pages);
    const llm = values["no-llm"]
        ? null
        : new LlmClient({
              apiKey: process.env.OPENAI_API_KEY,
              price: await readPrice(join(ROOT, ".cache/pricing/models-dev.json"), PROVIDER, MODEL),
              session: sessionOf(fileName),
              maxCents: Number(values["max-cents"]),
          });
    const options = {
        fileName,
        llm,
        cache: diskCache(join(output, "cache")),
        onProgress: showProgress,
    };

    if (isPdf && !llm) throw new Error("A PDF needs the model. Remove --no-llm");

    const bytes = await readFile(path);
    const files = isPdf
        ? pdfFiles(await convertPdf(bytes, { ...options, pages, workers: Number(values.workers) }), fileName)
        : epubFiles(await convertEpub(bytes, options), fileName);

    await writeBook(output, files);

    const count = [...files.keys()].filter((name) => /^markdown\/.*\.md$/u.test(name)).length;
    console.log(`${count} sections in ${output}`);
    if (llm) console.log(`${llm.calls} model calls, ${llm.spentCents.toFixed(3)} cents`);
}

try {
    await main();
} catch (error) {
    console.error(error.message);
    process.exitCode = 1;
}
