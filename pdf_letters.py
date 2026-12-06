"""Extract reflowable prose and preserve graphics from shareholder-letter PDFs."""

import re
from dataclasses import dataclass
from io import BytesIO
from itertools import pairwise
from statistics import median
from xml.sax.saxutils import escape

import pymupdf
from PIL import Image, ImageChops

XML_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
DOT_LEADER = re.compile(r"\.(?:\s*\.){3}")


@dataclass
class Line:
    box: pymupdf.Rect
    baseline: float
    size: float
    text: str
    markup: str
    bold: bool
    columns: bool


def extract_lines(page):
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    lines = []
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            spans = line["spans"]
            if not spans:
                continue
            size = max(span["size"] for span in spans)
            parts = []
            markup = []
            columns = False
            right = None
            for span in spans:
                chars = span["chars"]
                for char in chars:
                    if char["c"].isspace():
                        continue
                    left = char["bbox"][0]
                    columns |= right is not None and left - right > 1.35 * size
                    right = char["bbox"][2]
                text = XML_CONTROLS.sub("", "".join(char["c"] for char in chars))
                parts.append(text)
                formatted = escape(text)
                if span["flags"] & pymupdf.TEXT_FONT_ITALIC:
                    formatted = f"<em>{formatted}</em>"
                if span["flags"] & pymupdf.TEXT_FONT_BOLD:
                    formatted = f"<strong>{formatted}</strong>"
                markup.append(formatted)
            text = "".join(parts).strip()
            if text:
                lines.append(
                    Line(
                        pymupdf.Rect(line["bbox"]),
                        spans[0]["origin"][1],
                        size,
                        text,
                        "".join(markup).strip(),
                        all(span["flags"] & pymupdf.TEXT_FONT_BOLD for span in spans),
                        columns or bool(DOT_LEADER.search(text)),
                    )
                )
    return sorted(lines, key=lambda line: (line.baseline, line.box.x0))


def group_rows(lines):
    rows = []
    for line in lines:
        if not rows or line.baseline - rows[-1][0].baseline > 2:
            rows.append([])
        rows[-1].append(line)
    for row in rows:
        row.sort(key=lambda line: line.box.x0)
    return rows


def table_regions(rows):
    group = []
    for row in rows:
        first = row[0]
        columns = any(line.columns for line in row) or any(
            right.box.x0 - left.box.x1 > 1.35 * first.size
            for left, right in pairwise(row)
        )
        if group and (
            not columns or first.baseline - group[-1][0].baseline > 2.2 * first.size
        ):
            if len(group) >= 2:
                yield union(line.box for items in group for line in items)
            group = []
        if columns:
            group.append(row)
    if len(group) >= 2:
        yield union(line.box for row in group for line in row)


def union(boxes):
    result = pymupdf.Rect()
    for box in boxes:
        result |= box
    return result


def figures(page, lines, rows):
    drawings = page.get_drawings()
    images = [pymupdf.Rect(item["bbox"]) for item in page.get_image_info()]
    vectors = page.cluster_drawings(drawings=drawings, x_tolerance=10, y_tolerance=10)
    if not lines and (images or drawings):
        return [page.rect]

    merged = []
    for bounds, padding in [
        *((box, 0) for box in images),
        *((box, 18) for box in vectors),
        *((box, 0) for box in table_regions(rows)),
    ]:
        if bounds.width < 36 or bounds.height < 18:
            continue
        if lines and (bounds & page.rect).get_area() > 0.9 * page.rect.get_area():
            continue
        # Pick up axis labels and other short text close to a figure.
        nearby = bounds + (-padding, -padding, padding, padding)
        labels = [
            line.box
            for line in lines
            if bounds.contains((line.box.tl + line.box.br) / 2)
            or (len(line.text) <= 30 and nearby.contains(line.box))
        ]
        region = union([bounds, *labels]) + (-2, -2, 2, 2)
        overlapping = [box for box in merged if region.intersects(box)]
        for box in overlapping:
            merged.remove(box)
        merged.append(union([region, *overlapping]) & page.rect)

    return merged


def paragraph_markup(lines):
    parts = [lines[0].markup.replace("\u00ad", "")]
    for previous, line in pairwise(lines):
        if not (
            previous.text.endswith(("-", "\u00ad"))
            or line.text.startswith((",", ".", ";", ":", "!", "?"))
        ):
            parts.append(" ")
        parts.append(line.markup.replace("\u00ad", ""))
    return "".join(parts)


def encode_png(image, dpi):
    grayscale = image.convert("L")
    if not ImageChops.difference(image, grayscale.convert("RGB")).getbbox():
        image = grayscale
    elif image.getcolors(256) is not None:
        image = image.quantize(dither=Image.Dither.NONE)

    output = BytesIO()
    image.save(output, format="PNG", optimize=True, dpi=dpi)
    return output.getvalue()


def page_items(page, add_image):
    # Text and graphics coordinates are unrotated in PyMuPDF.
    page.set_rotation(0)
    rows = group_rows(extract_lines(page))
    lines = [
        line
        for row in rows
        for line in row
        if not (
            len(row) == 1
            and re.fullmatch(r"[0-9]{1,3}", line.text)
            and (
                line.baseline < 0.08 * page.rect.height
                or line.baseline > 0.92 * page.rect.height
            )
        )
    ]
    regions = figures(page, lines, rows)
    prose = [
        line
        for line in lines
        if not any(box.contains((line.box.tl + line.box.br) / 2) for box in regions)
    ]
    body_size = median(line.size for line in prose) if prose else 0
    items = [(line.baseline, line) for line in prose]
    items.extend((region.y0, region) for region in regions)
    number = 0
    for _, item in sorted(items, key=lambda item: item[0]):
        if isinstance(item, pymupdf.Rect):
            number += 1
            label = f"Figure or table from PDF page {page.number + 1}"
            if item == page.rect:
                label = f"PDF page {page.number + 1}"
            pixmap = page.get_pixmap(clip=item, dpi=180)
            image = Image.frombytes(
                "RGB", (pixmap.width, pixmap.height), pixmap.samples
            )
            path = add_image(
                page.number + 1, number, encode_png(image, (pixmap.xres, pixmap.yres))
            )
            yield f'<figure><img src="{path}" alt="{label}"/></figure>'
            continue

        heading = len(item.text) < 105 and (item.bold or item.size > 1.15 * body_size)
        if heading:
            yield f"<h2>{item.markup}</h2>"
        elif re.fullmatch(r"(?:\*\s*){3,}", item.text):
            yield "<hr/>"
        else:
            yield item


def pdf_content(document, add_image):
    paragraph = []
    for page in document:
        for index, item in enumerate(page_items(page, add_image)):
            if isinstance(item, str):
                if paragraph:
                    yield f"<p>{paragraph_markup(paragraph)}</p>"
                    paragraph = []
                yield item
                continue
            if paragraph:
                previous = paragraph[-1]
                if index == 0:
                    separated = previous.text.rstrip("\"'”’)]").endswith(
                        (".", "!", "?", ":")
                    )
                else:
                    separated = item.baseline - previous.baseline > 1.5 * max(
                        item.size, previous.size
                    )
                if (
                    separated
                    or item.box.x0 - previous.box.x0 > max(9, item.size)
                    or abs(item.size - previous.size) > 1.5
                ):
                    yield f"<p>{paragraph_markup(paragraph)}</p>"
                    paragraph = []
            paragraph.append(item)
    if paragraph:
        yield f"<p>{paragraph_markup(paragraph)}</p>"
