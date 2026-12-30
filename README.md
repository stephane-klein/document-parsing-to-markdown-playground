# document-parsing-to-markdown-playground

This repository is a playground for document parsing tools. It evaluates how these tools convert PDF and EPUB books to a clean Markdown corpus for [sklein-bibliography-corpus-indexer](https://github.com/stephane-klein/sklein-bibliography-corpus-indexer).

This repository keeps every method that was tested, including the methods that were not chosen. It is a record. If the strategy changes later, an old method can be tried again.

## Goals

A conversion is good when its Markdown output:

- starts with YAML frontmatter that holds the book metadata;
- uses the same Markdown style for every book. Printed books have different styles, but their titles, headings, quotes, footnotes and paragraphs are always written in the same way in Markdown;
- contains no useless pages: cover, colophon, running headers and footers;
- contains no table of contents pages;
- keeps images as separate extracted files;
- is split into one file per section, following the table of contents of the book.

The candidates come from the [Docling benchmarks](https://docling.ai/benchmarks/) list. Other tools, such as MinerU, were not tested.

## Conclusion: what I learned

Docling and Marker are recognized tools for document parsing. Neither gave a result of sufficient quality for my needs on these books. Both needed many local processors and repairs. A general-purpose LLM with a vision feature gave a better result, while staying within the budget I had set. This conclusion comes from the five PDF books tested here, with the criteria of this repository. It is not a general benchmark of these tools.

## Methods

| Method        | Input | Language   | Model calls                  | Status                               |
| :------------ | :---- | :--------- | :--------------------------- | :----------------------------------- |
| `docling`     | PDF   | Python     | none                         | Tested first, not chosen             |
| `marker`      | PDF   | Python     | none                         | Not chosen                           |
| `marker-llm`  | PDF   | Python     | a few for each book          | Replaced by `page-llm`               |
| `page-llm`    | PDF   | Python     | one or two for each page     | Reference for the JavaScript version |
| `page-llm-js` | PDF   | JavaScript | one or two for each page     | Chosen for PDF books                 |
| `epub-js`     | EPUB  | JavaScript | none, or a few for each book | Chosen for EPUB books                |

Each method writes its result in `outputs/<book>/<method>/`. So the results of two methods can be compared side by side.

### One page per call

`page-llm` and `page-llm-js` send one page per model call. Each call receives the image of one page, at 150 dots per inch in grayscale, and the text of this page.

This choice keeps the conversion reliable:

- the model sees only one page layout at a time;
- a failed page is tried again alone;
- five pages run at the same time;
- each finished page is kept in the cache.

A book of 400 pages takes a few minutes and costs about 14 cents. Sending several pages in one call would save little. The repeated instructions are already kept in a prompt cache, and the image and the text of each page cost the same. It could help with a note that continues on the next page. But the code already joins these notes without a model call.

## Method: docling

`docling` converts the PDF with the local models of [Docling](https://docling.ai) (vision models, not LLMs). An object detection model finds the layout, TableFormer reads the tables, and RapidOCR reads the scans. It extracts figures and vector graphics well. It is less good on quotes, separators and footnotes.

> [!NOTE]
> **Why this method was abandoned.** Docling was tested first. It extracted figures well, but it did not write quotes as Markdown blockquotes (`>`) and did not link notes to their calls. Marker already had a blockquote processor and an extensible chain of processors. So Marker was tried next, and most of the later work went into it.

Run this command to convert a book:

```sh
$ mise run docling "inputs/<book>.pdf"
```

## Method: marker

`marker` converts the PDF with the local models of [Marker](https://github.com/datalab-to/marker) (vision models, not LLMs). In the `fast` mode used here, one model finds the layout and another reads the text of the pages. Project processors then restore the bold text, the images, the notes and the heading levels. It costs nothing. But every new book showed new defects, and each repair was a local rule.

> [!NOTE]
> **Why this method was abandoned.** Marker alone kept quotes, note calls, tables and editorial pages imperfect. So `marker-llm` added LLM calls to repair these defects after the Marker conversion. `marker` stays here as the base conversion and the comparison point.

Run this command to convert a book:

```sh
$ mise run marker "inputs/<book>.pdf"
```

### Step detail: heading hierarchy from the PDF bookmarks

Marker sets the same heading level for every section title in the current setup. The conversion therefore restores the hierarchy from the bookmarks of the source PDF.

The pass runs before the French typography pass. It is a non-default option of `mise run marker` and `mise run marker-llm`. Its report is stored next to the Markdown file as `<book>_outline.json`.

The pass maps the bookmark depth to Markdown levels:

- bookmark level 0 becomes `##`;
- bookmark level 1 becomes `###`;
- bookmark level 2 becomes `####`.

When two or three Markdown headings match one bookmark, the pass merges them. A chapter prefix uses a dash, for example `Chapitre 1 - Qu’est-ce qu’un job à la con ?`. A title wrapped on two lines is joined with a space. Headings that are not in the PDF outline are demoted below the current section and listed in the report.

When the PDF has no bookmarks, a Markdown normalization rule still merges a Roman part number with its title, for example `II - La monnaie`. It also sets the following section headings under that part to `###`. The outline report still states that the outline is empty.

The Markdown normalization pass also promotes isolated short subtitle lines to `###` headings. It merges a subtitle wrapped on two lines when the first line ends with a colon and the second line starts in lowercase.

### Step detail: text layer, images and notes

The `marker` and `marker-llm` tasks run Marker with `--mode fast`. On books with a PDF text layer, Marker reads that text; no external OCR server is needed. A project processor, `InlineFormattingProcessor`, reads font names and flags from the PDF spans and restores bold and italic formatting in the block HTML before rendering.

Marker's layout pass often labels charts as tables and does not extract vector graphics. The project adds another non-default Marker processor, `EmbeddedPictureProcessor`. It reads embedded raster images from the PDF with `pypdfium2`. It skips images on OCR pages, because those images are the scanned page itself. It also skips full-page scans and images smaller than 2 % of the page. It removes overlapping text or table blocks and keeps captions. Marker then saves each `Picture` block with its standard renderer. The processor prints a summary line such as `[marker] pictures: 3 extracted, 0 skipped`.

`EpigraphAttributionProcessor` detects indented chapter epigraphs and turns them into blockquotes. It joins their right-aligned attribution lines behind `-- ` and normalizes all-uppercase author names.

The footnote collector also follows a footnote that continues at the bottom of the next page. It removes those continuation blocks from the main text and joins them to the note definition.

Marker sometimes merges a footnote definition into the end of a body block. The collector detects these inline definitions and splits them from the body before footnote matching. It also collects numbered footnotes near the bottom of a page when their font height is close to the body height.

`EmbeddedPictureProcessor` does not extract vector graphics. Tables remain Markdown or HTML text; Marker does not save table images.

## Method: marker-llm

`marker-llm` adds LLM calls to `marker`. They remove the editorial pages and repair quotes, missing note calls and table cells. The result is better, but the rules stay fragile, because the LLM only repairs a first conversion that can be wrong.

> [!NOTE]
> **Why this method was abandoned.** `page-llm` replaced `marker-llm`. The LLM repairs could not fix every error of the first conversion, and the local rules became fragile. `page-llm` sends the image of each page to the model, so it starts from a better transcription.

Run this command to convert a book:

```sh
$ mise run marker-llm "inputs/<book>.pdf"
```

This task runs the same conversion as `marker`. Then it calls the model for precise repairs:

- One call removes the editorial pages and the running headers, and finds the metadata.
- Other calls find the quotes and their authors.
- When the text recognition missed a note call, the model receives the blocks around the note and gives the place of the call. The report is `<book>_llm_footnotes.json`.
- When a table row differs from the text of the PDF, the model proposes new cells. The report is `<book>_llm_tables.json`.

The script checks each answer against the Markdown before it changes the document. It keeps the answers in a cache. The `--no-cache` option ignores this cache. Set `MARKER_LLM_REASONING_EFFORT` to choose an effort such as `low`, `high` or `max`.

The five validated renders of this method are in `validated/marker-llm/`. They are not versioned.

## Method: page-llm

`page-llm` sends the image of each page to a small vision model (the vision feature of `hy4-flash`). `hy4-flash` was chosen because it was the cheapest model in the OpenCode Go offer on 28 December 2026. The code checks every word against the text of the PDF. It gives better headings and notes than `marker-llm` on the five books that were compared. The usage cost was between 3 and 20 cents per book. On average, a page costs about 0.035 cent and uses about 3,800 tokens, image included: 3,200 in and 570 out.

Run this command to convert a book:

```sh
$ mise run page-llm "inputs/<book>.pdf"
```

The result is in `outputs/<book>/page-llm/`. The conversion has three stages:

1. The vision model receives the image of one page and the text of the PDF. It returns the Markdown of this page. The prompt is in [`scripts/page_prompt.py`](./scripts/page_prompt.py).
2. The code compares the words with the text of the PDF. It also looks for notes and quotes that the model did not mark. When it finds a problem, it asks the model once more.
3. The code assembles the pages. It removes useless pages and running titles. It links each note to its call. It finds quotes from the printed margins, joins the paragraphs cut by a page, and sets the heading levels.

The heading levels come from the PDF bookmarks. When the bookmarks are missing or do not match, one model call finds the levels from the table of contents.

Use these other tasks:

- `mise run page-assemble "inputs/<book>.pdf"` assembles the pages again. It also writes the sections again. It does not transcribe the pages again.
- `mise run page-test` runs the tests of the assembly.

The default budget of a run is 25 cents of usage for the whole book. Change it with `--max-cents`. A run stops when it reaches this budget. The next run continues with the missing pages.

The conversion also writes `report.json` and a `review/` directory. They list the pages that need a human check. The word check can give false alarms, mostly on scanned books.

### Splitting the Markdown into one file per section

The conversion also writes one file per section in `outputs/<book>/page-llm/sections/`. It cuts the book at each `##` heading. When a section has more than 15,000 words, it also cuts at each `###` heading.

Each file can be read alone:

- The frontmatter gives the section title, the book title, the order and the language. It also gives the part when a long section was cut.
- The section title is the only heading of level 1.
- The file contains the notes that it calls. Their numbers start at 1.
- A note without a call goes to the section it probably comes from. It keeps a label such as `[^p90-3]`: page 90, printed number 3.

The code does not change the text of a note. So an "op. cit." can point to a book that is cited in another file. `report.json` lists these notes in `sections.distant_references`, with the probable full reference. It also gives the note number of the whole book for each new number.

The conversion stops with an error if a word is lost, or if a call and its note are not in the same file.

## Method: page-llm-js

`page-llm-js` is the same method in JavaScript. On the same five books, it gives the same text as the Python version when it starts from the same page transcriptions.

The converter is in `js/`. It is a plain JavaScript module for Node.js. Run this command to convert a book:

```sh
$ mise run page-llm-js "inputs/<book>.pdf"
```

Useful options:

- `--pages 1-20` converts only these pages of a PDF.
- `--max-cents 25` sets the budget. The run stops when it reaches this budget. The next run continues with the missing pages.

### Output

The converter writes the format that the indexer reads:

- `config.yaml` holds the title, the slug and the bibliography;
- `toc.yaml` holds the table of contents;
- `markdown/` holds one file per section, and `markdown/images/` holds the images;
- `report.json` lists what needs a human check;
- `cache/` holds the answers of the model.

A section with more than 15,000 words is cut at its subsections. It becomes a directory, and its own text is in `00-index.md`. It also writes the whole book in `book.md`.

`config.yaml` has no `nanoid`, because the indexer creates this value.

### Differences with `page-llm`

The stages are the same as in `page-llm`. There are three differences:

- the metadata come from a new prompt for the same small model;
- the long part of a book keeps its own title in `00-index.md`;
- there is no `review/` directory. Read `report.json`.

## Method: epub-js

`epub-js` reads the HTML and the style sheet of the book. Both already hold the structure, so the conversion does not need a vision model.

The style sheet gives most of the structure. The LLM reads only the blocks whose role stays unclear. It gives each block a role: quote, attribution, heading or normal paragraph. Without the LLM, these blocks stay normal paragraphs.

The converter is in `js/`. It is a plain JavaScript module for Node.js. Run this command to convert a book:

```sh
$ mise run epub-js "inputs/<book>.epub"
```

Useful options:

- `--max-cents 25` sets the budget. The run stops when it reaches this budget. The next run continues with the missing blocks.
- `--no-llm` converts an EPUB without any model call. The unclear blocks then stay normal paragraphs.

### Steps of the epub-js conversion

The conversion has five stages:

1. The code repairs the table of contents. It adds a chapter that has no entry. It moves a subtitle under its chapter. It joins "Chapter I" with its title.
2. The code cuts the book at the entries of the table of contents.
3. The code links the notes. Some books write their notes as plain text, such as `[8]`. The code links them when the numbers agree in every chapter.
4. The style sheet gives the quotes and the headings. The model reads only the blocks that stay unclear.
5. The code removes the cover, the title pages, the table of contents, the empty lists of notes and the licence of Project Gutenberg.

The code then compares the words of the book with the words of the sections. The result is in `words` in `report.json`.

These are the results on three books, without any model call:

| Book                                    | Linked notes | Lost words   | Unclear blocks |
| :-------------------------------------- | -----------: | -----------: | -------------: |
| Smith, *The Wealth of Nations*          | 80           | 2 of 420,333 | 0              |
| Mill, *Principles of Political Economy* | 374          | 0 of 238,299 | 2              |
| Lahire, *À quoi sert la sociologie ?*   | 112          | 0 of 60,260  | 0              |

The words of the removed sections do not count as lost. `removed_sections` lists these sections.

Known limits of `epub-js`:

- three books are a small sample, and two of them come from Project Gutenberg;
- a book without a table of contents cannot be converted;
- the end pages of a publisher, such as advertisements, stay in the result.

### Output

The converter writes the format that the indexer reads:

- `config.yaml` holds the title, the slug and the bibliography;
- `toc.yaml` holds the table of contents;
- `markdown/` holds one file per section, and `markdown/images/` holds the images;
- `report.json` lists what needs a human check;
- `cache/` holds the answers of the model.

A section with more than 15,000 words is cut at its subsections. It becomes a directory, and its own text is in `00-index.md`.

`config.yaml` has no `nanoid`, because the indexer creates this value.

## Checks

- `mise run js-test` runs the tests.
- `mise run js-compare` assembles the five books again from the Python transcriptions, and compares the results.
- `mise run js-check-format <indexer directory>` reads the results with the code of the indexer.

None of these tasks makes a paid call.

## Repository Layout

- [`js/`](./js/) — JavaScript converters.
- [`scripts/`](./scripts/) — Python and shell methods.
- [`tests/`](./tests/) — tests of the Python methods.
- [`inputs/`](./inputs/) — source PDF and EPUB books, not versioned. Two or three Creative Commons books are listed as exceptions in `.gitignore` and versioned as examples.
- [`outputs/`](./outputs/) — conversion outputs, in one folder for each book and method. They are not versioned, except for the same Creative Commons books.

## Secrets

Secrets are declared in `fnox.toml`. Personal provider paths live in the git-ignored `fnox.local.toml`, copied from `fnox.local.stephane.toml` by `mise run setup-fnox`. Other developers can copy `fnox.local.stephane.toml` to `fnox.local.toml` and adapt the provider paths.

## LLM Cost Estimation

`page-llm` and `marker-llm` estimate the list price of their LLM calls from public price catalogs. The catalogs come from models.dev and LiteLLM. `page-llm` stops before any call when the price is unknown.

Refresh the cached catalogs before a run:

```sh
$ mise run pricing-cache
```

The task downloads `models-dev.json` and `litellm.json` into `.cache/pricing/`. The cache expires after 24 hours. Both methods refresh an old cache automatically, and use it as it is when the network is unavailable.

The JavaScript converters read the price from models.dev only. They also stop before any call when the price is unknown.

The cost appears at the end of the run. It is also stored in `report.json`. `marker-llm` stores it in `<book>_llm_quotes.json`.

## Validated renders and regression checks

A validated Markdown render is copied into the ignored `validated/` directory. Run `mise run regression-save` to save every current `page-llm` Markdown render. Run `mise run regression-check` to compare the current renders with the saved copies. The task prints a unified diff and exits with a non-zero status when a render changed.

Pass part of a book name to limit either task to a few books:

```sh
$ mise run regression-check Graeber
```

Use `--variant marker` to save or check another output variant.

## Current status

The playground is complete as a proof of concept. A new book can still show a new defect, so every render needs a review. There is no formal benchmark protocol.

Known limits of `page-llm` and `page-llm-js`:

- a list inside a quote stays a plain list;
- the model can miss a heading in italics;
- a figure of a scanned book is saved as the image of the full page.

`mise run regression-check` compares current outputs with the baselines in `validated/page-llm/`.

## Markdown Viewer

Generated Markdown files can be viewed in a local web browser with [mo](https://github.com/k1LoW/mo), through the Pitchfork proxy.

Run `mise install` once to install the tools. Then start the viewer:

```sh
$ mise run view
```

The task prints the HTTPS proxy URL of the viewer. Run `pitchfork proxy status` at any time to find this URL again. The viewer watches `outputs/` and reloads files when they change. It includes files ignored by `.gitignore` because the daemon uses `--no-ignore`.

Stop the viewer with:

```sh
$ mise run view-stop
```

The daemon runs under [Pitchfork](https://pitchfork.jdx.dev/) and listens on `127.0.0.1` only. The Pitchfork proxy provides the HTTPS URL.

## Secret detection with betterleaks

[Betterleaks](https://github.com/betterleaks/betterleaks) scans the repository for leaked secrets. The configuration is in `.betterleaks.toml`.

Run `mise install` once to install the tool. Then check the current change:

```sh
$ mise run betterleaks-check
```

Run a full scan before pushing:

```sh
$ mise run betterleaks-scan
```

`jj` does not run git hooks, so these tasks are not automatic. Run `betterleaks-check` on your change and `betterleaks-scan` before `jj git push`.

## AI-Assisted Development

This project is developed with:

- Harness: [OpenCode](https://opencode.ai) CLI
- Model: DeepSeek V4.1 Flash 1214 (`deepseek-v4.1-flash`) via OpenCode Go
- Exploration of other approaches: Claude Opus 5.6
- Development model: supervised agentic coding. The agent writes in a loop; the human approves the plan, watches the commands, and reads the diffs and the tests.

## Future exploration

Give the model the end of the previous page as context, for example 500 to 1,000 tokens of Markdown. If a block quotation is open on the previous page, the model could know that the next page continues this quotation. The context must stay small, and the model must transcribe only the current page without copying the context. The word check must still compare only the words of the current page. This idea was not tested.

A variant keeps parallelism: run one stream per chapter and let several chapters run at the same time. Each stream reads its pages in order and passes the end of the previous page as context. The chapter boundaries come from the PDF bookmarks. A book without bookmarks falls back to fixed blocks of pages, with no context at the block boundaries.
