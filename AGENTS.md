# Agent Instructions

## Project Context

This repository is a playground for document parsing tools. It evaluates how these tools convert PDF and EPUB books to Markdown for [sklein-bibliography-corpus-indexer](https://github.com/stephane-klein/sklein-bibliography-corpus-indexer).

The tests are finished. The repository is now a record of every method that was tested, including the methods that were not chosen. Do not remove a method.

- `scripts/` and `tests/` hold the Python and shell methods: `docling`, `marker`, `marker-llm` and `page-llm`.
- `js/` holds the JavaScript methods: `page-llm-js` for PDF books and `epub-js` for EPUB books. These two methods were chosen.

Read [README.md](./README.md) for the goal, the methods and their results.

## Expected Output

A good conversion produces Markdown that:

- uses the same Markdown style for every book. Printed books have different styles, but their titles, headings, quotes, footnotes and paragraphs are always written in the same way in Markdown;
- contains no useless pages (cover, colophon, running headers and footers) and no table of contents pages;
- keeps images as separate extracted files;
- is split into one file per section, following the table of contents of the book.

## Language Policy

- **All project content must be in English**: source code, comments, commit messages and documentation.
- **Human conversations in OpenCode remain in French**.

## Version Control

This project uses **Jujutsu** (`jj`) for version control.

## Versioned Files

- Do not commit input PDF files or the Markdown output of a conversion.
- Two or three Creative Commons books are the exception. Their source PDF and converted Markdown are committed as examples for the project.
- Declare these exceptions in `.gitignore`.

## Secrets

- Secrets are declared in `fnox.toml`. Personal provider paths live in the git-ignored `fnox.local.toml`, copied from `fnox.local.stephane.toml` by `mise run setup-fnox`.
- A task that needs a secret runs through `fnox exec`, for example `fnox exec --only OPENAI_API_KEY -- scripts/<name>.sh`.
- Scripts read secrets from the environment variables injected by `fnox exec`. A script never calls `gopass` itself.
- Never print a secret: no `echo`, no `set -x`.
- Run `fnox check --all` to verify that every secret resolves.
- Run `mise run betterleaks-scan` before `jj git push`. Run `mise run betterleaks-check` to scan the current change. The configuration is in `.betterleaks.toml`.

## Benchmark Rules

- Record the tool name, its version, the input book and every non-default option for each run.
