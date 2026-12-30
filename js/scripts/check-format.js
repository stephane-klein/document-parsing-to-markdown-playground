// Reads the results with the code of sklein-bibliography-corpus-indexer, to check their
// format. Usage: node scripts/check-format.js <directory of the indexer>

import assert from "node:assert/strict";
import { existsSync, globSync, readFileSync } from "node:fs";
import { basename, dirname, join, posix, resolve } from "node:path";

import { parseYaml } from "../src/lib/yaml.js";

const ROOT = join(import.meta.dirname, "../..");
const IMPORTS = join(resolve(process.argv[2] ?? ""), "src/lib/server/imports");
const { buildBookTree } = await import(join(IMPORTS, "book-tree.js"));
const { parseMarkdown } = await import(join(IMPORTS, "markdown-files.js"));

for (const configPath of globSync(join(ROOT, "outputs/*/{page-llm-js,epub-js}/config.yaml"))) {
    const directory = dirname(configPath);
    const markdown = join(directory, "markdown");
    const files = globSync("**/*.md", { cwd: markdown })
        .sort()
        .map((relativePath) => {
            const text = readFileSync(join(markdown, relativePath), "utf8");
            const { frontmatter, body } = parseMarkdown(text);

            for (const [, image] of text.matchAll(/\]\((images\/[^\s)]+)/gu)) {
                assert.ok(existsSync(join(markdown, image)), `${relativePath}: no ${image}`);
            }

            return { relativePath, fileName: posix.basename(relativePath), frontmatter, body, content: text };
        });
    const nodes = buildBookTree({ config: parseYaml(readFileSync(configPath, "utf8")), files });

    // The book itself is a node too.
    assert.equal(nodes.length, files.length + 1);

    console.log(`${basename(dirname(directory))} (${basename(directory)}): ${files.length} files are right`);
}
