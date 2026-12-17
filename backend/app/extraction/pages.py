"""Page-level extraction: decides per page whether text is already there or OCR is needed."""
import math
import re
from pathlib import Path
import cv2
import numpy as np
import pdfplumber
import pypdfium2 as pdfium
from PIL import Image, UnidentifiedImageError
from .. import config
from .layout import blocks_in_order, group_lines, page_text
from .model import PermanentError, Seg, warn
from .ocr import looks_numeric_header, ocr_image

HAND_FONT = re.compile(r"hand|script|caveat|cursive|marker|kalam|pacifico", re.I)


def sniff(head: bytes) -> str | None:
    """Type comes from the bytes, never the filename or the browser."""
    if head[:1024].lstrip().startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def open_pdf(path):
    try:
        doc = pdfium.PdfDocument(str(path))
        n = len(doc)
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower():
            raise PermanentError("PASSWORD_PROTECTED", "This PDF is password-protected. Upload an unlocked copy.")
        raise PermanentError("UNREADABLE_FILE", "This PDF is damaged or incomplete and could not be opened.")
    if n == 0:
        raise PermanentError("UNREADABLE_FILE", "This PDF has no pages.")
    if n > config.MAX_PAGES:
        raise PermanentError("TOO_MANY_PAGES", f"This PDF has {n} pages; the limit is {config.MAX_PAGES}.")
    return doc


def load_image(path):
    try:
        Image.MAX_IMAGE_PIXELS = None
        im = Image.open(path)
        if im.width * im.height > config.MAX_PIXELS:
            raise PermanentError("IMAGE_TOO_LARGE", f"Image exceeds {config.MAX_PIXELS // 1_000_000} megapixels.")
        from PIL import ImageOps
        return cv2.cvtColor(np.array(ImageOps.exif_transpose(im).convert("RGB")), cv2.COLOR_RGB2BGR)
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise PermanentError("UNREADABLE_FILE", "This image is damaged and could not be opened.")


def render(doc, i, dpi):
    page = doc[i]
    scale = dpi / 72
    if page.get_width() * page.get_height() * scale ** 2 > config.MAX_PIXELS:
        scale = (config.MAX_PIXELS / (page.get_width() * page.get_height())) ** 0.5
    return cv2.cvtColor(np.array(page.render(scale=scale).to_pil().convert("RGB")), cv2.COLOR_RGB2BGR), scale


def count_pages(path, mime):
    if mime == "application/pdf":
        return len(open_pdf(path))
    load_image(path)
    return 1


def _digital_segs(pl):
    segs = _tilted(pl)
    for w in pl.filter(lambda o: o["object_type"] != "char" or not _angle(o)).extract_words(keep_blank_chars=True, x_tolerance=1.5, extra_attrs=["fontname", "size"]):
        t = w["text"].strip()
        if not t:
            continue
        hand = bool(HAND_FONT.search(w["fontname"]))
        segs.append(Seg(t, [round(w["x0"], 1), round(w["top"], 1), round(w["x1"], 1), round(w["bottom"], 1)], None,
                        round(w["size"], 1), "handwriting" if hand else None, (w["top"] + w["bottom"]) / 2, w["x0"], w["x1"]))
    return segs


def _angle(c):
    return round(math.degrees(math.atan2(c["matrix"][1], c["matrix"][0])))


def _tilted(pl):
    """Text set at an angle (stamps, margin notes) arrives as single characters; rebuild it as one anchored note."""
    groups = {}
    for c in pl.chars:
        if deg := _angle(c):
            groups.setdefault((c["fontname"], deg), []).append(c)
    out = []
    for (font, deg), cs in groups.items():
        r = math.radians(deg)
        cs.sort(key=lambda c: c["matrix"][4] * math.cos(r) + c["matrix"][5] * math.sin(r))
        text = "".join(c["text"] for c in cs).strip()
        if not text:
            continue
        box = [round(v, 1) for v in (min(c["x0"] for c in cs), min(c["top"] for c in cs), max(c["x1"] for c in cs), max(c["bottom"] for c in cs))]
        out.append(Seg(re.sub(r"\s+", " ", text), box, None, round(cs[0]["size"], 1),
                       "handwriting" if HAND_FONT.search(font) else "tilted_text", box[3], box[0], box[2]))
    return out


def classify(pl):
    """-> 'digital' | 'ocr' | 'mixed' | 'blank', image boxes worth reading"""
    text = "".join(c["text"] for c in pl.chars).strip()
    area = pl.width * pl.height
    boxes = []
    for im in pl.images:
        x0, t, x1, b = max(0, im["x0"]), max(0, im["top"]), min(pl.width, im["x1"]), min(pl.height, im["bottom"])
        if x1 > x0 and b > t:
            boxes.append([x0, t, x1, b])
    cover = max([(b[2] - b[0]) * (b[3] - b[1]) / area for b in boxes], default=0)
    garbage = len(re.findall(r"\(cid:\d+\)|\ufffd", text)) > 0.1 * max(len(text), 1)
    if garbage:
        return "ocr", []
    if len(text) < 20:
        if boxes or pl.curves or pl.lines or pl.rects:
            return "ocr", []
        return ("digital", []) if text else ("blank", [])
    if cover > 0.85:
        return "digital", []        # scan that already carries a text layer
    big = [b for b in boxes if (b[2] - b[0]) * (b[3] - b[1]) > 0.04 * area]
    return ("mixed", big) if big else ("digital", [])


REASONS = {"handwriting": "Handwritten-looking text: reading is unverified",
           "pen_overlap": "Pen marks overlap this printed text: reading is unverified",
           "low_confidence": "Low OCR confidence: reading is unverified",
           "tilted_text": "Tilted note or stamp: check it against the original"}


def _finish(page, method, w, h, segs, warnings, rotation=0):
    lines = group_lines(segs)
    blocks = blocks_in_order(lines, w)
    for b in blocks:                     # a word in a number column is suspicious whatever its score
        if b["type"] == "table":
            for c, head in enumerate(b["header"]):
                if head and looks_numeric_header(head["text"]):
                    for r in b["rows"]:
                        if r[c] and not re.search(r"\d", r[c]["text"]):
                            r[c]["review"] = r[c].get("review") or "not_a_number"
                            warnings.append(warn("NOT_A_NUMBER", f"Expected a number under '{head['text']}' but read '{r[c]['text']}'",
                                                 page, r[c]["bbox"], candidates=[r[c]["text"]]))
    for s in segs:
        if s.review in REASONS:
            msg = REASONS[s.review]
            warnings.append(warn("NEEDS_REVIEW", msg, page, s.bbox, reason=s.review, candidates=[s.text], confidence=s.conf))
    return {"page": page, "method": method, "width": round(w, 1), "height": round(h, 1), "rotation": rotation,
            "blocks": blocks, "text": page_text(blocks), "warnings": warnings}


def digital_page(pdf, n):
    """Returns a finished page, or a marker that the OCR lane must handle it."""
    pl = pdf.pages[n - 1]
    kind, boxes = classify(pl)
    if kind == "blank":
        return _finish(n, "blank", pl.width, pl.height, [], [warn("BLANK_PAGE", "No text or images on this page", n)])
    if kind in ("ocr", "mixed"):
        return {"page": n, "method": "pending_ocr", "regions": boxes, "width": float(pl.width), "height": float(pl.height)}
    segs = _digital_segs(pl)
    return _finish(n, "digital", float(pl.width), float(pl.height), segs, [])


def ocr_page(path, mime, n, regions, upright_dir: Path):
    """Reads one page (or the image regions of a mixed page). Saves the upright image if it had to be rotated."""
    if mime != "application/pdf":
        img = load_image(path)
        up, rot, segs, warns = ocr_image(img, n)
        _save_upright(up, rot, upright_dir, n)
        return _finish(n, "ocr", up.shape[1], up.shape[0], segs, warns, rot)
    doc = open_pdf(path)
    img, scale = render(doc, n - 1, config.OCR_DPI)
    if not regions:
        up, rot, segs, warns = ocr_image(img, n)
        _save_upright(up, rot, upright_dir, n)
        _rescale(segs, warns, 1 / scale)
        return _finish(n, "ocr", up.shape[1] / scale, up.shape[0] / scale, segs, warns, rot)
    with pdfplumber.open(path) as pdf:
        pl = pdf.pages[n - 1]
        segs, warns = _digital_segs(pl), []
        W, H = float(pl.width), float(pl.height)
    for x0, t, x1, b in regions:
        crop = img[int(t * scale):int(b * scale), int(x0 * scale):int(x1 * scale)]
        if crop.size == 0:
            continue
        _, rot, s2, w2 = ocr_image(crop, n)
        if rot:
            warns.append(warn("REGION_ROTATED", "An image on this page is rotated; its text was not located precisely", n, [x0, t, x1, b],
                              candidates=[s.text for s in s2][:20]))
            continue
        _rescale(s2, w2, 1 / scale, x0, t)
        segs += [s for s in s2 if not any(_overlap(s.bbox, d.bbox) > 0.5 for d in segs if d.conf is None)]
        warns += w2
    return _finish(n, "mixed", W, H, segs, warns)


def _overlap(a, b):
    ix, iy = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return max(ix, 0) * max(iy, 0) / max((a[2] - a[0]) * (a[3] - a[1]), 1e-6)


def _rescale(segs, warns, k, dx=0.0, dy=0.0):
    def f(b):
        return [round(b[0] * k + dx, 1), round(b[1] * k + dy, 1), round(b[2] * k + dx, 1), round(b[3] * k + dy, 1)]
    for s in segs:
        s.bbox, s.y, s.x0, s.x1 = f(s.bbox), s.y * k + dy, s.x0 * k + dx, s.x1 * k + dx
    for w in warns:
        if w.get("bbox"):
            w["bbox"] = f(w["bbox"])


def _save_upright(img, rot, d: Path, n):
    if rot:
        d.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(d / f"upright-{n}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 88])


def page_image(path, mime, n, upright_dir: Path) -> bytes:
    """JPEG shown in the evidence viewer, in the same orientation as the stored boxes."""
    up = upright_dir / f"upright-{n}.jpg"
    if up.exists():
        return up.read_bytes()
    img = load_image(path) if mime != "application/pdf" else render(open_pdf(path), n - 1, 130)[0]
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes()
