// Everything that touches the disk. The converters never import this file.

import { mkdir, readFile, rename, rm, stat, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";

import { CATALOG_URL, findPrice } from "./llm/pricing.js";

const DAY_MS = 24 * 60 * 60 * 1000;

// A stop in the middle of a write never leaves a broken file.
async function writeSafely(path, content) {
    await mkdir(dirname(path), { recursive: true });
    await writeFile(`${path}.tmp`, content);
    await rename(`${path}.tmp`, path);
}

// Keeps each value in one JSON file.
export function diskCache(directory) {
    const pathOf = (key) => join(directory, `${key}.json`);

    return {
        get: async (key) => {
            try {
                return JSON.parse(await readFile(pathOf(key), "utf8"));
            } catch (error) {
                if (error.code === "ENOENT") return undefined;
                throw error;
            }
        },
        set: (key, value) => writeSafely(pathOf(key), `${JSON.stringify(value, null, 2)}\n`),
    };
}

// Writes the files of a book. Removes the old sections first, because their names change.
export async function writeBook(directory, files) {
    await rm(join(directory, "markdown"), { recursive: true, force: true });

    for (const [path, content] of files) await writeSafely(join(directory, path), content);
}

// Reads the price of a model. The catalog is downloaded once a day.
export async function readPrice(cachePath, provider, model) {
    const age = await stat(cachePath).then(
        (info) => Date.now() - info.mtimeMs,
        () => Infinity,
    );

    if (age > DAY_MS) {
        const response = await fetch(CATALOG_URL, { signal: AbortSignal.timeout(20_000) });
        if (!response.ok) throw new Error(`Cannot download the prices: HTTP ${response.status}`);
        await writeSafely(cachePath, await response.text());
    }

    return findPrice(JSON.parse(await readFile(cachePath, "utf8")), provider, model);
}
