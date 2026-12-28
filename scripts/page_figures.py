"""Find the figures of a page and cut them from the page image."""

import pypdfium2.raw as pdfium_c

from page_text import markdown_to_text, words

_IMAGES = [pdfium_c.FPDF_PAGEOBJ_IMAGE]
_DRAWINGS = [pdfium_c.FPDF_PAGEOBJ_PATH, pdfium_c.FPDF_PAGEOBJ_SHADING]
_GAP = 6


def _boxes(page, kinds, depth):
    # PDFium gives positions from the media box, but the image starts at the crop box.
    x0, y0, x3, y3 = page.get_cropbox()
    width, height = x3 - x0, y3 - y0
    boxes = []
    for item in page.get_objects(filter=kinds, max_depth=depth):
        left, bottom, right, top = item.get_bounds()
        left, right = max(left - x0, 0), min(right - x0, width)
        bottom, top = max(bottom - y0, 0), min(top - y0, height)
        if right > left and top > bottom:
            if (right - left) * (top - bottom) <= 0.65 * width * height:
                boxes.append([left, bottom, right, top])
    return boxes


def _touch(a, b):
    return (
        a[0] - _GAP <= b[2]
        and b[0] - _GAP <= a[2]
        and a[1] - _GAP <= b[3]
        and b[1] - _GAP <= a[3]
    )


def _merge(boxes):
    merged = []
    for box in boxes:
        while True:
            other = next((item for item in merged if _touch(item, box)), None)
            if other is None:
                break
            merged.remove(other)
            box = [
                min(box[0], other[0]),
                min(box[1], other[1]),
                max(box[2], other[2]),
                max(box[3], other[3]),
            ]
        merged.append(box)
    return merged


def _is_table(page, box, written):
    """A drawing is a table when the model wrote most of its words."""
    x0, y0 = page.get_cropbox()[:2]
    textpage = page.get_textpage()
    text = textpage.get_text_bounded(
        box[0] + x0, box[1] + y0, box[2] + x0, box[3] + y0
    )
    textpage.close()
    inside = words(text)
    return bool(inside) and sum(word in written for word in inside) > len(inside) / 2


def figure_boxes(page, markdown):
    """Return the boxes for the figures of the page, from top to bottom.

    Return an empty list when the boxes are not sure. Then keep the image of the
    whole page. This is always the case in a scan.
    """
    wanted = markdown.count("](figure)")
    if not wanted:
        return []
    width, height = page.get_size()
    area = width * height
    images = [
        box
        for box in _merge(_boxes(page, _IMAGES, 1))
        if (box[2] - box[0]) * (box[3] - box[1]) >= 0.02 * area
    ]
    written = set(words(markdown_to_text(markdown)))
    drawings = [
        box
        for box in _merge(_boxes(page, _DRAWINGS, 4))
        if (box[2] - box[0]) * (box[3] - box[1]) >= 0.03 * area
        and box[3] - box[1] > 30
        and not any(_touch(box, image) for image in images)
        and not _is_table(page, box, written)
    ]
    found = images + drawings
    if len(found) > 1 and wanted == 1:
        found = [
            [
                min(box[0] for box in found),
                min(box[1] for box in found),
                max(box[2] for box in found),
                max(box[3] for box in found),
            ]
        ]
    if len(found) != wanted:
        return []
    return sorted(found, key=lambda box: (-round(box[3] / 20), box[0]))


def cut_figure(page, box=None, dpi=200):
    """Return the image of a box, or of the whole page without a box."""
    scale = dpi / 72
    image = page.render(scale=scale).to_pil()
    if box is None:
        return image
    height = page.get_size()[1]
    left, bottom, right, top = box
    return image.crop(
        (
            max(0, int((left - 2) * scale)),
            max(0, int((height - top - 2) * scale)),
            min(image.width, int((right + 2) * scale)),
            min(image.height, int((height - bottom + 2) * scale)),
        )
    )
