#!/usr/bin/env python3
"""Run marker_single with the project's processors and blank-page workaround.

Marker 2.2.1 leaves `page.children` as None for a page without detected
blocks in the Indra path. SectionHeaderProcessor then fails on
`for block in page.children`. Remove this wrapper when Marker fixes it.
"""

import os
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


def _wrap_section_header_blockquote():
    from marker.schema.blocks.sectionheader import SectionHeader

    original = SectionHeader.assemble_html

    def assemble_html(
        self, document, child_blocks, parent_structure, block_config=None
    ):
        html = original(self, document, child_blocks, parent_structure, block_config)
        if getattr(self, "blockquote", False) and html:
            level = getattr(self, "blockquote_level", 1) or 1
            return f"{'<blockquote>' * level}{html}{'</blockquote>' * level}"
        return html

    SectionHeader.assemble_html = assemble_html


def _use_improved_processors():
    if "--processors" in sys.argv or "--converter_cls" in sys.argv:
        return

    from marker.converters.pdf import PdfConverter

    use_llm = os.environ.get("MARKER_LLM_QUOTES") == "1"
    if use_llm:
        from marker_llm_quotes import ContextualBlockquoteProcessor

    classes = []
    for cls in PdfConverter.default_processors:
        if cls is BlockquoteProcessor:
            classes.append(ImprovedBlockquoteProcessor)
            if use_llm:
                classes.append(ContextualBlockquoteProcessor)
        else:
            classes.append(cls)

    sys.argv += [
        "--processors",
        ",".join(f"{cls.__module__}.{cls.__qualname__}" for cls in classes),
    ]


def _arg_value(name):
    for index, arg in enumerate(sys.argv):
        if arg == name and index + 1 < len(sys.argv):
            return sys.argv[index + 1]
        if arg.startswith(f"{name}="):
            return arg.split("=", 1)[1]
    return None


def _write_llm_record():
    if os.environ.get("MARKER_LLM_QUOTES") != "1":
        return
    output_dir = _arg_value("--output_dir")
    if not output_dir or len(sys.argv) < 2:
        return

    from marker_llm_quotes import write_run_record

    try:
        write_run_record(output_dir, sys.argv[1])
    except Exception as error:
        print(f"marker-llm: could not write run record: {error}", file=sys.stderr)


if __name__ == "__main__":
    from marker.schema.blocks.inlinemath import InlineMath
    from marker.schema.blocks.text import Text

    _wrap_blockquote_html(Text)
    _wrap_blockquote_html(InlineMath)
    _wrap_section_header_blockquote()
    _use_improved_processors()
    try:
        convert_single_cli()
    finally:
        _write_llm_record()
