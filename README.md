# po-extract

OCR-based field extraction from purchase order PDFs. Draw blue boxes
on a marked-up PDF to define a customer template, then drop incoming
POs onto `extract.bat` to append a row to `output.xlsx` — one sheet
per customer.

## Quick start

1. **Mark up a sample PO** in any PDF editor: draw a blue rectangle
   around every field you want to capture. Save it as e.g.
   `Marked up Acme PO.pdf`.
2. **Build the template:** drag that marked-up PDF onto
   `build_template.bat`. Enter the customer name when prompted, then
   name each detected box. Name boxes with words that actually appear
   on the page near them (e.g. `Reason for removal`) — extraction
   uses the name to re-locate the box if the layout shifts.
3. **Extract:** drag any matching customer PO onto `extract.bat`. The
   tool auto-picks the right template by reading the page header,
   extracts each field, and appends a row to `output.xlsx` on a sheet
   named for that customer.

## Layout

```
.
├── build_template.bat      Drag-and-drop template builder
├── extract.bat             Drag-and-drop PO extractor
├── templates/              One folder per customer (auto-created)
│   └── <Customer>/
│       ├── template.json
│       ├── reference/      Un-marked reference pages for alignment
│       └── preview/        Annotated previews of detected boxes
├── output.xlsx             One sheet per customer (auto-created)
└── _internals/
    ├── build_template.py / .exe
    ├── extract.py          / .exe
    ├── build_exe.bat       Rebuild .exes after editing Python
    └── requirements.txt
```

## Rebuilding the .exes

The `.exe` files are gitignored. After editing the Python sources,
run `_internals/build_exe.bat` to rebuild both binaries via
PyInstaller. Requires Python 3.10+ on `PATH`.

## How it works

- **Templates** are authored by detecting blue ink on a marked-up
  PDF, converting each outline into a bounding box, and prompting
  for a field name. Each field stores its bbox and (when possible)
  an `anchor_text` — usually the field name itself — that the
  extractor re-locates on incoming PDFs to correct for layout drift.
- **Extraction** renders the PO at the template's DPI, aligns it to
  the reference pages with ORB+homography, then OCRs each field's
  crop using RapidOCR. A red-ink "RECORDED" stamp on page 1 is
  always captured as the final column.
- **Output** is queued to a `*_pending.jsonl` file first, then
  flushed into the xlsx. If Excel has the workbook open, rows stay
  queued until the next run.
