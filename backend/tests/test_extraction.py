import pdfplumber
import pytest
from conftest import FIXTURES
from app.extraction import fields, pages
from app.extraction.model import PermanentError
from app.search.chunker import chunks


def digital(name):
    with pdfplumber.open(next(FIXTURES.glob("*/" + name))) as pdf:
        return [pages.digital_page(pdf, i + 1) for i in range(len(pdf.pages))]


def page(*lines, table=None):
    b = [{"type": "text", "lines": [{"text": t, "bbox": [0, i, 9, i + 1]} for i, t in enumerate(lines)]}]
    if table:
        c = lambda t: {"text": t, "bbox": [0, 0, 1, 1]} if t is not None else None
        b.append({"type": "table", "header": [c(h) for h in table[0]], "rows": [[c(x) for x in r] for r in table[1:]]})
    return {"page": 1, "method": "digital", "width": 100, "height": 100, "rotation": 0, "blocks": b, "text": "", "warnings": []}


HEAD = ("Description", "Qty", "Rate", "Amount")


@pytest.mark.parametrize("text,value", [("1,23,456.50", "123456.50"), ("(500.00)", "-500.00"), ("-94.00", "-94.00"), ("Rs. 12", "12"), ("0.00", "0.00"), ("n/a", None)])
def test_money(text, value):
    v = fields.money(text)
    assert (str(v) if v is not None else None) == value


def test_dates():
    assert fields.parse_date("02 DEC 2026") == ("2026-12-02", False)
    assert fields.parse_date("05/04/2026") == ("2026-04-05", True)           # day first, and flagged as ambiguous
    assert fields.parse_date("31/02/2026") == (None, False)


def test_missing_is_null_and_zero_is_zero():
    e = fields.extract("d", [page("Invoice A-1", table=[HEAD, ("Free sample", "1", "0.00", "0.00"), ("Delivery", None, None, "50.00")])])
    a, b = e["invoice"]["line_items"]
    assert a["amount"]["value"] == "0.00" and b["quantity"] is None and b["check"] == "cannot_verify"
    assert e["invoice"]["vendor"]["value"] is None and e["invoice"]["total"]["value"] is None
    assert {"FIELD_MISSING"} <= {w["code"] for w in e["warnings"]}


def test_printed_total_is_kept_when_it_disagrees():
    e = fields.extract("d", [page("Invoice A-1", "Total: 999.00", table=[HEAD, ("X", "2", "10.00", "20.00"), ("Y", "1", "5.00", "6.00")])])
    i = e["invoice"]
    assert i["total"]["value"] == "999.00" and i["check"]["status"] == "mismatch" and i["check"]["calculated_total"] == "26.00"
    assert i["line_items"][1]["amount"]["value"] == "6.00"
    assert {"TOTAL_MISMATCH", "LINE_MISMATCH"} <= {w["code"] for w in e["warnings"]}


def test_discount_tax_and_round_off():
    rows = [HEAD, ("X", "2", "100.00", "200.00"), ("Y", "1", "50.00", "50.00")]
    e = fields.extract("d", [page("Invoice A-1", "Discount: 50.00", "CGST 9%: 18.00", "SGST 9%: 18.00", "Round off: -0.40", "Grand Total: 235.60", table=rows)])
    assert e["invoice"]["check"]["status"] == "matched"


def test_unverified_text_has_no_value():
    p = page("Invoice A-1", "Vendor: Acme")
    p["blocks"][0]["lines"][1].update(review="handwriting", confidence=1.0)
    v = fields.extract("d", [p])["invoice"]["vendor"]
    assert v["value"] is None and v["needs_review"] and v["candidates"] == [{"value": "Acme", "verified": False}]


def test_register_rows_and_columns():
    rows = [r for p in digital("04_GST_sectionwise_invoice_register.pdf") for b in p["blocks"] if b["type"] == "table" for r in b["rows"]]
    assert len(rows) == 173 and all(len(r) == 12 and all(r) for r in rows)


def test_wrapped_descriptions_and_right_aligned_numbers():
    e = fields.extract("d", digital("tea_wholesaler_bill.pdf"))["invoice"]
    assert len(e["line_items"]) == 3 and e["line_items"][0]["description"]["value"].endswith("second flush, loose")
    assert e["check"]["status"] == "matched" and e["total"]["value"] == "13440.00"


def test_clause_chunks_never_cut_the_deadline_sentence():
    cs = chunks(digital("02_vendor_agreement_24_pages.pdf"), "Agreement")
    c = next(c for c in cs if c["section"].startswith("13.2"))
    assert "within 14 calendar days after the scheduled delivery date." in c["text"] and c["page"] == 13
    assert " ".join(l["text"] for l in c["lines"]) == c["text"]


def test_bad_files(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4 nothing")
    with pytest.raises(PermanentError) as e:
        pages.open_pdf(p)
    assert e.value.code == "UNREADABLE_FILE"
    p.write_bytes(b"\x89PNG\r\n\x1a\nbroken")
    with pytest.raises(PermanentError):
        pages.load_image(p)
    assert pages.sniff(b"GIF89a") is None


def test_password_protected(tmp_path):
    from reportlab.lib import pdfencrypt
    from reportlab.pdfgen import canvas
    p = tmp_path / "locked.pdf"
    c = canvas.Canvas(str(p), encrypt=pdfencrypt.StandardEncryption("secret", canPrint=0))
    c.drawString(50, 700, "hidden")
    c.save()
    with pytest.raises(PermanentError) as e:
        pages.open_pdf(p)
    assert e.value.code == "PASSWORD_PROTECTED"
