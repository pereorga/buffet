# Berkshire Hathaway shareholder letters

Build a single EPUB from the [official shareholder letter archive](https://www.berkshirehathaway.com/letters/letters.html). The table of contents lists the letters by year, oldest first. Prose from both HTML and PDF letters is searchable and reflows to fit the screen. Legacy preformatted text is converted to normal paragraphs, keeping ASCII tables preformatted so hard line breaks do not split sentences mid-line. Oversized layout tables in the HTML letters are flattened or split so Send to Kindle keeps the book reflowable instead of delivering it in a fixed layout (error E016). The PDF converter embeds detected charts, tables, and image-only pages as losslessly optimized PNGs at 180 dpi to preserve labels and column alignment while keeping the EPUB smaller.

With Python 3.10 or later and an internet connection, run:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python download_letters.py
```

The script writes `berkshire-hathaway-letters.epub` in the current directory. Use `--output path/to/letters.epub` to choose another location. A failed download or conversion leaves any existing EPUB in place.
