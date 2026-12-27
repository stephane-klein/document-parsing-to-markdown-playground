#!/usr/bin/env python3
"""Run marker_single with the project's processors and blank-page workaround.

Marker 2.2.1 leaves `page.children` as None for a page without detected
blocks in the Indra path. SectionHeaderProcessor then fails on
`for block in page.children`. Remove this wrapper when Marker fixes it.
"""

import sys

from marker.builders.document import DocumentBuilder
from marker.processors.blockquote import BlockquoteProcessor
from marker.scripts.convert_single import convert_single_cli

from marker_processors import ImprovedBlockquoteProcessor

_original_call = DocumentBuilder.__call__


def _call(self, *args, **kwargs):
    document = _original_call(self, *args, **kwargs)
    for page in document.pages:
        if page.children is None:
            page.children = []
    return document


DocumentBuilder.__call__ = _call


def _wrap_blockquote_html(block_cls):
    original = block_cls.assemble_html

    def assemble_html(
        self, document, child_blocks, parent_structure, block_config=None
    ):
        html = original(self, document, child_blocks, parent_structure, block_config)
        if self.html and self.blockquote and html:
            prefix = "<blockquote>" * self.blockquote_level
            suffix = "</blockquote>" * self.blockquote_level
            return f"{prefix}{html}{suffix}"
        return html

    block_cls.assemble_html = assemble_html


def _use_improved_processors():
    if "--processors" in sys.argv or "--converter_cls" in sys.argv:
        return

    from marker.converters.pdf import PdfConverter

    classes = [
        ImprovedBlockquoteProcessor if cls is BlockquoteProcessor else cls
        for cls in PdfConverter.default_processors
    ]
    sys.argv += [
        "--processors",
        ",".join(f"{cls.__module__}.{cls.__qualname__}" for cls in classes),
    ]


if __name__ == "__main__":
    from marker.schema.blocks.inlinemath import InlineMath
    from marker.schema.blocks.text import Text

    _wrap_blockquote_html(Text)
    _wrap_blockquote_html(InlineMath)
    _use_improved_processors()
    convert_single_cli()
