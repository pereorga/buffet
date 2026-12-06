#!/usr/bin/env python3
"""Download Berkshire Hathaway's shareholder letters as one EPUB."""

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pymupdf
from lxml import etree, html

from pdf_letters import pdf_content

ARCHIVE = "https://www.berkshirehathaway.com/letters/letters.html"
TITLE = "Berkshire Hathaway Shareholder Letters"
DEFAULT_OUTPUT = Path("berkshire-hathaway-letters.epub")
EPUB_NS = "http://www.idpf.org/2007/ops"
XML = '<?xml version="1.0" encoding="UTF-8"?>'
CSS = """
body { margin: 5%; line-height: 1.4; }
img { max-width: 100%; }
figure { margin: 1em 0; text-align: center; }
pre { white-space: pre-wrap; font-size: 0.85em; }
table { border-collapse: collapse; max-width: 100%; }
td, th { padding: 0.2em; vertical-align: top; }
.center { text-align: center; }
"""
HTML_TAGS = {
    "a",
    "b",
    "blockquote",
    "br",
    "caption",
    "code",
    "col",
    "colgroup",
    "dd",
    "div",
    "dl",
    "dt",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "s",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
}
HTML_ATTRIBUTES = {
    "a": {"href", "name"},
    "col": {"span"},
    "colgroup": {"span"},
    "img": {"src", "alt"},
    "li": {"value"},
    "ol": {"start"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan", "scope"},
}
IMAGE_TYPES = {"image/gif": "gif", "image/jpeg": "jpg", "image/png": "png"}
TABLE_CHAR_LIMIT = 18000


def table_rows(table):
    return table.xpath("./tr | ./tbody/tr | ./thead/tr | ./tfoot/tr")


def table_columns(table):
    return max((len(row.xpath("./td | ./th")) for row in table_rows(table)), default=0)


def unwrap_table(table):
    parent = table.getparent()
    position = parent.index(table)
    blocks = []
    for row in table_rows(table):
        cells = row.xpath("./td | ./th")
        block = etree.Element("div")
        if cells:
            cell = cells[0]
            if cell.text:
                block.text = cell.text
            for child in list(cell):
                cell.remove(child)
                block.append(child)
        blocks.append(block)
    parent.remove(table)
    for offset, block in enumerate(blocks):
        parent.insert(position + offset, block)


def split_table(table, limit):
    rows = table_rows(table)
    chunks = []
    chunk = []
    size = 0
    for row in rows:
        length = len(row.text_content())
        if chunk and size + length > limit:
            chunks.append(chunk)
            chunk = []
            size = 0
        chunk.append(row)
        size += length
    if chunk:
        chunks.append(chunk)
    if len(chunks) < 2:
        return False

    parent = table.getparent()
    position = parent.index(table)
    for row in rows:
        row.getparent().remove(row)
    parent.remove(table)
    for offset, chunk in enumerate(chunks):
        split = etree.Element("table")
        for row in chunk:
            split.append(row)
        parent.insert(position + offset, split)
    return True


def reflow_tables(root, limit=TABLE_CHAR_LIMIT):
    while True:
        large = [
            table for table in root.iter("table") if len(table.text_content()) > limit
        ]
        if not large:
            return
        table = large[0]
        if table_columns(table) <= 1:
            unwrap_table(table)
        elif not split_table(table, limit):
            print(
                f"Warning: table exceeds {limit} characters and cannot be split",
                file=sys.stderr,
            )
            return


def download(url):
    request = Request(url, headers={"User-Agent": "BerkshireLettersEPUB/1.0"})
    with urlopen(request, timeout=60) as response:
        return response.read(), response.geturl(), response.headers.get_content_type()


def parse_html(data):
    try:
        markup = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        markup = data.decode("windows-1252", errors="replace")
    markup = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", markup)
    return html.document_fromstring(markup)


def archive_letters():
    data, url, _ = download(ARCHIVE)
    letters = {}
    for anchor in parse_html(data).xpath("//a[@href]"):
        label = anchor.text_content().strip()
        if re.fullmatch(r"[0-9]{4}", label):
            letters[int(label)] = urljoin(url, anchor.get("href"))
    if not letters:
        raise ValueError(f"No year links found at {url}")
    return sorted(letters.items())


def fetch_letter(year, url):
    data, url, _ = download(url)
    if data.startswith(b"%PDF-"):
        return data, url

    document = parse_html(data)
    title = document.xpath("string(/html/head/title)").casefold()
    if "important note" in title:
        alternatives = {}
        for anchor in document.xpath("//a[@href]"):
            if str(year) in anchor.text_content():
                target = urljoin(url, anchor.get("href"))
                suffix = Path(urlsplit(target).path).suffix.lower()
                alternatives[suffix] = target
        target = alternatives.get(".html") or alternatives.get(".pdf")
        if not target:
            raise ValueError(f"No letter found at {url}")
        data, url, _ = download(target)
        if data.startswith(b"%PDF-"):
            return data, url
        if target == alternatives.get(".pdf"):
            raise ValueError(f"Expected a PDF at {url}")
        document = parse_html(data)
    return document, url


def xhtml(title, content, head=""):
    return (
        f'{XML}\n<html xmlns="http://www.w3.org/1999/xhtml" '
        f'xmlns:epub="{EPUB_NS}" lang="en" xml:lang="en">'
        f"<head><title>{escape(title)}</title>{head}</head>"
        f"<body>{content}</body></html>"
    )


class Book:
    def __init__(self, archive):
        self.archive = archive
        self.manifest = []
        self.spine = []
        self.chapters = []

    def add(self, path, data, media_type, properties=""):
        identifier = f"item{len(self.manifest) + 1}"
        attributes = f' properties="{properties}"' if properties else ""
        self.manifest.append(
            f'<item id="{identifier}" href="{path}" '
            f'media-type="{media_type}"{attributes}/>'
        )
        self.archive.writestr(f"EPUB/{path}", data)
        return identifier

    def add_chapter(self, year, content):
        path = f"{year}.xhtml"
        stylesheet = '<link rel="stylesheet" href="letters.css" type="text/css"/>'
        page = xhtml(str(year), f"<h1>{year}</h1>{content}", stylesheet)
        identifier = self.add(path, page, "application/xhtml+xml")
        self.spine.append(f'<itemref idref="{identifier}"/>')
        self.chapters.append((year, path))

    def add_html(self, year, document, url):
        body = document.find("body")
        if body is None or not body.text_content().strip():
            raise ValueError(f"Empty HTML letter at {url}")

        for element in body.xpath(
            ".//comment() | .//style | .//script | .//iframe | .//object | "
            ".//embed | .//form | .//noscript"
        ):
            element.drop_tree()

        body.tag = "div"
        for element in list(body.iter()):
            centered = element.tag == "center" or element.get("align") == "center"
            element.tag = {"center": "div", "font": "span"}.get(
                element.tag, element.tag
            )
            if element.tag not in HTML_TAGS:
                element.drop_tag()
                continue
            allowed = HTML_ATTRIBUTES.get(element.tag, set()) | {"id", "title"}
            for name in list(element.attrib):
                if name not in allowed:
                    del element.attrib[name]
            if centered:
                element.set("class", "center")
            if element.tag == "a":
                name = element.attrib.pop("name", "")
                if name and not element.get("id"):
                    element.set("id", name)
                href = element.get("href", "")
                if href and not href.startswith("#"):
                    target = urljoin(url, href)
                    if urlsplit(target).scheme in {"http", "https", "mailto"}:
                        element.set("href", target)
                    else:
                        del element.attrib["href"]
            if element.tag == "img":
                source = element.get("src")
                if not source:
                    element.drop_tree()
                    continue
                data, image_url, media_type = download(urljoin(url, source))
                extension = IMAGE_TYPES.get(media_type)
                if not extension:
                    raise ValueError(
                        f"Unsupported image type {media_type} at {image_url}"
                    )
                image_path = f"image-{len(self.manifest) + 1}.{extension}"
                self.add(image_path, data, media_type)
                element.set("src", image_path)
                element.set("alt", element.get("alt", ""))

        reflow_tables(body)
        content = html.tostring(body, method="xml", encoding="unicode")
        self.add_chapter(year, content)

    def add_pdf(self, year, data):
        def add_image(page, number, png):
            path = f"{year}-{page}-{number}.png"
            self.add(path, png, "image/png")
            return path

        with pymupdf.open(stream=data, filetype="pdf") as document:
            content = "".join(pdf_content(document, add_image))
        if not content:
            raise ValueError(f"Empty PDF for {year}")
        self.add_chapter(year, content)

    def finish(self):
        links = "".join(
            f'<li><a href="{path}">{year}</a></li>' for year, path in self.chapters
        )
        nav = f'<nav epub:type="toc" id="toc"><h1>{TITLE}</h1><ol>{links}</ol></nav>'
        self.add("nav.xhtml", xhtml("Contents", nav), "application/xhtml+xml", "nav")
        modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.archive.writestr(
            "EPUB/package.opf",
            f"""{XML}
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="book-id">urn:uuid:{uuid4()}</dc:identifier>
    <dc:title>{TITLE}</dc:title>
    <dc:creator>Berkshire Hathaway Inc.</dc:creator>
    <dc:language>en</dc:language>
    <dc:source>{escape(ARCHIVE)}</dc:source>
    <meta property="dcterms:modified">{modified}</meta>
  </metadata>
  <manifest>{"".join(self.manifest)}</manifest>
  <spine>{"".join(self.spine)}</spine>
</package>""",
        )


def build_epub(output):
    letters = archive_letters()
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, suffix=".epub", delete=False) as file:
        temporary = Path(file.name)
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
            archive.writestr("mimetype", "application/epub+zip", ZIP_STORED)
            archive.writestr(
                "META-INF/container.xml",
                f"""{XML}
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="EPUB/package.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>""",
            )
            book = Book(archive)
            book.add("letters.css", CSS, "text/css")
            for year, url in letters:
                print(f"Downloading {year}: {url}", file=sys.stderr)
                letter, source = fetch_letter(year, url)
                if isinstance(letter, bytes):
                    book.add_pdf(year, letter)
                else:
                    book.add_html(year, letter, source)
            book.finish()
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return len(letters)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"output EPUB path (default: {DEFAULT_OUTPUT})",
    )
    args = parser.parse_args()
    try:
        count = build_epub(args.output)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Could not create EPUB: {error}\n")
    print(f"Wrote {count} letters to {args.output}")


if __name__ == "__main__":
    main()
