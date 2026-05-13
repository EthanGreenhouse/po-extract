"""
Extract fields from a PO PDF, auto-selecting a template by customer name.

Usage:
    extract.exe "Emirates PO.pdf" <templates_dir> output.xlsx

The script OCRs the top portion of page 1, looks for each template's
identifier keywords (case-insensitive), and uses the first match.
"""

import sys
import json
import re
from pathlib import Path
from datetime import datetime

import cv2
import numpy as np
import fitz  # PyMuPDF
from openpyxl import Workbook, load_workbook
from rapidocr_onnxruntime import RapidOCR

_OCR = None


def get_ocr():
    global _OCR
    if _OCR is None:
        _OCR = RapidOCR()
    return _OCR


def align_to_reference(new_bgr, ref_bgr):
    """Warp new_bgr so its content lines up with ref_bgr using ORB features.

    Returns the warped image if alignment succeeds, otherwise the original.
    """
    ref_gray = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2GRAY)
    new_gray = cv2.cvtColor(new_bgr, cv2.COLOR_BGR2GRAY)

    orb = cv2.ORB_create(nfeatures=5000)
    kp_ref, des_ref = orb.detectAndCompute(ref_gray, None)
    kp_new, des_new = orb.detectAndCompute(new_gray, None)
    if des_ref is None or des_new is None or len(kp_ref) < 20 or len(kp_new) < 20:
        return new_bgr

    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = matcher.match(des_ref, des_new)
    if len(matches) < 15:
        return new_bgr
    matches = sorted(matches, key=lambda m: m.distance)
    matches = matches[: max(50, len(matches) // 4)]

    src_pts = np.float32([kp_new[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2)
    dst_pts = np.float32([kp_ref[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2)
    M, _mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
    if M is None:
        return new_bgr

    h, w = ref_bgr.shape[:2]
    aligned = cv2.warpPerspective(
        new_bgr, M, (w, h), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255)
    )
    return aligned


def render_pdf_pages(pdf_path: Path, dpi: int):
    doc = fitz.open(str(pdf_path))
    zoom = dpi / 72.0
    matrix = fitz.Matrix(zoom, zoom)
    pages = []
    for page in doc:
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        pages.append(cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
    doc.close()
    return pages


def ocr_image(img_bgr):
    """Return list of (text, (x_min, y_min, x_max, y_max)) and joined text.

    Groups detections into visual rows by y-center; within a row, words are joined
    with spaces; rows are joined with newlines.
    """
    if img_bgr.size == 0:
        return [], ""
    result, _ = get_ocr()(img_bgr)
    if not result:
        return [], ""

    items = []
    for entry in result:
        box, text, _conf = entry
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        items.append((text, (min(xs), min(ys), max(xs), max(ys))))

    # Group into rows based on vertical overlap.
    items.sort(key=lambda l: l[1][1])
    rows = []
    for item in items:
        _, (_, y_min, _, y_max) = item
        y_center = (y_min + y_max) / 2
        row_height = max(20, y_max - y_min)
        placed = False
        for row in rows:
            _, (_, ry_min, _, ry_max) = row[0]
            r_center = (ry_min + ry_max) / 2
            if abs(y_center - r_center) <= row_height * 0.6:
                row.append(item)
                placed = True
                break
        if not placed:
            rows.append([item])

    # Sort each row left-to-right, then rows top-to-bottom.
    for row in rows:
        row.sort(key=lambda l: l[1][0])
    rows.sort(key=lambda r: r[0][1][1])

    lines = [item for row in rows for item in row]
    rendered_rows = [clean_ocr_text(" ".join(t for t, _ in row)) for row in rows]
    rendered_rows = [r for r in rendered_rows if r]
    joined = " | ".join(rendered_rows)
    return lines, joined


def clean_ocr_text(text: str) -> str:
    """Fix common OCR confusions and missing spaces."""
    # "R0" (letter R + digit 0) misread for "RO" when followed by digits.
    text = re.sub(r"\bR0(?=\d)", "RO", text)
    # Insert space when the recognizer omitted one between lowercase and uppercase.
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    # Add space after comma when the next char isn't whitespace.
    text = re.sub(r",(?=\S)", ", ", text)
    # Collapse spaces inside letter-prefixed ID tokens like "RO5 05868153" -> "RO505868153".
    text = re.sub(
        r"\b[A-Z]+\d+(?:\s+\d+)+\b",
        lambda m: re.sub(r"\s+", "", m.group(0)),
        text,
    )
    # Collapse runs of whitespace.
    text = re.sub(r"\s+", " ", text).strip()
    return text


def find_anchor_y(page_bgr, anchor_text, x_range):
    """Find the y-pixel where anchor_text appears within x_range on a page. Returns None if not found."""
    x_start, x_end = x_range
    strip = page_bgr[:, x_start:x_end]
    lines, _ = ocr_image(strip)
    anchor_lower = anchor_text.lower()
    for text, (_, y_min, _, _) in lines:
        if anchor_lower in text.lower():
            return int(y_min)
    return None


def extract_table_field(pages_bgr, field) -> str:
    x, y, w, h = field["bbox"]
    start_page = field["page"]
    stop_anchor = field["stop_anchor"]
    max_pages = field.get("max_pages", 3)

    chunks = []
    for offset in range(max_pages):
        page_idx = start_page + offset
        if page_idx >= len(pages_bgr):
            break
        img = pages_bgr[page_idx]
        y_top = y if offset == 0 else 0
        x_end = min(img.shape[1], x + w)
        anchor_y = find_anchor_y(img, stop_anchor, (x, x_end))
        if anchor_y is not None and anchor_y > y_top:
            crop = img[y_top:anchor_y, x:x_end]
            _, text = ocr_image(crop)
            chunks.append(text)
            break
        crop = img[y_top:img.shape[0], x:x_end]
        _, text = ocr_image(crop)
        chunks.append(text)
    return "\n".join(c for c in chunks if c)


def extract_red_stamp(page_bgr) -> str:
    """OCR red-ink text on the page (e.g. a 'RECORDED <date>' stamp).

    Approach: build a red-pixel mask, crop a generous box around it, OCR
    that crop with surrounding context, then keep only the OCR'd lines
    whose center actually lies on red pixels.
    """
    hsv = cv2.cvtColor(page_bgr, cv2.COLOR_BGR2HSV)
    lower1 = cv2.inRange(hsv, np.array([0, 60, 60]), np.array([15, 255, 255]))
    lower2 = cv2.inRange(hsv, np.array([165, 60, 60]), np.array([180, 255, 255]))
    mask = cv2.bitwise_or(lower1, lower2)
    if int(cv2.countNonZero(mask)) < 400:
        return ""

    H, W = page_bgr.shape[:2]
    ys, xs = np.where(mask > 0)
    x1, y1 = int(xs.min()), int(ys.min())
    x2, y2 = int(xs.max()), int(ys.max())

    # Wide crop so the OCR recognizer has context around each character.
    pad = 40
    cx1 = max(0, x1 - pad)
    cy1 = max(0, y1 - pad)
    cx2 = min(W, x2 + pad)
    cy2 = min(H, y2 + pad)
    crop = page_bgr[cy1:cy2, cx1:cx2]

    lines, _ = ocr_image(crop)
    if not lines:
        return ""

    # Membership test: keep a line only if its center pixel (in page coords)
    # sits inside the red mask, allowing a small tolerance window.
    check_window = 12
    kept = []
    for text, (lx_min, ly_min, lx_max, ly_max) in lines:
        page_cx = int((lx_min + lx_max) / 2) + cx1
        page_cy = int((ly_min + ly_max) / 2) + cy1
        wy1 = max(0, page_cy - check_window)
        wy2 = min(H, page_cy + check_window)
        wx1 = max(0, page_cx - check_window)
        wx2 = min(W, page_cx + check_window)
        sub = mask[wy1:wy2, wx1:wx2]
        if sub.size and cv2.countNonZero(sub) >= 8:
            kept.append((page_cy, page_cx, text))

    if not kept:
        return ""

    kept.sort(key=lambda b: (round(b[0] / 40), b[1]))
    combined = " ".join(b[2] for b in kept)
    combined = re.sub(r"(\b\d{1,2})(\d{4}\b)", r"\1 \2", combined)
    return combined


def load_reference_pages(template_path: Path, template: dict):
    """Load the un-marked reference page images saved next to the template JSON."""
    ref_dir_name = template.get("reference_dir")
    ref_pages = template.get("reference_pages", [])
    if not ref_dir_name or not ref_pages:
        return None
    ref_dir = template_path.parent / ref_dir_name
    images = []
    for fn in ref_pages:
        path = ref_dir / fn
        if not path.exists():
            return None
        img = cv2.imread(str(path))
        if img is None:
            return None
        images.append(img)
    return images


def find_anchor_on_page(page_bgr, anchor_text: str, cache: dict, page_idx: int):
    """Locate anchor_text on page_bgr. Returns (x, y) of its top-left, or None.
    Caches the page-wide OCR result so each subsequent lookup is free.
    """
    if page_idx not in cache:
        cache[page_idx] = ocr_image(page_bgr)[0]  # list of (text, bbox) tuples
    needle = anchor_text.lower().strip()
    if not needle:
        return None
    for text, (lx_min, ly_min, lx_max, ly_max) in cache[page_idx]:
        if needle in text.lower():
            return int(lx_min), int(ly_min)
    return None


def extract_po(pdf_path: Path, template: dict, reference_pages=None) -> dict:
    pages_bgr = render_pdf_pages(pdf_path, template["dpi"])

    # Run red-stamp detection on the un-aligned page 1 — color matching is
    # cleaner before any warp interpolation.
    stamp_text = ""
    if pages_bgr:
        stamp_text = extract_red_stamp(pages_bgr[0])
        if stamp_text:
            print(f"  Red stamp detected: {stamp_text}")

    if reference_pages:
        aligned_pages = []
        for i, page in enumerate(pages_bgr):
            if i < len(reference_pages):
                print(f"  Aligning page {i + 1} to template ...")
                aligned_pages.append(align_to_reference(page, reference_pages[i]))
            else:
                aligned_pages.append(page)
        pages_bgr = aligned_pages

    page_ocr_cache = {}
    results = {}
    for field in template["fields"]:
        page_idx = field["page"]
        if page_idx >= len(pages_bgr):
            results[field["name"]] = ""
            continue

        if field.get("type") == "table":
            text = extract_table_field(pages_bgr, field)
        else:
            x, y, w, h = field["bbox"]
            img = pages_bgr[page_idx]

            # If the field has an anchor, try to relocate it dynamically.
            anchor_text = field.get("anchor_text")
            anchor_offset = field.get("anchor_offset")
            if anchor_text and anchor_offset:
                pos = find_anchor_on_page(img, anchor_text, page_ocr_cache, page_idx)
                if pos is not None:
                    ax, ay = pos
                    dx, dy = anchor_offset
                    x, y = ax + dx, ay + dy

            pad = 4
            y1 = max(0, y - pad)
            x1 = max(0, x - pad)
            y2 = min(img.shape[0], y + h + pad)
            x2 = min(img.shape[1], x + w + pad)
            crop = img[y1:y2, x1:x2]
            _, text = ocr_image(crop)

        pattern = field.get("pattern")
        if pattern:
            m = re.search(pattern, text)
            if m:
                text = m.group(0)
        results[field["name"]] = text

    # Always last column, regardless of template contents.
    results["recorded_stamp"] = stamp_text
    return results


def append_to_excel(xlsx_path: Path, source_pdf: str, results: dict):
    """Always queue the row, then try to flush queued rows into the xlsx.

    If Excel has the workbook open (file is locked), the row stays in the
    queue and gets flushed the next time the workbook is closed.
    """
    queue_path = xlsx_path.with_name(xlsx_path.stem + "_pending.jsonl")
    row = {
        "source_pdf": source_pdf,
        "extracted_at": datetime.now().isoformat(timespec="seconds"),
        **results,
    }
    with open(queue_path, "a", encoding="utf-8") as qf:
        qf.write(json.dumps(row) + "\n")

    try:
        flushed = flush_queue_to_xlsx(queue_path, xlsx_path)
        if flushed:
            print(f"Appended {flushed} row(s) to {xlsx_path}")
    except PermissionError:
        pending = sum(1 for _ in open(queue_path, encoding="utf-8") if _.strip())
        print(
            f"\n{xlsx_path.name} is currently open in Excel — {pending} row(s) queued.\n"
            f"Close the workbook and run extract again to flush."
        )


def _sanitize_sheet_title(name: str) -> str:
    # Excel forbids : \ / ? * [ ] and caps title length at 31 chars.
    cleaned = re.sub(r"[:\\/?*\[\]]", "_", name).strip() or "Sheet"
    return cleaned[:31]


def flush_queue_to_xlsx(queue_path: Path, xlsx_path: Path) -> int:
    """Move every row in queue_path into xlsx_path. Returns number of rows written.

    Rows are grouped by their `customer` field and written to a sheet named
    after that customer; each customer's sheet keeps its own column set.
    Raises PermissionError if the xlsx is locked (e.g. Excel has it open).
    """
    if not queue_path.exists():
        return 0
    with open(queue_path, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    if not rows:
        return 0

    if xlsx_path.exists():
        wb = load_workbook(xlsx_path)
    else:
        wb = Workbook()
        # Drop the default empty sheet so the first customer sheet is the only one.
        default = wb.active
        wb.remove(default)

    by_customer: dict[str, list[dict]] = {}
    for row in rows:
        customer = str(row.get("customer") or "Unknown").strip() or "Unknown"
        by_customer.setdefault(customer, []).append(row)

    for customer, customer_rows in by_customer.items():
        title = _sanitize_sheet_title(customer)
        if title in wb.sheetnames:
            ws = wb[title]
            existing = [c.value for c in ws[1]] if ws.max_row >= 1 else []
        else:
            ws = wb.create_sheet(title=title)
            existing = []

        headers = list(existing)
        for row in customer_rows:
            for k in row.keys():
                if k not in headers:
                    headers.append(k)
        if not existing:
            ws.append(headers)
        else:
            for i, h in enumerate(headers, start=1):
                ws.cell(row=1, column=i, value=h)

        for row in customer_rows:
            ws.append([row.get(h, "") for h in headers])

    if not wb.sheetnames:
        wb.create_sheet(title="Sheet")

    wb.save(xlsx_path)  # raises PermissionError if locked
    queue_path.unlink()
    return len(rows)


def load_templates(templates_dir: Path):
    """Load <customer>/template.json from each subfolder. Returns list of (path, template_dict)."""
    out = []
    for sub in sorted(p for p in templates_dir.iterdir() if p.is_dir()):
        json_path = sub / "template.json"
        if not json_path.exists():
            continue
        try:
            with open(json_path, encoding="utf-8") as f:
                out.append((json_path, json.load(f)))
        except Exception as e:
            print(f"  Skipping {json_path}: {e}")
    return out


def detect_template(pdf_path: Path, templates):
    """OCR the top portion of page 1 and pick the first template whose identifier matches."""
    if not templates:
        return None, ""
    # Render page 1 at low-ish DPI for speed — we only need text recognition.
    doc = fitz.open(str(pdf_path))
    page = doc[0]
    pix = page.get_pixmap(matrix=fitz.Matrix(200 / 72.0, 200 / 72.0), alpha=False)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    doc.close()

    # Top third of the page typically contains the customer name / logo.
    crop = img[: img.shape[0] // 3, :]
    _, header_text = ocr_image(crop)
    header_lower = header_text.lower()
    print(f"  Page-1 header text: {header_text[:120]!r}")

    for path, tmpl in templates:
        identifiers = tmpl.get("identifiers") or [tmpl.get("customer_name", path.stem)]
        for ident in identifiers:
            if ident.lower() in header_lower:
                return (path, tmpl), header_text
    return None, header_text


def main():
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(1)

    pdf_path = Path(sys.argv[1])
    templates_dir = Path(sys.argv[2])
    xlsx_path = Path(sys.argv[3])

    if not pdf_path.exists():
        print(f"PDF not found: {pdf_path}")
        sys.exit(1)
    if not templates_dir.exists():
        print(f"Templates directory not found: {templates_dir}")
        sys.exit(1)

    templates = load_templates(templates_dir)
    if not templates:
        print(f"No templates (*.json) found in {templates_dir}")
        sys.exit(1)

    print(f"Loaded {len(templates)} template(s): {[p.parent.name for p, _ in templates]}")
    print(f"Auto-detecting customer for {pdf_path.name} ...")
    match, _ = detect_template(pdf_path, templates)
    if match is None:
        print("\nNo template matched the PO's header. Available customer identifiers:")
        for _, t in templates:
            print(f"  - {t.get('customer_name', '(unknown)')}: {t.get('identifiers', [])}")
        sys.exit(1)

    template_path, template = match
    print(f"Matched template: {template_path.parent.name}")

    reference_pages = load_reference_pages(template_path, template)
    if reference_pages is None:
        print("  No reference pages found — skipping alignment.")
    results = extract_po(pdf_path, template, reference_pages=reference_pages)
    results = {"customer": template.get("customer_name", template_path.stem), **results}

    print("\nExtracted fields:")
    for name, value in results.items():
        preview = value.replace("\n", " | ")
        print(f"  {name}: {preview[:80]}")

    append_to_excel(xlsx_path, pdf_path.name, results)


if __name__ == "__main__":
    main()
