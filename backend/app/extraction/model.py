"""Shared shapes. A segment is one run of text with a box; a line is segments on one baseline.

Coordinates are page units (PDF points or image pixels), origin top-left, stored with page width/height.
Boxes always come from pdfplumber or the OCR engine. Nothing here invents coordinates."""
from dataclasses import dataclass, field


class PermanentError(Exception):
    """Retrying cannot help (damaged, encrypted, unsupported, too large)."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class TransientError(Exception):
    """Worth retrying (timeout, dependency hiccup)."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass
class Seg:
    text: str
    bbox: list            # [x0, top, x1, bottom] as shown to the user
    conf: float | None = None      # OCR only
    size: float = 0.0              # digital font size
    review: str | None = None      # reason this text is unverified
    y: float = 0.0                 # deskewed centre, used only for grouping
    x0: float = 0.0
    x1: float = 0.0


@dataclass
class Line:
    segs: list[Seg]

    @property
    def text(self):
        return "  ".join(s.text for s in self.segs)

    @property
    def bbox(self):
        return union([s.bbox for s in self.segs])


def union(boxes):
    return [round(min(b[0] for b in boxes), 1), round(min(b[1] for b in boxes), 1),
            round(max(b[2] for b in boxes), 1), round(max(b[3] for b in boxes), 1)]


def warn(code, message, page=None, bbox=None, **extra):
    return {"code": code, "message": message, "page": page, "bbox": bbox, **extra}
