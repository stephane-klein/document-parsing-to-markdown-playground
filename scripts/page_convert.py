# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["pypdfium2==5.10.1", "pillow==13.0.0", "pyyaml==6.0.5"]
# ///
"""Convert a PDF book page by page with a vision model.

The `check` subcommand prints page counts, the book kind and the number of
linked notes for every PDF in inputs/. It makes no model call.
"""

import argparse
from pathlib import Path

import pypdfium2 as pdfium

from page_links import linked_notes
from page_text import is_scanned

ROOT = Path(__file__).resolve().parent.parent
INPUTS = ROOT / "inputs"


def iter_pdfs():
    return sorted(INPUTS.glob("*.pdf"))


def check(args):
    print("name\tpages\tkind\tlinked_notes")
    for path in iter_pdfs():
        pdf = pdfium.PdfDocument(str(path))
        try:
            kind = "scan" if is_scanned(pdf) else "digital"
            notes = len(linked_notes(pdf))
            print(f"{path.name}\t{len(pdf)}\t{kind}\t{notes}")
        finally:
            pdf.close()


def main():
    parser = argparse.ArgumentParser(
        description="Convert a PDF book page by page with a vision model."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    check_parser = subparsers.add_parser(
        "check",
        help="Check the page modules on every input PDF, without any model call",
    )
    check_parser.set_defaults(func=check)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
