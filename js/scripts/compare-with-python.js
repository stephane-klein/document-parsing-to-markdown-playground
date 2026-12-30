// Assembles books again from the pages that the Python version transcribed, and compares
// the results. No model call.

import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

import { parseYaml } from "../src/lib/yaml.js";
import { convertPdf } from "../src/pdf/convert.js";

const ROOT = join(import.meta.dirname, "../..");
const readJson = (path) => JSON.parse(readFileSync(path, "utf8"));
const splitFrontmatter = (text) => {
    const [, data, body] = /^---\n(.*?)\n---\n(.*)$/su.exec(text);
    return { data: parseYaml(data), body };
};

function firstDifference(expected, actual) {
    const [left, right] = [expected.split("\n"), actual.split("\n")];
    const line = left.findIndex((text, index) => text !== right[index]);

    return `line ${line + 1}\n  python: ${left[line]?.slice(0, 300)}\n  js:     ${right[line]?.slice(0, 300)}`;
}

// Gives the Python results to the converter, as if they were in its cache.
function pythonCache(directory, report) {
    return {
        get: async (key) => {
            if (key === "metadata") return { metadata: report.metadata };
            if (key === "heading-levels") return report.page_headings;

            return readJson(join(directory, `${key}.json`));
        },
        set: async () => assert.fail("Nothing new must go to the cache"),
    };
}

for (const name of readdirSync(join(ROOT, "outputs"))) {
    const directory = join(ROOT, "outputs", name, "page-llm");

    if (!existsSync(join(directory, "report.json"))) continue;

    const report = readJson(join(directory, "report.json"));
    const startedAt = performance.now();
    const { markdown, sections } = await convertPdf(readFileSync(join(ROOT, "inputs", `${name}.pdf`)), {
        fileName: `${name}.pdf`,
        llm: { model: "hy4-flash" },
        cache: pythonCache(directory, report),
    });
    const seconds = ((performance.now() - startedAt) / 1000).toFixed(1);
    const expected = splitFrontmatter(readFileSync(join(directory, `${name}.md`), "utf8"));
    const actual = splitFrontmatter(markdown);
    const files = readdirSync(join(directory, "sections")).sort();

    console.log(`${name} (${seconds} s)`);
    assert.deepEqual(actual.data, expected.data);
    console.log(
        actual.body === expected.body ? "  book: same" : `  book: ${firstDifference(expected.body, actual.body)}`,
    );
    console.log(`  sections: ${files.length} with Python, ${sections.length} with JavaScript`);

    // A long part without text has its own section here, so the numbers can differ.
    const written = new Set(sections.map((section) => section.markdown.replaceAll("](images/", "](../images/")));

    for (const file of files) {
        const { body } = splitFrontmatter(readFileSync(join(directory, "sections", file), "utf8"));

        if (!written.has(body.trim())) console.log(`  ${file}: no equal section`);
    }
}
