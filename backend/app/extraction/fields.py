"""Structured fields from labels and table headers. No vendor templates, no fixture values.

Rules: every value carries documentId, page and the box it was read from; a missing value is null (never 0);
an unverified reading has value null and the reading under `candidates`."""
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from .model import warn

MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
DATE = re.compile(r"\b(\d{1,2})[ \-/.]([A-Za-z]{3,9}|\d{1,2})[ \-/.,]+(\d{4})\b|\b(\d{4})-(\d{2})-(\d{2})\b|\b([A-Za-z]{3,9}) (\d{1,2}),? (\d{4})\b")
CURRENCY = re.compile(r"\b(INR|USD|EUR|GBP|AED|SGD|AUD|CAD|JPY)\b|(₹|\$|€|£)|\b(Rs)\.?(?=\s*\d)")
SYMBOL = {"₹": "INR", "$": "USD", "€": "EUR", "£": "GBP", "Rs": "INR"}
GSTIN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]$")
AMOUNT = re.compile(r"(\()?(-)?\s*(?:INR|USD|EUR|GBP|Rs\.?|₹|\$|€|£)?\s*(-)?\s*(\d[\d,]*(?:\.\d+)?)\s*(\))?(?:\s*(Cr|Dr)\b)?", re.I)

_TAIL = r"(?:\s+(?:details?|information|info|name|address|party))?(?:\s*[/&,(|-]\s*[a-z /&]{2,30}\)?)?$"     # e.g. "SUPPLIER / BILLED FROM"
SELLER = re.compile(r"^(?:supplier|seller|vendor|billed from|bill from|sold by|from|service provider)" + _TAIL, re.I)
BUYER = re.compile(r"^(?:buyer|bill(?:ed)? to|customer|invoice to|sold to|client|recipient)" + _TAIL, re.I)
SHIP = re.compile(r"^(?:consignee|ship(?:ped)? to|deliver(?:y|ed)? to)" + _TAIL, re.I)
REGISTRANT = re.compile(r"^(?:registrant|registered (?:person|entity)|taxpayer)(?:\s+(?:profile|details?))?$", re.I)

COLS = [("amount", r"taxable|amount|line total|value|^total"), ("unit_price", r"rate|unit price|price|unit cost"),
        ("quantity", r"qty|quantity|units?\b|nos\b"), ("description", r"description|particulars|item|goods|product|service"),
        ("code", r"^sku|code|^#|s\.?\s?no"), ("hsn", r"hsn|sac"), ("tax_rate", r"gst|tax|vat|igst|cgst")]
TOTALS = [("subtotal", r"^(sub\W?total|net taxable|taxable (value|amount)|total before tax|net amount)"),
          ("discount", r"discount|rebate"),
          ("tax", r"^(total )?(igst|cgst|sgst|utgst|gst|vat|tax|cess)\b(?!.*(summary|invoice))"),
          ("charges", r"handling|freight|shipping|carriage|packing charge|delivery charge|insurance"),
          ("round_off", r"round"),
          ("total", r"^(amount due|grand total|total due|printed total|invoice total|balance due|total payable|net payable|total amount|total)\b")]


def money(text):
    m = AMOUNT.search(text or "")
    if not m:
        return None
    try:
        v = Decimal(m[4].replace(",", ""))
    except InvalidOperation:
        return None
    return -v if (m[1] and m[5]) or m[2] or m[3] or (m[6] or "").lower() == "cr" else v


def parse_date(text):
    m = DATE.search(text or "")
    if not m:
        return None, False
    try:
        if m[4]:
            return date(int(m[4]), int(m[5]), int(m[6])).isoformat(), False
        if m[7]:
            return date(int(m[9]), MONTHS[m[7][:3].lower()], int(m[8])).isoformat(), False
        if m[2].isdigit():      # Indian documents: day first; ambiguous when both parts could be a month
            d, mo = int(m[1]), int(m[2])
            return date(int(m[3]), mo, d).isoformat(), d <= 12 and d != mo
        return date(int(m[3]), MONTHS[m[2][:3].lower()], int(m[1])).isoformat(), False
    except (ValueError, KeyError):
        return None, False


class Doc:
    """Flat view over all pages with the source of every cell."""
    def __init__(self, doc_id, pages):
        self.id, self.pages = doc_id, pages

    def blocks(self):
        for p in self.pages:
            for b in p["blocks"]:
                yield p["page"], b

    def lines(self):
        for pg, b in self.blocks():
            if b["type"] == "text":
                for ln in b["lines"]:
                    yield pg, b, ln

    def src(self, page, c):
        return {"documentId": self.id, "page": page, "bbox": c["bbox"], "text": c["text"]}

    def field(self, page, c, value, raw=None, review=None):
        review = c.get("review") or review
        out = {"value": None if review in ("handwriting", "pen_overlap", "low_confidence", "not_a_number", "illegible") else value,
               "raw": raw if raw is not None else c["text"], "source": self.src(page, c),
               "confidence": c.get("confidence"), "needs_review": bool(review)}
        if review:
            out["reason"] = review
            out["candidates"] = [{"value": value, "verified": False}]
        return out


MISSING = {"value": None, "raw": None, "source": None, "confidence": None, "needs_review": True, "reason": "not_found"}

TYPES = [("credit_note", r"credit note"), ("gst_registration", r"registration (record|certificate)|certificate of registration|form gst reg"),
         ("register", r"register\b|ledger|statement of account"), ("agreement", r"agreement|contract|terms and conditions|schedule of terms"),
         ("notice", r"\bnotice\b|intimation"), ("invoice", r"invoice|\bbill\b|challan")]
TYPE_LABEL = {"credit_note": "Credit note", "gst_registration": "GST registration", "register": "Register", "agreement": "Agreement",
              "notice": "Notice", "invoice": "Invoice", "other": "Document"}


def classify(doc: Doc):
    """Title line first, then the next few lines, then invoice-like structure."""
    head = [ln["text"] for pg, _, ln in doc.lines() if pg == 1][:6]
    for text in head[:1] + [" ".join(head[1:3])]:
        for name, pat in TYPES:
            if name == "register" and text is not head[0]:
                continue                    # "register" counts only in the title itself
            if re.search(pat, text, re.I):
                return name, head[0]
    if line_item_tables(doc):
        return "invoice", head[0] if head else ""
    return "other", head[0] if head else ""


def label_value(text):
    m = re.match(r"^\s*([^:]{2,45}?)\s*:\s*(.+)$", text)
    return (m[1].strip(), m[2].strip()) if m else (None, None)


def parties(doc: Doc):
    """Roles come from the heading of the box a name sits in. A GSTIN belongs to a party only when printed in the same box."""
    out, seen = [], {}
    for pg, b in doc.blocks():
        if b["type"] != "text":
            continue
        role, cur = None, None
        for ln in b["lines"]:
            t = ln["text"]
            head = re.sub(r"[:\s]+$", "", t)
            lab, val = label_value(t)
            new = None
            for r, pat in (("seller", SELLER), ("bill_to", BUYER), ("ship_to", SHIP), ("gst_registrant", REGISTRANT)):
                if pat.match(lab if lab else head):
                    new = r
            if new and "cells" not in ln:
                role, cur = new, {"role": new, "name": None, "gstin": None, "alias": None}
                out.append(cur)
                if lab and val:                        # "Vendor: Acme Ltd" on one line
                    cur["name"] = doc.field(pg, ln, val)
                continue
            if lab and re.fullmatch(r"manufacturer|manufactured by|made by|mfr\.?", lab, re.I):
                out.append({"role": "manufacturer", "name": doc.field(pg, ln, val), "gstin": None, "alias": None})
                continue
            if not cur:
                continue
            if lab and re.search(r"trade name", lab, re.I):
                cur["alias"] = doc.field(pg, ln, val)
            elif lab and re.search(r"gstin|gst (no|number|reg)", lab, re.I):
                g = re.split(r"\s", val)[0].upper()
                cur["gstin"] = doc.field(pg, ln, g)
                cur["gstin"]["format_valid"] = bool(GSTIN.match(g))
            elif lab and re.search(r"^(legal )?name$|company", lab, re.I):
                cur["name"] = doc.field(pg, ln, val)
            elif cur["name"] is None and not lab and re.search(r"[A-Za-z]{3}", t) and not ln.get("review"):
                cur["name"] = doc.field(pg, ln, t)
    result = []
    for p in out:                                       # repeated on continuation pages: keep the first, check the rest agree
        if not p["name"]:
            continue
        key = (p["role"], norm_name(p["name"]["raw"] if p["name"]["value"] is None else p["name"]["value"]))
        if key in seen:
            if p["gstin"] and not seen[key]["gstin"]:
                seen[key]["gstin"] = p["gstin"]
            continue
        seen[key] = p
        result.append(p)
    return result


def norm_name(s):
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    s = re.sub(r"\b(private|pvt|limited|ltd|llp|inc|co|company|corp)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def map_columns(header):
    m = {}
    for i, h in enumerate(header):
        if not h:
            continue
        for name, pat in COLS:
            if name not in m and re.search(pat, h["text"], re.I):
                m[name] = i
                break
    return m


def line_item_tables(doc: Doc):
    out = []
    for pg, b in doc.blocks():
        if b["type"] == "table":
            m = map_columns(b["header"])
            if "description" in m and "amount" in m and ("quantity" in m or "unit_price" in m):
                out.append((pg, b, m))
    return out


def line_items(doc: Doc):
    items, warnings = [], []
    for pg, b, m in line_item_tables(doc):
        for r in b["rows"]:
            it = {"page": pg, "source": {"documentId": doc.id, "page": pg,
                                         "bbox": _union([c["bbox"] for c in r if c]), "text": " | ".join(c["text"] for c in r if c)}}
            for name in ("code", "description", "hsn", "quantity", "unit_price", "tax_rate", "amount"):
                c = r[m[name]] if name in m else None
                if c is None:
                    it[name] = None                     # absent, which is not the same as zero
                    continue
                if name in ("quantity", "unit_price", "amount", "tax_rate"):
                    v = money(c["text"])
                    it[name] = doc.field(pg, c, str(v) if v is not None else None, review=None if v is not None else "not_a_number")
                    if name == "quantity" and (u := re.search(r"[A-Za-z]+\s*$", c["text"])) and v is not None:
                        it[name]["unit"] = u[0].strip()
                else:
                    it[name] = doc.field(pg, c, c["text"])
            q, u, a = (_dec(it[k]) for k in ("quantity", "unit_price", "amount"))
            if None not in (q, u, a):
                it["check"] = "matched" if abs(q * u - a) <= Decimal("0.02") * max(1, abs(q)) and abs(q * u - a) < 1 else "mismatch"
                if it["check"] == "mismatch":
                    warnings.append(warn("LINE_MISMATCH", f"Quantity x price = {q * u:,.2f}, but the row shows {a:,.2f}", pg, it["source"]["bbox"],
                                         displayed=str(a), calculated=str(q * u)))
            else:
                it["check"] = "cannot_verify"
            items.append(it)
    return items, warnings


def _union(bs):
    return [min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)]


def _dec(f):
    return Decimal(f["value"]) if f and f["value"] is not None else None


def summary(doc: Doc):
    """Printed totals. Page subtotals are kept apart so they cannot be mistaken for the invoice total."""
    found, page_subs = {}, []
    for pg, _, ln in doc.lines():
        cells = ln.get("cells")
        if cells and len(cells) >= 2:
            label, vc = cells[0]["text"], cells[-1]
            val = vc["text"]
        else:
            label, val = label_value(ln["text"])
            vc = ln
        if not label or not val or not re.search(r"\d", val):
            continue
        if re.match(r"page (sub)?total", label, re.I):
            page_subs.append({"page": pg, "field": doc.field(pg, vc, str(money(val)), raw=ln["text"])})
            continue
        if not re.fullmatch(r"\W*(?:INR|USD|EUR|GBP|Rs\.?|₹|\$|€|£)?\s*[-(]*\s*(?:INR|₹|\$|€|£)?\s*[\d,]+(\.\d+)?\)?\s*(Cr|Dr)?\W*", val, re.I):
            continue
        for name, pat in TOTALS:
            if re.search(pat, label.strip(), re.I):
                f = doc.field(pg, vc, str(money(val)), raw=val)
                f["label"] = label
                found.setdefault(name, []).append(f)
                break
    return found, page_subs


def totals_check(items, found, doc):
    """Compares printed figures with the rows. Printed values are never changed."""
    warnings = []
    amounts = [_dec(i["amount"]) for i in items]
    row_sum = sum(amounts, Decimal(0)) if amounts and None not in amounts else None
    get = lambda k: [_dec(f) for f in found.get(k, [])]
    tot = found.get("total", [])
    displayed = tot[-1] if tot else None
    out = {"line_sum": str(row_sum) if row_sum is not None else None, "calculated_total": None, "status": "cannot_verify",
           "derived_from": []}
    subs = get("subtotal")
    if row_sum is not None and subs and subs[-1] is not None and abs(subs[-1] - row_sum) > Decimal("0.05"):
        f = found["subtotal"][-1]
        warnings.append(warn("SUBTOTAL_MISMATCH", f"Rows add up to {row_sum:,.2f}, but the printed subtotal is {subs[-1]:,.2f}",
                             f["source"]["page"], f["source"]["bbox"], displayed=str(subs[-1]), calculated=str(row_sum)))
    if row_sum is None:
        if items:
            warnings.append(warn("TOTAL_NOT_VERIFIED", "Some row amounts are unverified or missing, so the total could not be checked"))
        return out, displayed, warnings
    parts = [x for k in ("tax", "charges", "round_off") for x in get(k)]
    disc = get("discount")
    if None in parts or None in disc:
        warnings.append(warn("TOTAL_NOT_VERIFIED", "A tax, charge or discount figure is unverified, so the total could not be checked"))
        return out, displayed, warnings
    calc = row_sum + sum(parts, Decimal(0)) - sum((abs(d) for d in disc), Decimal(0))
    out["calculated_total"] = str(calc)
    out["derived_from"] = ["line_items.amount"] + [k for k in ("discount", "tax", "charges", "round_off") if found.get(k)]
    shown = _dec(displayed) if displayed else None
    if shown is None:
        return out, displayed, warnings
    if abs(shown - calc) <= Decimal("0.05"):
        out["status"] = "matched"
    elif parts and abs(shown - row_sum) <= Decimal("0.05"):
        out["status"], out["calculated_total"], out["note"] = "matched", str(row_sum), "Row amounts already include tax and charges"
    else:
        out["status"] = "mismatch"
        out["difference"] = str(shown - calc)
        src = displayed["source"]
        warnings.append(warn("TOTAL_MISMATCH", f"Printed total is {shown:,.2f}, but the extracted rows, tax and charges add up to {calc:,.2f} "
                             f"(difference {shown - calc:,.2f}). The printed value was kept.", src["page"], src["bbox"],
                             displayed=str(shown), calculated=str(calc)))
    return out, displayed, warnings


def header_fields(doc: Doc, doc_type):
    number = dt = cur = original = None
    warns = []
    first = [(pg, ln) for pg, _, ln in doc.lines() if pg == 1]
    for pg, ln in first:
        lab, val = label_value(ln["text"])
        if lab and val:
            if re.search(r"original invoice|against invoice|ref(erence)? invoice", lab, re.I):
                original = original or doc.field(pg, ln, val)
            elif re.fullmatch(r"(tax )?(invoice|bill|document|credit note|voucher)\s*(no|number|num|#|id)?\.?", lab, re.I) and re.search(r"\d", val):
                number = number or doc.field(pg, ln, val.split("  ")[0].split(" | ")[0])
            if re.search(r"^(invoice |bill |document |issue )?date\b|^dated?$", lab, re.I) and not dt:
                v, amb = parse_date(val)
                dt = doc.field(pg, ln, v) if v else None
                if amb:
                    warns.append(warn("AMBIGUOUS_DATE", f"'{val}' was read day-first", pg, ln["bbox"]))
    for pg, ln in first[:8]:
        t = ln["text"]
        if not number and (m := re.search(r"(?:invoice|bill|credit note)\s*(?:no\.?|number|#)?\s*:?\s*([A-Z0-9][A-Z0-9/\-]*\d[A-Z0-9/\-]*)\b", t, re.I)):
            number = doc.field(pg, ln, m[1])
        if not dt:
            v, amb = parse_date(t)
            if v:
                dt = doc.field(pg, ln, v)
                if amb:
                    warns.append(warn("AMBIGUOUS_DATE", f"The date in '{t[:60]}' was read day-first", pg, ln["bbox"]))
    for pg, _, ln in doc.lines():
        if m := CURRENCY.search(ln["text"]):
            cur = doc.field(pg, ln, m[1] or SYMBOL.get(m[2] or m[3]))
            break
    return number, dt, cur, original, warns


def extract(doc_id, pages):
    doc = Doc(doc_id, pages)
    doc_type, title = classify(doc)
    out = {"documentId": doc_id, "documentType": doc_type, "title": title[:200],
           "pages": [{"page": p["page"], "method": p["method"], "width": p["width"], "height": p["height"], "rotation": p["rotation"]} for p in pages]}
    warnings = [w for p in pages for w in p["warnings"]]
    ps = parties(doc)
    out["parties"] = ps
    if doc_type in ("invoice", "credit_note"):
        number, dt, cur, original, w = header_fields(doc, doc_type)
        warnings += w
        items, w = line_items(doc)
        warnings += w
        found, page_subs = summary(doc)
        check, displayed, w = totals_check(items, found, doc)
        warnings += w
        vendor = next((p["name"] for p in ps if p["role"] == "seller"), None)
        inv = {"vendor": vendor, "vendor_gstin": next((p["gstin"] for p in ps if p["role"] == "seller"), None),
               "invoice_number": number, "date": dt, "currency": cur, "line_items": items,
               "subtotal": (found.get("subtotal") or [None])[-1], "tax": found.get("tax", []), "discounts": found.get("discount", []),
               "charges": found.get("charges", []), "round_off": (found.get("round_off") or [None])[-1],
               "total": displayed, "page_subtotals": page_subs, "check": check}
        if doc_type == "credit_note" and original:
            inv["original_invoice"] = original
        for k, label in (("vendor", "vendor"), ("invoice_number", "invoice number"), ("date", "date"), ("currency", "currency"), ("total", "total")):
            if inv[k] is None:
                inv[k] = dict(MISSING)
                warnings.append(warn("FIELD_MISSING", f"Could not find the {label}; left empty for review"))
        if not items:
            warnings.append(warn("NO_LINE_ITEMS", "No line-item table was recognised"))
        out["invoice"] = inv
    if doc_type == "register":
        out["register_rows"] = sum(len(b["rows"]) for _, b in doc.blocks() if b["type"] == "table")
        stated = max((int(m[1]) for _, _, ln in doc.lines() if (m := re.search(r"\bof (\d+)\b(?!.*page)", ln["text"], re.I)) and "record" in ln["text"].lower()), default=None)
        if stated and stated != out["register_rows"]:
            warnings.append(warn("ROW_COUNT_MISMATCH", f"The document states {stated} records but {out['register_rows']} rows were read"))
        out["register_stated_rows"] = stated
    out["warnings"] = warnings
    return out


def index_parties(doc: Doc, extraction):
    """Party facts used to answer 'who supplied' and 'what GSTIN' questions."""
    rows = []
    for p in extraction["parties"]:
        n, g = p["name"], p["gstin"]
        name = n["value"] or n["raw"]
        rows.append({"role": p["role"], "name": name, "name_key": norm_name(name),
                     "alias_key": norm_name(p["alias"]["value"]) if p["alias"] and p["alias"]["value"] else None,
                     "name_source": n["source"], "gstin": (g["value"] or None) if g else None, "gstin_source": g["source"] if g and g["value"] else None,
                     "needs_review": n["needs_review"] or bool(g and g["needs_review"])})
    seen = set()
    for pg, b in doc.blocks():                           # registers: counterparty + GSTIN columns
        if b["type"] != "table":
            continue
        heads = [h["text"].lower() if h else "" for h in b["header"]]
        ni = next((i for i, h in enumerate(heads) if re.search(r"counterparty|party|customer|supplier|vendor", h)), None)
        gi = next((i for i, h in enumerate(heads) if "gstin" in h), None)
        if ni is None or gi is None:
            continue
        for r in b["rows"]:
            if r[ni] and r[gi] and GSTIN.match(r[gi]["text"]) and (r[ni]["text"], r[gi]["text"]) not in seen:
                seen.add((r[ni]["text"], r[gi]["text"]))
                rows.append({"role": "counterparty", "name": r[ni]["text"], "name_key": norm_name(r[ni]["text"]), "alias_key": None,
                             "name_source": doc.src(pg, r[ni]), "gstin": r[gi]["text"], "gstin_source": doc.src(pg, r[gi]),
                             "needs_review": bool(r[ni].get("review") or r[gi].get("review"))})
    return rows
