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

## Status

The project has not started yet. This first commit only states the goal.
The benchmark protocol, the test scripts and the results will come later.

## AI-Assisted Development

This project is developed with:

- [OpenCode](https://opencode.ai) CLI — coding assistant workflow (not vibe coding)
- Model: DeepSeek-V4.1-Flash via OpenCode Go
