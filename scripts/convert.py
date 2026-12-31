# /// script
# requires-python = ">=3.12,<3.15"
# dependencies = [
#     "numpy>=2,<3",
#     "pdfplumber>=0.11,<1",
#     "Pillow>=11,<14",
#     "pypdf>=6,<7",
#     "reportlab>=4,<5",
# ]
# ///
"""Create a searchable reading copy for Apple Preview on macOS."""
import argparse
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile

import numpy as np
import pdfplumber
from PIL import Image, ImageFilter
from pypdf import PdfReader, PdfWriter
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas


def needs_conversion(page):
    # A searchable scan can already have invisible text over the page image.
    # The 65% threshold is a heuristic. Overlapping images count more than once.
    image_area = sum(abs(obj["width"] * obj["height"]) for obj in page.images)
    return image_area >= 0.65 * page.width * page.height or not page.chars


def prepare(source, folder, number):
    # Render the visible page once so Vision and the PDF paths share the same
    # geometry. The 2,100-pixel limit bounds the work for large originals.
    prefix = folder / str(number)
    subprocess.run(["pdftoppm", "-cropbox", "-f", str(number), "-l", str(number),
                    "-singlefile", "-scale-to", "2100", "-png",
                    str(source), str(prefix)], check=True)
    path = prefix.with_suffix(".png")
    with Image.open(path) as image:
        colour = image.convert("RGB")
    grey = colour.convert("L")
    width, height = grey.size
    # Estimate the paper brightness from nearby light pixels. Working at a
    # smaller scale smooths out fine print while retaining broad shadows.
    small = grey.resize((max(1, width // 10), max(1, height // 10)))
    paper = small.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(2))
    background = np.asarray(paper.resize(grey.size), dtype=np.int16)
    # The floor of 192 keeps dark regions such as solid diagram fills from
    # being mistaken for paper.
    background = np.maximum(background, 192)
    # Signed subtraction avoids wraparound.
    ink = background - np.asarray(grey)
    # Suppress faint noise and reduce neutral pixels to paper plus 12 greys.
    levels = np.clip(np.rint((ink - 6) / 12), 0, 12).astype(np.uint8)
    result = np.repeat((255 - levels * 21)[..., None], 3, axis=2)
    # Coloured pixels keep their own colour, brightened by the same amount as
    # the paper. Coarse steps of 32 limit noise and the number of fill colours.
    rgb = np.asarray(colour, dtype=np.float32) * (255 / background)[..., None]
    rgb = np.clip(rgb, 0, 255)
    coloured = np.ptp(rgb, axis=2) >= 40
    result[coloured] = np.minimum(np.rint(rgb[coloured] / 32) * 32, 255)
    Image.fromarray(result.astype(np.uint8)).save(path)
    return path


def draw_scan(canvas, path, width, height):
    # Preview recolours PDF paths. Group adjacent pixels into horizontal runs.
    with Image.open(path) as image:
        pixels = np.asarray(image.convert("RGB"), dtype=np.int32)
    codes = pixels[..., 0] << 16 | pixels[..., 1] << 8 | pixels[..., 2]
    rows, columns = codes.shape
    canvas.saveState()
    canvas.scale(width / columns, height / rows)
    paths = {}
    counts = {}

    def flush(code):
        canvas.setFillColorRGB((code >> 16) / 255, (code >> 8 & 255) / 255,
                               (code & 255) / 255)
        canvas.drawPath(paths.pop(code), stroke=0, fill=1)
        del counts[code]

    for y, row in enumerate(codes):
        edges = np.flatnonzero(np.diff(row, prepend=-1, append=-1))
        for left, right in zip(edges, edges[1:]):
            code = int(row[left])
            # Leave paper unpainted so Preview can supply its own background.
            if code == 0xFFFFFF:
                continue
            if code not in paths:
                paths[code] = canvas.beginPath()
                counts[code] = 0
            # Image rows start at the top. PDF coordinates start at the bottom.
            paths[code].rect(int(left), rows - y - 1, int(right - left), 1)
            counts[code] += 1
            # Flush each colour in batches to bound the size of individual paths.
            if counts[code] == 500:
                flush(code)
    for code in list(paths):
        flush(code)
    canvas.restoreState()


def rebuild(page, path, number):
    # Poppler already applied the page rotation when producing the PNG.
    # A quarter turn swaps the dimensions of the new, upright PDF page.
    width, height = map(float, (page.cropbox.width, page.cropbox.height))
    if page.rotation % 180:
        width, height = height, width
    data = io.BytesIO()
    canvas = Canvas(data, pagesize=(width, height), pageCompression=1)
    draw_scan(canvas, path, width, height)
    lines = json.loads(Path(str(path) + ".json").read_bytes())
    lost = 0
    for line in lines:
        raw = line["text"]
        # The built-in Helvetica font uses WinAnsi encoding. Count omissions
        # from the search layer so they can be reported for each page.
        value = raw.encode("cp1252", "ignore").decode("cp1252").strip()
        lost += len(raw.strip()) - len(value)
        x, y, w, h = line["box"]
        # Vision gives fractions of the page. Estimate the font size and
        # baseline from the line height, allowing space for descenders.
        size = height * h * 0.86
        if not value or size <= 0 or w <= 0:
            continue
        text = canvas.beginText(x * width, (y + h * 0.18) * height)
        text.setFont("Helvetica", size)
        # PDF rendering mode 3 makes the text searchable without painting it.
        # Fit the line to its original width to align search highlights.
        text.setTextRenderMode(3)
        text.setHorizScale(100 * width * w / stringWidth(value, "Helvetica", size))
        text.textOut(value)
        canvas.drawText(text)
    canvas.showPage()
    canvas.save()
    print(f"Page {number}: {len(lines)} OCR lines, {lost} unsupported characters")
    return PdfReader(data).pages[0]


def convert(source, target, folder, force):
    reader = PdfReader(source)
    if reader.is_encrypted or not reader.pages:
        raise SystemExit("Supply an unlocked PDF containing at least one page.")
    scans = {}
    with pdfplumber.open(source) as document:
        for number, page in enumerate(document.pages, 1):
            if force or needs_conversion(page):
                scans[number] = prepare(source, folder, number)
            page.close()
    if scans:
        # Start Swift once for the whole batch. Each numbered PNG gets a
        # matching .png.json file, so digital pages can stay in their slots.
        swift = Path(__file__).with_name("recognise.swift")
        subprocess.run(["swift", "-module-cache-path", str(folder / "modules"),
                        str(swift), *map(str, scans.values())], check=True)
    writer = PdfWriter()
    for number, page in enumerate(reader.pages, 1):
        if number in scans:
            page = rebuild(page, scans[number], number)
        else:
            print(f"Page {number}: retained digital content")
        writer.add_page(page)
    result = folder / "result.pdf"
    writer.write(result)
    check = PdfReader(result)
    if len(check.pages) != len(reader.pages):
        raise ValueError("Page count changed")
    empty = [i for i, page in enumerate(check.pages, 1) if not page.extract_text().strip()]
    if empty:
        print("Pages without searchable text:", empty)
    # The temporary folder shares the destination filesystem. A hard link
    # exposes the complete file atomically and fails if the name is now taken.
    os.link(result, target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rebuild-all", action="store_true", help="Treat every page as a scan")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".pdf" or os.path.lexists(args.output):
        parser.error("Choose an unused output filename ending in .pdf")
    with tempfile.TemporaryDirectory(dir=args.output.parent) as scratch:
        convert(args.input.resolve(strict=True), args.output, Path(scratch), args.rebuild_all)
