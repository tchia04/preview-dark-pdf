# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Claude Code skill that turns scanned PDFs into searchable reading copies that work with Apple Preview's "Use Dark Appearance for PDF". It runs on macOS only. `SKILL.md` is the skill definition and user documentation; `README.md` is a symlink to it, so edit `SKILL.md`. `agents/openai.yaml` holds the Codex interface text and should stay consistent with the `SKILL.md` description.

## Commands

Requires `uv`, Poppler's `pdftoppm` (both from Homebrew) and `swift` (Apple Command Line Tools).

```sh
# Convert (the output path must not already exist)
uv run --locked --script scripts/convert.py "/path/to/input.pdf" "/path/to/output.pdf"

# Treat every page as a scan
uv run --locked --script scripts/convert.py --rebuild-all input.pdf output.pdf

# Regenerate the lockfile after changing the inline dependencies in convert.py
uv lock --script scripts/convert.py

# Type-check the OCR helper
swiftc -typecheck scripts/recognise.swift
```

Add `--offline` before `--locked` to run from a populated uv cache. If the sandbox blocks the uv cache or Apple Vision, retry through the normal permission prompt.

There is no build step, linter or test suite. Verify a change by converting a sample PDF and following the "Verify" section of `SKILL.md`.

## Architecture

`scripts/convert.py` drives the pipeline:

1. `needs_conversion` picks the pages to rebuild: no text, or images covering at least 65% of the page. Other pages are copied through unchanged.
2. `prepare` renders each picked page to a PNG with `pdftoppm`, flattens the paper to white and quantises ink and colour.
3. `recognise.swift` runs once for all those PNGs and writes Apple Vision results to `<page>.png.json`.
4. `rebuild` draws the pixels as filled vector paths (`draw_scan`), then overlays invisible text from the JSON.
5. `convert` assembles the pages, checks the page count and publishes the result with a hard link.

Constraints that span these steps:

- Scans become vector paths because Preview's dark appearance recolours paths. White pixels stay unpainted so Preview supplies the background.
- The JSON contract between Swift and Python is `[{"text", "box": [x, y, w, h]}]`, with the box in page fractions from a bottom-left origin.
- `pdftoppm -cropbox` applies page rotation, so `rebuild` swaps width and height for quarter turns. The rendered image and the rebuilt page must share that geometry, or search highlights drift.
- The text layer uses built-in Helvetica (Windows-1252). Other characters are dropped and counted per page.
- Scratch files live beside the output so that `os.link` stays on one filesystem, is atomic, and never overwrites an existing file.
