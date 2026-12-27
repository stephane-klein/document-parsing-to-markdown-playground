# Agent Instructions

## Project Context

This repository is a benchmark playground for document parsing tools.
It evaluates how these tools convert PDF books to Markdown. The results will
guide the book conversion pipeline of
[sklein-bibliography-corpus-indexer](https://github.com/stephane-klein/sklein-bibliography-corpus-indexer).

The repository is at the announcement stage. It is almost empty, and the
benchmark protocol is not written yet. Read [README.md](./README.md) for the
goal.

## Expected Output

A good conversion produces Markdown that:

- uses one consistent style for the title, headings, quotes, footnotes and
  paragraphs;
- contains no useless pages (cover, colophon, running headers and footers) and
  no table of contents pages;
- keeps images as separate extracted files;
- is split into one file per section, following the table of contents of the
  book.

## Language Policy

- **All project content must be in English**: source code, comments, commit
  messages and documentation.
- **Human conversations in OpenCode remain in French**.

## Version Control

This project uses **Jujutsu** (`jj`) for version control.

## Versioned Files

- Do not commit input PDF files or the Markdown output of a conversion.
- Two or three Creative Commons books are the exception. Their source PDF and
  converted Markdown are committed as examples for the project.
- Declare these exceptions in `.gitignore`.

## Secrets

- Secrets are declared in `fnox.toml`. Personal provider paths live in the
  git-ignored `fnox.local.toml`, copied from `fnox.local.stephane.toml` by
  `mise run setup-fnox`.
- A task that needs a secret runs through `fnox exec`, for example
  `fnox exec --only OPENAI_API_KEY -- scripts/<name>.sh`.
- Scripts read secrets from the environment variables injected by `fnox exec`.
  A script never calls `gopass` itself.
- Never print a secret: no `echo`, no `set -x`.
- Run `fnox check --all` to verify that every secret resolves.
- Run `mise run betterleaks-scan` before `jj git push`. Run
  `mise run betterleaks-check` to scan the current change. The configuration is
  in `.betterleaks.toml`.

## Benchmark Rules

- Start with [Docling](https://docling.ai). The other candidates are listed on
  the [Docling benchmarks](https://docling.ai/benchmarks/) page.
- Record the tool name, its version, the input book and every non-default
  option for each run.
