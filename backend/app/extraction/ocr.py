"""RapidOCR (PaddleOCR models on ONNX Runtime, CPU). Invoked only for pages or image regions without usable text."""
import math
import re
from statistics import median
import cv2
import numpy as np
from .model import Seg, TransientError, warn

_engine = None
LOW_CONF = 0.90


def engine():
    global _engine
    if _engine is None:
        import logging
        logging.getLogger("RapidOCR").setLevel(logging.WARNING)
        from rapidocr import RapidOCR
        _engine = RapidOCR()
    return _engine


def _run(img, use_cls=True):
    try:
        r = engine()(img, use_cls=use_cls)
    except Exception as e:
        raise TransientError("OCR_ERROR", f"OCR engine failed: {type(e).__name__}") from e
    if r.txts is None:
        return []
    return [(np.array(b, dtype=float), t.strip(), float(s)) for b, t, s in zip(r.boxes, r.txts, r.scores) if t.strip()]


def upright(img):
    """Returns (image, degrees rotated clockwise, ocr result) choosing the orientation that reads best."""
    res = _run(img)
    long = [(b, t) for b, t, _ in res if len(t) >= 6]
    tall = [1 for b, t in long if np.ptp(b[:, 1]) > 1.5 * np.ptp(b[:, 0])]
    if long and len(tall) > 0.6 * len(long):
        best = None
        for code, deg in ((cv2.ROTATE_90_CLOCKWISE, 90), (cv2.ROTATE_90_COUNTERCLOCKWISE, 270)):
            cand = cv2.rotate(img, code)
            r = _run(cand, use_cls=False)       # without the 180-degree helper an upside-down page scores badly
            score = sum(s * len(t) for _, t, s in r)
            if best is None or score > best[0]:
                best = (score, cand, deg)
        return best[1], best[2], _run(best[1])
    # 180-degree check: only when the direct reading disagrees with the helper
    if res:
        plain = _run(img[: max(200, img.shape[0] // 3)], use_cls=False)
        if plain and median([s for *_, s in plain]) < 0.75:
            flip = cv2.rotate(img, cv2.ROTATE_180)
            alt = _run(flip[: max(200, img.shape[0] // 3)], use_cls=False)
            if alt and median([s for *_, s in alt]) > 0.9:
                return flip, 180, _run(flip)
    return img, 0, res


def coloured_ink(img):
    """Mask of coloured pen strokes. Chroma = max-min channel: printed black/grey text stays low even after
    JPEG blur, while blue or red pen is clearly higher. Filled areas such as header bands are removed."""
    i = img.astype(np.int16)
    chroma = i.max(2) - i.min(2)
    mask = ((chroma >= 35) & (i.mean(2) < 205)).astype(np.uint8) * 255
    solid = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((13, 13), np.uint8))
    mask[cv2.dilate(solid, np.ones((41, 41), np.uint8)) > 0] = 0
    return mask


def stroke_chroma(img, box):
    """Median chroma of the dark strokes inside a box; None for light text on a dark band."""
    x0, y0, x1, y1 = box
    r = img[y0:y1, x0:x1].reshape(-1, 3).astype(np.int16)
    if not len(r):
        return None
    g = r.mean(1)
    dark = r[g < np.percentile(g, 90) - 60]
    if len(dark) < 12 or len(dark) > 0.5 * len(r) or np.percentile(g, 90) < 215:
        return None
    return float(np.median(dark.max(1) - dark.min(1)))


def _blob(mask):
    """Height of the tallest connected pen stroke; speckle noise stays small."""
    n, _, st, _ = cv2.connectedComponentsWithStats(mask)
    return max((int(x[3]) for x in st[1:]), default=0)


def ocr_image(img, page):
    """img: BGR array. Returns (upright image, rotation, segments, warnings)."""
    img, rot, res = upright(img)
    h, w = img.shape[:2]
    warnings = []
    if rot:
        warnings.append(warn("PAGE_ROTATED", f"Page was rotated {rot} degrees clockwise before reading", page))
    slopes = [math.atan2(b[1][1] - b[0][1], b[1][0] - b[0][0]) for b, t, _ in res if len(t) >= 6]
    angle = median(slopes) if slopes else 0.0
    ca, sa = math.cos(-angle), math.sin(-angle)
    ink = coloured_ink(img)
    covered = np.zeros((h, w), np.uint8)
    segs = []
    boxes = [tuple(int(max(0, v)) for v in (b[:, 0].min(), b[:, 1].min(), b[:, 0].max(), b[:, 1].max())) for b, *_ in res]
    chromas = [stroke_chroma(img, bx) for bx in boxes]
    known = [c for c in chromas if c is not None]
    printed = float(np.percentile(known, 15)) if known else 0.0     # the most neutral text on the page
    for (b, text, score), chroma in zip(res, chromas):
        x0, y0, x1, y1 = b[:, 0].min(), b[:, 1].min(), b[:, 0].max(), b[:, 1].max()
        X0, Y0, X1, Y1 = (int(max(0, v)) for v in (x0, y0, x1, y1))
        cv2.rectangle(covered, (X0 - 4, Y0 - 4), (X1 + 4, Y1 + 4), 255, -1)
        xs = b[:, 0] * ca - b[:, 1] * sa
        ys = b[:, 0] * sa + b[:, 1] * ca
        roi = ink[Y0:Y1, X0:X1]
        review = None
        if chroma is not None and chroma >= max(35.0, printed + 18):
            review = "handwriting"
        elif chroma is not None and (roi > 0).sum() > 80 and _blob(roi) > 0.4 * np.hypot(*(b[3] - b[0])):
            review = "pen_overlap"       # pen strokes cross printed text
        elif score < LOW_CONF:
            review = "low_confidence"
        segs.append(Seg(text, [round(float(v), 1) for v in (x0, y0, x1, y1)], round(score, 3), 0.0, review,
                        float(ys.mean()), float(xs.min()), float(xs.max())))
    # Pen marks no text box explains: scribbles, signatures, or words the engine missed.
    rest = cv2.bitwise_and(ink, cv2.bitwise_not(covered))
    k = max(9, w // 90)
    n, _, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(rest, np.ones((k, k), np.uint8)))
    for x, y, bw, bh, area in stats[1:]:
        if int((rest[y:y + bh, x:x + bw] > 0).sum()) > max(60, w // 16) and bw > 0.02 * w and bh > 0.006 * h:
            warnings.append(warn("ILLEGIBLE_REGION", "Pen marks here could not be read; check the original", page,
                                 [int(x), int(y), int(x + bw), int(y + bh)]))
    return img, rot, segs, warnings


def looks_numeric_header(text):
    return bool(re.search(r"\b(qty|quantity|amount|rate|price|total|taxable|tax|gross|hsn|count)\b", text, re.I))
