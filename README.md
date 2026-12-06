# Berkshire Hathaway shareholder letters

Build a single EPUB from the [official shareholder letter archive](https://www.berkshirehathaway.com/letters/letters.html). The table of contents lists the letters by year, oldest first. Prose from both HTML and PDF letters is searchable and reflows to fit the screen. The PDF converter embeds detected charts and tables as separate images to preserve labels and column alignment. Image-only pages are embedded as page images.

With Python 3.10 or later and an internet connection, run:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python download_letters.py
```

The script writes `berkshire-hathaway-letters.epub` in the current directory. Use `--output path/to/letters.epub` to choose another location. A failed download or conversion leaves any existing EPUB in place.
