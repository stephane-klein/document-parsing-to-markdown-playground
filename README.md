# document-parsing-to-markdown-playground

This repository is a benchmark playground for document parsing tools.
Its goal is to find a better way to convert PDF books to a clean Markdown
corpus for [sklein-bibliography-corpus-indexer](https://github.com/stephane-klein/sklein-bibliography-corpus-indexer).

Today, the corpus uses [epub-to-markdown](https://github.com/stephane-klein/epub-to-markdown)
to convert PDF books. That CLI rebuilds the structure from the PDF text layer.
It does not extract images, and the result still needs cleanup. I want to
review this strategy and test dedicated parsing tools, starting with
[Docling](https://docling.ai).

## Goals

A conversion is good when its Markdown output:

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
list. Docling is the first tool to test. Other tools, such as MinerU or Marker,
may be compared later if the results call for it.

The tools should run locally, without a generative LLM by default. A targeted
LLM call remains possible for difficult cases.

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

A PDF without bookmarks keeps the levels produced by Marker.
The report then states that the outline is empty.

## Marker text layer and images

The `marker` and `marker-llm` tasks run Marker with `--mode fast`. On books
with a PDF text layer, Marker reads that text; no external OCR server is
needed. A project processor, `InlineFormattingProcessor`, reads font names
and flags from the PDF spans and restores bold and italic formatting in the
block HTML before rendering.

Marker's layout pass often labels charts as tables and does not extract
vector graphics. The project adds another non-default Marker processor,
`EmbeddedPictureProcessor`, to `marker` and `marker-llm`. It reads embedded
raster images from the PDF with `pypdfium2`, skips full-page scans and images
smaller than 2 % of the page, removes overlapping text or table blocks,
and keeps captions. Marker then saves each `Picture` block with its standard
renderer. The processor prints a summary line such as
`[marker] pictures: 3 extracted, 0 skipped`.

This pass does not extract vector graphics. Tables remain Markdown or HTML
text; Marker does not save table images.

## Status

The project has not started yet. This first commit only states the goal.
The benchmark protocol, the test scripts and the results will come later.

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
