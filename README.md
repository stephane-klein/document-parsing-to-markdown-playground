# document-parsing-to-markdown-playground

This repository is a benchmark playground for document parsing tools.
It evaluates how these tools convert PDF books to a clean Markdown corpus for
[sklein-bibliography-corpus-indexer](https://github.com/stephane-klein/sklein-bibliography-corpus-indexer).

The corpus currently uses
[epub-to-markdown](https://github.com/stephane-klein/epub-to-markdown) to
convert PDF books. That CLI rebuilds the structure from the PDF text layer.
It does not extract images, and the result still needs cleanup. This repository
looks for a better conversion pipeline.

Docling was the first tool tested. The working pipeline is now built on
[Marker](https://github.com/datalab-to/marker) with project processors and
normalization passes. The `mise run docling` task remains available for
comparison.

## Goals

A conversion is good when its Markdown output:

- starts with YAML frontmatter that holds the book metadata;
- uses one consistent style for the title, headings, quotes, footnotes and
  paragraphs;
- contains no useless pages: cover, colophon, running headers and footers;
- contains no table of contents pages;
- keeps images as separate extracted files;
- is split into one file per section, following the table of contents of the
  book.

PDF books are the first target. EPUB books may join the benchmark for a tool
that handles both formats well.

The candidates come from the [Docling benchmarks](https://docling.ai/benchmarks/)
list. Other tools, such as MinerU, may be tested later if the results call for
it.

The base conversion runs locally with Marker. The `marker` task runs the
project processors and normalization passes without an LLM. The `marker-llm`
task adds one LLM cleanup pass for editorial pages, running headers and
metadata. It also adds targeted LLM calls for quotes, missing footnote calls
and table cells. The project checks each proposal against the Markdown before
it applies it. The validated renders come from `marker-llm`.

## Repository Layout

- `inputs/` — source PDF books, not versioned. Two or three Creative Commons
  books are listed as exceptions in `.gitignore` and versioned as examples.
- `outputs/<book-slug>/<tool>/` — conversion outputs, not versioned, except
  for the same Creative Commons books.

## Secrets

Secrets are declared in `fnox.toml`. Personal provider paths live in the
git-ignored `fnox.local.toml`, copied from `fnox.local.stephane.toml` by
`mise run setup-fnox`. Other developers can copy `fnox.local.stephane.toml` to
`fnox.local.toml` and adapt the provider paths.

## LLM Cost Estimation

`mise run marker-llm` estimates the list price of its LLM calls from public
price catalogs. The catalogs come from models.dev and LiteLLM.

Refresh the cached catalogs before a run:

```sh
mise run pricing-cache
```

The task downloads `models-dev.json` and `litellm.json` into `.cache/pricing/`.
The cache expires after 24 hours. During conversion, `marker-llm` refreshes a
stale cache automatically and falls back to the old cache when the network is
unavailable.

The estimate appears in the progress output as `~$0.000396`. It is also stored
in the `*_llm_quotes.json` run record, per call and as a total.

The progress output also shows the model, its provider and the reasoning
effort. Set `MARKER_LLM_REASONING_EFFORT` to choose an effort such as `low`,
`high` or `max`. When the variable is unset, the provider default applies.

## Heading hierarchy

Marker sets the same heading level for every section title in the current
setup. The conversion therefore restores the hierarchy from the bookmarks of
the source PDF.

The pass runs after the LLM cleanup and before the French typography pass.
It applies to both `mise run marker` and `mise run marker-llm`.
The pass is a non-default option of these runs. Its report is stored next to
the Markdown file as `<book>_outline.json`.

The pass maps the bookmark depth to Markdown levels:

- bookmark level 0 becomes `##`;
- bookmark level 1 becomes `###`;
- bookmark level 2 becomes `####`.

When two or three Markdown headings match one bookmark, the pass merges them.
A chapter prefix uses a dash, for example
`Chapitre 1 - Qu’est-ce qu’un job à la con ?`.
A title wrapped on two lines is joined with a space.
Headings that are not in the PDF outline are demoted below the current
section and listed in the report.

When the PDF has no bookmarks, a Markdown normalization rule still merges a
Roman part number with its title, for example `II - La monnaie`. It also sets
the following section headings under that part to `###`. The outline report
still states that the outline is empty.

The Markdown normalization pass also promotes isolated short subtitle lines
to `###` headings. It merges a subtitle wrapped on two lines when the first
line ends with a colon and the second line starts in lowercase.

## Marker text layer and images

The `marker` and `marker-llm` tasks run Marker with `--mode fast`. On books
with a PDF text layer, Marker reads that text; no external OCR server is
needed. A project processor, `InlineFormattingProcessor`, reads font names
and flags from the PDF spans and restores bold and italic formatting in the
block HTML before rendering.

Marker's layout pass often labels charts as tables and does not extract
vector graphics. The project adds another non-default Marker processor,
`EmbeddedPictureProcessor`, to `marker` and `marker-llm`. It reads embedded
raster images from the PDF with `pypdfium2`. It skips images on OCR pages,
because those images are the scanned page itself. It also skips full-page
scans and images smaller than 2 % of the page. It removes overlapping text or
table blocks and keeps captions. Marker then saves each `Picture` block with
its standard renderer. The processor prints a summary line such as
`[marker] pictures: 3 extracted, 0 skipped`.

`EpigraphAttributionProcessor` detects indented chapter epigraphs and turns
them into blockquotes. It joins their right-aligned attribution lines behind
`-- ` and normalizes all-uppercase author names.

The footnote collector also follows a footnote that continues at the bottom of
the next page. It removes those continuation blocks from the main text and
joins them to the note definition.

Marker sometimes merges a footnote definition into the end of a body block.
The collector detects these inline definitions and splits them from the body
before footnote matching. It also collects numbered footnotes near the bottom
of a page when their font height is close to the body height.

With `marker-llm`, a targeted LLM pass can resolve footnote calls that OCR
recognition missed. The LLM receives the blocks around the note, then a wider
window when the first attempt fails. It can match OCR variants such as an
apostrophe for the call 1. When OCR dropped the call entirely, the LLM returns
an anchor excerpt and the script inserts the call after it. The script checks
each excerpt in the Markdown before changing the document, caches the response,
and reports the result in `<book>_llm_footnotes.json`.

The `marker-llm` task also compares Markdown table cells with the PDF text
layer. When a row differs, a targeted LLM call receives the table and the page
text and proposes cell fixes. The script accepts only candidate cells and
validates the response before editing. It caches the response and writes the
result to `<book>_llm_tables.json`.

This pass does not extract vector graphics. Tables remain Markdown or HTML
text; Marker does not save table images.

## Validated renders and regression checks

A validated Markdown render is copied into the ignored `validated/` directory.
Run `mise run regression-save` to save every current `marker-llm` Markdown
render. Run `mise run regression-check` to compare the current renders with
the saved copies. The task prints a unified diff and exits with a non-zero
status when a render changed.

Pass part of a book name to limit either task to a few books:

```sh
mise run regression-check Graeber
```

Use `--variant marker` to save or check another output variant.

## Current status

The project is still exploratory. The benchmark protocol and the comparative
results are not written yet, and no tool comparison is formalized. The
conversion is still fragile. New books regularly reveal new defects, and
finding and reporting them takes a lot of time. Many fixes are local repairs
rather than general rules, so every render still needs a careful review.

Docling was tested first and remains available with `mise run docling`. Work
now focuses on Marker because it handles Markdown structure better for quotes,
thematic breaks and footnotes, and its processor chain is easier to extend.
Docling remains better at extracting figures and vector graphics out of the
box.

The Marker pipeline has two tasks:

- `mise run marker` runs the local conversion and the project processors
  without an LLM.
- `mise run marker-llm` adds an LLM cleanup pass for editorial pages, running
  headers and metadata, plus targeted LLM calls for quotes, missing footnote
  calls and table cells. It produces the validated renders.

The pipeline extracts raster images as separate files, restores bold and
italic text, rebuilds epigraph attributions, joins split paragraphs and
footnote continuations, restores the heading hierarchy from PDF bookmarks and
applies French typography rules.

Five books have a saved validated render in `validated/marker-llm/`.
`mise run regression-check` compares current outputs with these baselines.

Still open:

- a formal benchmark protocol and comparative results;
- a decision on the role of Docling in the final pipeline;
- one Markdown file per book section;
- EPUB conversion.

## Markdown Viewer

Generated Markdown files can be viewed in a local web browser with
[mo](https://github.com/k1LoW/mo), through the Pitchfork proxy.

Run `mise install` once to install the tools.
Then start the viewer:

```sh
mise run view
```

The task prints the HTTPS proxy URL of the viewer.
Run `pitchfork proxy status` at any time to find this URL again.
The viewer watches `outputs/` and reloads files when they change.
It includes files ignored by `.gitignore` because the daemon uses `--no-ignore`.

Stop the viewer with:

```sh
mise run view-stop
```

The daemon runs under [Pitchfork](https://pitchfork.jdx.dev/) and listens on
`127.0.0.1` only. The Pitchfork proxy provides the HTTPS URL.

## Secret detection with betterleaks

[Betterleaks](https://github.com/betterleaks/betterleaks) scans the repository
for leaked secrets. The configuration is in `.betterleaks.toml`.

Run `mise install` once to install the tool.
Then check the current change:

```sh
mise run betterleaks-check
```

Run a full scan before pushing:

```sh
mise run betterleaks-scan
```

`jj` does not run git hooks, so these tasks are not automatic.
Run `betterleaks-check` on your change and `betterleaks-scan` before
`jj git push`.

## AI-Assisted Development

This project is developed with:

- [OpenCode](https://opencode.ai) CLI — coding assistant workflow (not vibe coding)
- Model: DeepSeek-V4.1-Flash via OpenCode Go
