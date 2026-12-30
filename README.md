# document-parsing-to-markdown-playground

This repository is a benchmark playground for document parsing tools.
It evaluates how these tools convert PDF books to a clean Markdown corpus for
[sklein-bibliography-corpus-indexer](https://github.com/stephane-klein/sklein-bibliography-corpus-indexer).

The corpus currently uses
[epub-to-markdown](https://github.com/stephane-klein/epub-to-markdown) to
convert PDF books. That CLI rebuilds the structure from the PDF text layer.
It does not extract images, and the result still needs cleanup. This repository
looks for a better conversion pipeline.

The main pipeline is `page-llm`. It sends each page to a vision model. The code
then checks the words and assembles the pages. Docling and
[Marker](https://github.com/datalab-to/marker) were tested before. The
`docling` and `marker` tasks remain available for comparison.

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

## Page by page conversion

Run this command to convert a book:

```sh
mise run page-llm "inputs/<book>.pdf"
```

The result is in `outputs/<book>/page-llm/`. The conversion has three stages:

1. The vision model receives the image of one page and the text of the PDF. It
   returns the Markdown of this page.
2. The code compares the words with the text of the PDF. It also looks for
   notes and quotes that the model did not mark. When it finds a problem, it
   asks the model once more.
3. The code assembles the pages. It removes useless pages and running titles.
   It links each note to its call. It finds quotes from the printed margins,
   joins the paragraphs cut by a page, and sets the heading levels.

The heading levels come from the PDF bookmarks. When the bookmarks are missing
or do not match, one model call finds the levels from the table of contents.

Use these other tasks:

- `mise run page-assemble "inputs/<book>.pdf"` assembles the pages again. It
  also writes the sections again. It does not transcribe the pages again.
- `mise run page-test` runs the tests of the assembly.

The default budget of a run is 25 cents of usage. Change it with
`--max-cents`. A run stops when it reaches this budget. The next run continues
with the missing pages.

The conversion also writes `report.json` and a `review/` directory. They list
the pages that need a human check. The word check can give false alarms, mostly on
scanned books.

### Section files

The conversion also writes one file per section in
`outputs/<book>/page-llm/sections/`. It cuts the book at each `##` heading. When
a section has more than 15,000 words, it also cuts at each `###` heading.

Each file can be read alone:

- The frontmatter gives the section title, the book title, the order and the
  language. It also gives the part when a long section was cut.
- The section title is the only heading of level 1.
- The file contains the notes that it calls. Their numbers start at 1.
- A note without a call goes to the section it probably comes from. It keeps a
  label such as `[^p90-3]`: page 90, printed number 3.

The code does not change the text of a note. So an "op. cit." can point to a book
that is cited in another file. `report.json` lists these notes in
`sections.distant_references`, with the probable full reference. It also gives
the note number of the whole book for each new number.

The conversion stops with an error if a word is lost, or if a call and its note
are not in the same file.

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

`mise run page-llm` estimates the list price of its LLM calls from public
price catalogs. The catalogs come from models.dev and LiteLLM. The command
stops before any call when the price is unknown.

Refresh the cached catalogs before a run:

```sh
mise run pricing-cache
```

The task downloads `models-dev.json` and `litellm.json` into `.cache/pricing/`.
The cache expires after 24 hours. `page-llm` refreshes a stale cache
automatically and uses the old cache when the network is unavailable.

The cost appears at the end of the run. It is also stored in `report.json`.

## Marker heading hierarchy

Marker sets the same heading level for every section title in the current
setup. The conversion therefore restores the hierarchy from the bookmarks of
the source PDF.

The pass runs before the French typography pass. It is a non-default option of
`mise run marker`. Its report is stored next to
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

The `marker` task runs Marker with `--mode fast`. On books
with a PDF text layer, Marker reads that text; no external OCR server is
needed. A project processor, `InlineFormattingProcessor`, reads font names
and flags from the PDF spans and restores bold and italic formatting in the
block HTML before rendering.

Marker's layout pass often labels charts as tables and does not extract
vector graphics. The project adds another non-default Marker processor,
`EmbeddedPictureProcessor`. It reads embedded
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

`EmbeddedPictureProcessor` does not extract vector graphics. Tables remain Markdown or HTML
text; Marker does not save table images.

## Validated renders and regression checks

A validated Markdown render is copied into the ignored `validated/` directory.
Run `mise run regression-save` to save every current `page-llm` Markdown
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
results are not written yet. A new book can still show a new defect, so every
render needs a review.

`page-llm` replaced a Marker pipeline with LLM repairs. It gives better headings
and notes on the five books that were compared. The usage cost was between 3
and 20 cents per book.

Known limits of `page-llm`:

- a list inside a quote stays a plain list;
- the model can miss a heading in italics;
- a figure of a scanned book is saved as the image of the full page.

`mise run regression-check` compares current outputs with the baselines in
`validated/page-llm/`.

Still open:

- a formal benchmark protocol and comparative results;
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
