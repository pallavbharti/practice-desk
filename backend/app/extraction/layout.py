"""Turns positioned text into reading order and tables. Used for digital and OCR pages alike,
so a new vendor layout needs no template: only geometry and header words are used."""
import re
from statistics import median
from .model import Line, Seg, union

NUM = re.compile(r"^[^\w]*(?:INR|Rs\.?|₹|USD|\$|€|£)?\s*-?\(?[\d,]+(?:\.\d+)?\)?\s*(?:%|[A-Za-z]{1,6})?$")
TOTAL_WORDS = re.compile(r"^\W*(page |sub)?\s*(sub\W?total|grand total|total|amount due|balance due|net (taxable|amount)|printed total|taxable value|"
                         r"[csiu]?gst|igst|vat|tax|discount|round|handling|freight|shipping)\b", re.I)


def group_lines(segs: list[Seg]) -> list[Line]:
    """Cluster by vertical centre (already deskewed)."""
    if not segs:
        return []
    h = median([s.bbox[3] - s.bbox[1] for s in segs]) or 1
    lines: list[list[Seg]] = []
    for s in sorted(segs, key=lambda s: s.y):
        for ln in reversed(lines[-3:]):
            if abs(median([t.y for t in ln]) - s.y) <= 0.45 * max(min(h, s.bbox[3] - s.bbox[1]), 1) \
               and all(s.x0 >= t.x1 - 2 or s.x1 <= t.x0 + 2 for t in ln):
                ln.append(s)
                break
        else:
            lines.append([s])
    out = [Line(sorted(ln, key=lambda s: s.x0)) for ln in lines]
    return sorted(out, key=lambda l: median([s.y for s in l.segs]))


def _y(line):
    return median([s.y for s in line.segs])


def _col(header, s):
    def dist(h):
        if s.x0 < h.x1 and s.x1 > h.x0:
            return 0
        return min(abs(s.x0 - h.x0), abs(s.x1 - h.x1), abs((s.x0 + s.x1) / 2 - (h.x0 + h.x1) / 2))
    # left edge wins ties: overlapping long text belongs to the column where it starts
    return min(range(len(header)), key=lambda i: (dist(header[i]), abs(header[i].x0 - s.x0)))


def find_tables(lines: list[Line]):
    """A table is a header line with >=3 cells followed by rows that align with it. Returns (tables, used line ids)."""
    tables, used, i = [], set(), 0
    gaps = [_y(b) - _y(a) for a, b in zip(lines, lines[1:])]
    while i < len(lines) - 1:
        head = lines[i]
        looks_like_header = len(head.segs) >= 3 and sum(bool(NUM.match(s.text)) for s in head.segs) == 0
        if not looks_like_header or len(lines[i + 1].segs) < 2:
            i += 1
            continue
        rows, j, step, last = [], i + 1, None, None      # step: row-to-row distance; last: y of the last full row
        while j < len(lines):
            ln, gap = lines[j], gaps[j - 1]
            if step and gap > 2.4 * step:
                break
            # a spaced-out line without numbers whose cells differ from the header starts a new table
            if step and gap > 1.45 * step and len(ln.segs) >= 3 and len(ln.segs) != len(head.segs) and not any(NUM.match(s.text) for s in ln.segs):
                break
            if len(ln.segs) >= max(3, len(head.segs) // 2 + 1) or (len(head.segs) == 3 and len(ln.segs) == 2):
                if TOTAL_WORDS.match(ln.segs[0].text):
                    break
                cells = [None] * len(head.segs)
                for s in ln.segs:
                    c = _col(head.segs, s)
                    if cells[c] is None:
                        cells[c] = [s]
                    else:
                        cells[c].append(s)
                rows.append(cells)
                if last is not None:
                    d = _y(ln) - last
                    step = d if step is None else min(step, d)
                last = _y(ln)
                j += 1
            elif rows and gap < 0.75 * (step or gaps[i]) and len(ln.segs) <= 2 and not TOTAL_WORDS.match(ln.segs[0].text) \
                    and all(not NUM.match(s.text) for s in ln.segs) and (ln.segs[0].x1 - ln.segs[0].x0) < 0.6 * (head.segs[-1].x1 - head.segs[0].x0):
                for s in ln.segs:          # wrapped cell text
                    c = _col(head.segs, s)
                    rows[-1][c] = (rows[-1][c] or []) + [s]
                j += 1
            else:
                break
        if rows and (len(rows) >= 2 or len(head.segs) >= 4):
            tables.append({"header": head.segs, "rows": rows, "at": i, "end": j})
            used.update(range(i, j))
            i = j
        else:
            i += 1
    return tables, used


def cell(segs):
    if not segs:
        return None
    out = {"text": " ".join(s.text for s in segs), "bbox": union([s.bbox for s in segs])}
    confs = [s.conf for s in segs if s.conf is not None]
    if confs:
        out["confidence"] = round(min(confs), 3)
    reasons = [s.review for s in segs if s.review]
    if reasons:
        out["review"] = reasons[0]
    return out


def _line_dict(segs):
    return cell(segs)


def blocks_in_order(lines: list[Line], width: float):
    """Reading order: full-width text top to bottom; side-by-side boxes column by column; tables row by row."""
    tables, used = find_tables(lines)
    starts = {t["at"]: t for t in tables}
    pitch = median([b - a for a, b in zip([_y(l) for l in lines], [_y(l) for l in lines][1:])]) if len(lines) > 1 else 0
    blocks, para, i = [], [], 0

    def flush():
        nonlocal para
        if para:
            blocks.extend(_columns(para, width))
        para = []

    while i < len(lines):
        if i in starts:
            flush()
            t = starts[i]
            blocks.append({"type": "table", "header": [cell([s]) for s in t["header"]],
                           "rows": [[cell(c) for c in r] for r in t["rows"]]})
            i = t["end"]
            continue
        if para and pitch and _y(lines[i]) - _y(para[-1]) > 1.7 * pitch:
            flush()
        para.append(lines[i])
        i += 1
    flush()
    return blocks


def _columns(lines, width):
    """Split a run of lines into left/right columns if a clear gutter separates them."""
    two = [l for l in lines if len(l.segs) == 2 and not re.search(r":\s*$", l.segs[0].text)]
    if len(two) >= 2:
        gut = median([l.segs[1].x0 for l in two])
        left_max = max(l.segs[0].x1 for l in two)
        aligned = sum(abs(l.segs[1].x0 - gut) < 0.03 * width for l in two) >= 0.8 * len(two)
        numeric = sum(bool(NUM.match(l.segs[1].text)) for l in two) > 0.5 * len(two)
        if aligned and not numeric and left_max < gut and all(len(l.segs) <= 2 for l in lines):
            # A full-width line ends the two-column run.
            out, run, L, R = [], [], [], []
            def close():
                nonlocal L, R
                for col in (L, R):
                    if col:
                        out.append({"type": "text", "lines": col})
                L, R = [], []
            for l in lines:
                if len(l.segs) == 1 and l.segs[0].x0 < gut - 5 and l.segs[0].x1 > gut:
                    close()
                    out.append({"type": "text", "lines": [_line_dict(l.segs)]})
                    continue
                for s in l.segs:
                    (R if s.x0 >= gut - 0.05 * width else L).append(_line_dict([s]))
            close()
            return out
    return [{"type": "text", "lines": [{**_line_dict(l.segs), "cells": [cell([s]) for s in l.segs]} if len(l.segs) > 1
                                       else _line_dict(l.segs) for l in lines]}]


def page_text(blocks):
    """Plain transcription with unverified text visibly marked."""
    out = []
    def show(c):
        if c is None:
            return ""
        if c.get("review") == "illegible":
            return "[illegible]"
        return f"[unverified: {c['text']}]" if c.get("review") else c["text"]
    for b in blocks:
        if b["type"] == "table":
            out.append(" | ".join(show(c) for c in b["header"]))
            out += [" | ".join(show(c) for c in r) for r in b["rows"]]
        else:
            out += ["  ".join(show(c) for c in l["cells"]) if "cells" in l else show(l) for l in b["lines"]]
        out.append("")
    return "\n".join(out).strip()
