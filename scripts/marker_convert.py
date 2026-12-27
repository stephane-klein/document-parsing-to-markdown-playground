#!/usr/bin/env python3
"""Run marker_single with a workaround for blank pages in fast mode.

Marker 2.2.1 leaves `page.children` as None for a page without detected
blocks in the Indra path. SectionHeaderProcessor then fails on
`for block in page.children`. Remove this wrapper when Marker fixes it.
"""

from marker.builders.document import DocumentBuilder
from marker.scripts.convert_single import convert_single_cli

_original_call = DocumentBuilder.__call__


def _call(self, *args, **kwargs):
    document = _original_call(self, *args, **kwargs)
    for page in document.pages:
        if page.children is None:
            page.children = []
    return document


DocumentBuilder.__call__ = _call

if __name__ == "__main__":
    convert_single_cli()
