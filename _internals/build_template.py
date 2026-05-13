"""
Build a PO template for one customer from a marked-up PDF.

Usage:
    build_template.exe "Marked up Emirates PO.pdf" <templates_dir>

Prompts for the customer name. Output files written to <templates_dir>:
    <customer>.json
    <customer>_pages\\page_*.png
"""

import sys
import json
import re
from pathlib import Path

import cv2
import numpy as np
import fitz  # PyMuPDF
from rapidocr_onnxruntime import RapidOCR

_OCR = None


def get_ocr():
    global _OCR
    if _OCR is None:
        _OCR = RapidOCR()
    return _OCR


def ocr_page_lines(clean_img_bgr, cache: dict, page_index: int):
    """OCR the full clean page once and cache the line list."""
    if page_index in cache:
        return cache[page_index]
    result, _ = get_ocr()(clean_img_bgr)
    lines = []
    if result:
        for entry in result:
            bx, text, _conf = entry
            xs = [p[0] for p in bx]
            ys = [p[1] for p in bx]
            lines.append((text.strip(), int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))))
    cache[page_index] = lines
    return lines


def find_label_position(clean_img_bgr, name: str, box, cache: dict, page_index: int):
    """Locate `name` on the page; return (matched_text, x, y) closest to the box.

    Matches case-insensitively against full OCR lines on the page. Picks the
    occurrence nearest the box's top-left so the chosen label is the one that
    actually belongs to this field.
    """
    needle = name.lower().strip()
    if not needle:
        return None
    lines = ocr_page_lines(clean_img_bgr, cache, page_index)
    bx_x, bx_y, _, _ = box
    best = None
    best_dist = None
    for text, lx, ly, rx, ry in lines:
        if needle not in text.lower():
            continue
        dist = (lx - bx_x) ** 2 + (ly - bx_y) ** 2
        if best_dist is None or dist < best_dist:
            best_dist = dist
            best = (text, lx, ly)
    return best


def find_anchor_for_box(clean_img_bgr, box):
    """OCR the strip to the LEFT of the box; return (anchor_text, anchor_x, anchor_y).
    anchor_text is the text closest to the box (rightmost). Coordinates are in page space.
    Returns (None, 0, 0) if no usable label found.
    """
    x, y, w, h = box
    H, W = clean_img_bgr.shape[:2]
    left_x1 = max(0, x - 700)
    left_y1 = max(0, y - 15)
    left_y2 = min(H, y + h + 15)
    if x - left_x1 < 40:
        return None, 0, 0
    crop = clean_img_bgr[left_y1:left_y2, left_x1:x]
    result, _ = get_ocr()(crop)
    if not result:
        return None, 0, 0
    best = None
    best_right = -1
    for entry in result:
        bx, text, _conf = entry
        text = text.strip()
        if len(text) < 2:
            continue
        xs = [p[0] for p in bx]
        ys = [p[1] for p in bx]
        right_edge = max(xs)
        if right_edge > best_right:
            best_right = right_edge
            best = (text, int(min(xs)) + left_x1, int(min(ys)) + left_y1)
    if best is None:
        return None, 0, 0
    return best

RENDER_DPI = 400

BLUE_HSV_LOW = np.array([90, 80, 60])
BLUE_HSV_HIGH = np.array([135, 255, 255])

MIN_BOX_AREA = 6000  # ~scales with DPI^2; bump up since DPI went from 300 to 400
BOX_INSET_PX = 18

# Heuristic: auto-add this regex to fields whose name suggests a repair-order number.
RO_PATTERN_HINTS = ("repair_order", "ro_number", "ronumber")
RO_PATTERN = r"RO\d+"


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


def remove_blue_ink(img_bgr):
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, BLUE_HSV_LOW, BLUE_HSV_HIGH)
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)), iterations=1)
    cleaned = img_bgr.copy()
    cleaned[mask > 0] = (255, 255, 255)
    return cleaned


def detect_blue_boxes(img_bgr):
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, BLUE_HSV_LOW, BLUE_HSV_HIGH)
    # Small close heals tiny pen-stroke gaps without bridging adjacent boxes.
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=1)
    # Flood-fill from the corner, then invert to get the interior of each
    # enclosed outline. OR'ing back gives solid rectangles even when the
    # original mask is just a hollow outline, so neighboring boxes whose
    # outlines don't touch remain separate connected components.
    flood = mask.copy()
    h, w = mask.shape
    ff_mask = np.zeros((h + 2, w + 2), np.uint8)
    cv2.floodFill(flood, ff_mask, (0, 0), 255)
    interiors = cv2.bitwise_not(flood)
    mask = cv2.bitwise_or(mask, interiors)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    boxes = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w * h < MIN_BOX_AREA:
            continue
        nx = x + BOX_INSET_PX
        ny = y + BOX_INSET_PX
        nw = w - 2 * BOX_INSET_PX
        nh = h - 2 * BOX_INSET_PX
        if nw <= 0 or nh <= 0:
            continue
        boxes.append((nx, ny, nw, nh))

    return sort_reading_order(boxes)


def sort_reading_order(boxes, row_tolerance=40):
    sorted_by_y = sorted(boxes, key=lambda b: b[1])
    rows = []
    for box in sorted_by_y:
        y_center = box[1] + box[3] / 2
        placed = False
        for row in rows:
            row_center = sum(b[1] + b[3] / 2 for b in row) / len(row)
            if abs(y_center - row_center) < row_tolerance:
                row.append(box)
                placed = True
                break
        if not placed:
            rows.append([box])
    for row in rows:
        row.sort(key=lambda b: b[0])
    return [box for row in rows for box in row]


def annotate_preview(img_bgr, boxes, out_path):
    preview = img_bgr.copy()
    for i, (x, y, w, h) in enumerate(boxes, start=1):
        cv2.rectangle(preview, (x, y), (x + w, y + h), (0, 0, 255), 3)
        cv2.putText(preview, str(i), (x + 5, y + 35),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 255), 3)
    cv2.imwrite(str(out_path), preview)


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9 _-]+", "", name).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "customer"


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)

    pdf_path = Path(sys.argv[1])
    templates_dir = Path(sys.argv[2])

    if not pdf_path.exists():
        print(f"PDF not found: {pdf_path}")
        sys.exit(1)

    customer = input("Customer name (e.g. Emirates): ").strip()
    if not customer:
        print("Customer name is required.")
        sys.exit(1)

    extra = input("Extra identifier keywords (comma-separated, blank for none): ").strip()
    identifiers = [customer]
    if extra:
        for tok in extra.split(","):
            tok = tok.strip()
            if tok and tok not in identifiers:
                identifiers.append(tok)

    stem = sanitize_filename(customer)
    customer_dir = templates_dir / stem
    customer_dir.mkdir(parents=True, exist_ok=True)
    out_json = customer_dir / "template.json"
    ref_dir = customer_dir / "reference"
    ref_dir.mkdir(exist_ok=True)
    preview_dir = customer_dir / "preview"
    preview_dir.mkdir(exist_ok=True)

    print(f"\nRendering {pdf_path.name} at {RENDER_DPI} DPI ...")
    pages = render_pdf_pages(pdf_path, RENDER_DPI)

    reference_pages = []
    for page_index, img_bgr in enumerate(pages):
        ref_img = remove_blue_ink(img_bgr)
        ref_path = ref_dir / f"page_{page_index}.png"
        cv2.imwrite(str(ref_path), ref_img)
        reference_pages.append(ref_path.name)

    template = {
        "customer_name": customer,
        "identifiers": identifiers,
        "source_pdf": pdf_path.name,
        "dpi": RENDER_DPI,
        "reference_dir": ref_dir.name,
        "reference_pages": reference_pages,
        "fields": []
    }

    page_ocr_cache = {}
    print(
        "\nTip: name each field with words that actually appear on the page near "
        "the box (e.g. 'Reason for removal'). Extraction will look up those words "
        "to relocate the box if the layout shifts."
    )
    for page_index, img_bgr in enumerate(pages):
        boxes = detect_blue_boxes(img_bgr)
        if not boxes:
            print(f"Page {page_index + 1}: no blue boxes detected, skipping.")
            continue

        clean_img = remove_blue_ink(img_bgr)
        preview_path = preview_dir / f"page_{page_index + 1}.png"
        annotate_preview(img_bgr, boxes, preview_path)
        print(f"\nPage {page_index + 1}: detected {len(boxes)} box(es).")
        print(f"Preview: {preview_path}")

        for i, (x, y, w, h) in enumerate(boxes, start=1):
            name = input(f"  Box {i} — field name (blank to skip): ").strip()
            if not name:
                continue
            field = {
                "name": name,
                "page": page_index,
                "bbox": [int(x), int(y), int(w), int(h)],
                "type": "fixed",
            }
            lname = name.lower()
            if any(hint in lname for hint in RO_PATTERN_HINTS):
                field["pattern"] = RO_PATTERN
                print(f"    (auto-applied pattern {RO_PATTERN!r})")

            # Prefer the user-typed name as the anchor — gives reproducible
            # alignment because the same words are searched at extract time.
            named = find_label_position(
                clean_img, name, (x, y, w, h), page_ocr_cache, page_index
            )
            if named:
                _matched, ax, ay = named
                field["anchor_text"] = name
                field["anchor_offset"] = [int(x) - ax, int(y) - ay]
                print(f"    (anchor matches field name: {name!r})")
            else:
                anchor_text, anchor_x, anchor_y = find_anchor_for_box(
                    clean_img, (x, y, w, h)
                )
                if anchor_text:
                    field["anchor_text"] = anchor_text
                    field["anchor_offset"] = [int(x) - anchor_x, int(y) - anchor_y]
                    print(
                        f"    (field name {name!r} not found on page; "
                        f"fell back to nearby label {anchor_text!r})"
                    )
                else:
                    print(
                        f"    (warning: no anchor found — field will use the "
                        f"absolute bbox and won't self-correct for shifts)"
                    )

            template["fields"].append(field)

    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(template, f, indent=2)

    print(f"\nCustomer folder: {customer_dir}")
    print(f"  template.json    {out_json.exists()}")
    print(f"  reference/       {len(reference_pages)} page(s)")
    print(f"Identifier keywords for auto-detection: {identifiers}")
    print(f"Total fields: {len(template['fields'])}")


if __name__ == "__main__":
    main()
