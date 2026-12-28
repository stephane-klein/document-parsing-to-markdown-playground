"""Read the footnote links of a PDF. They give a free check of the notes.

About one book in three has these links. Never use them to build the Markdown:
the other books have none.
"""

import ctypes
import re

import pypdfium2.raw as pdfium_c

from page_join import text_lines

_NUMBER_RE = re.compile(r"[\[({]?\s*(\d{1,4})\s*[\])}]?\.?")


def _target(pdf, link):
    destination = pdfium_c.FPDFLink_GetDest(pdf.raw, link)
    if not destination:
        return None
    page = pdfium_c.FPDFDest_GetDestPageIndex(pdf.raw, destination)
    flags = [ctypes.c_int(0) for _ in range(3)]
    values = [ctypes.c_float(0) for _ in range(3)]
    pdfium_c.FPDFDest_GetLocationInPage(
        destination, *map(ctypes.byref, flags), *map(ctypes.byref, values)
    )
    if page < 0 or not flags[1].value:
        return None
    return page, values[1].value


def linked_notes(pdf):
    """Return the notes that a link gives, as a list of dictionaries.

    page and note_page are page numbers from 1. number is the printed number.
    text is the first line of the note in the text layer.
    """
    notes, lines = [], {}
    for index in range(len(pdf)):
        page, textpage = pdf[index], None
        position, link = ctypes.c_int(0), pdfium_c.FPDF_LINK()
        while pdfium_c.FPDFLink_Enumerate(
            page.raw, ctypes.byref(position), ctypes.byref(link)
        ):
            box = pdfium_c.FS_RECTF()
            target = _target(pdf, link)
            if not target or not pdfium_c.FPDFLink_GetAnnotRect(
                link, ctypes.byref(box)
            ):
                continue
            note_page, height = target
            # A link to an earlier place goes back from the note to its call.
            if note_page < index or (note_page == index and height >= box.bottom):
                continue
            textpage = textpage or page.get_textpage()
            label = textpage.get_text_bounded(
                box.left - 0.5, box.bottom - 0.5, box.right + 0.5, box.top + 0.5
            )
            number = _NUMBER_RE.fullmatch(label.strip())
            if not number:
                continue
            if note_page not in lines:
                lines[note_page] = text_lines(pdf[note_page])
            start = re.compile(r"\W*" + number.group(1) + r"(?!\d)")
            near = [
                line
                for line in lines[note_page]
                if abs(line["top"] - height) < 25 and start.match(line["text"])
            ]
            if near:
                line = min(near, key=lambda item: abs(item["top"] - height))
                notes.append(
                    {
                        "page": index + 1,
                        "number": number.group(1),
                        "note_page": note_page + 1,
                        "text": line["text"].strip(),
                    }
                )
    return notes
