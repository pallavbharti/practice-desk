"""Generates documents whose layouts and wording are unlike the supplied fixtures. Values are invented.
python eval/make_unseen.py  ->  fixtures/05_Unseen_Layouts/   (needs: pip install reportlab)"""
import io
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4, letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parents[1] / "fixtures/05_Unseen_Layouts"
OUT.mkdir(exist_ok=True)


def cgst_invoice():
    """No ruled lines, right-aligned numbers, wrapped descriptions, CGST+SGST, discount and round-off."""
    c = canvas.Canvas(str(OUT / "tea_wholesaler_bill.pdf"), pagesize=letter, invariant=1)
    c.setFont("Times-Bold", 20); c.drawCentredString(306, 740, "Hillcrest Tea Traders")
    c.setFont("Times-Roman", 10); c.drawCentredString(306, 726, "14 Orchid Street, Sample Town")
    c.setFont("Times-Bold", 12); c.drawString(50, 700, "Tax Invoice")
    c.setFont("Times-Roman", 10)
    c.drawString(50, 682, "Sold by: Hillcrest Tea Traders"); c.drawRightString(560, 682, "Bill No: HTT/26-27/0098")
    c.drawString(50, 668, "GSTIN: 05DEMOX0777H1ZX"); c.drawRightString(560, 668, "Date: 15/11/2026")
    c.drawString(50, 648, "Customer: Lakeview Cafe"); c.drawString(50, 634, "GSTIN: 05DEMOX0888L1ZX")
    y = 606
    c.setFont("Times-Bold", 10)
    c.drawString(50, y, "Particulars"); c.drawString(250, y, "HSN")
    for x, t in ((350, "Quantity"), (450, "Unit Price"), (560, "Line Total")): c.drawRightString(x, y, t)
    c.setFont("Times-Roman", 10)
    for d, h, q, u, a in (("Assam leaf tea, premium", "0902", "12", "450.00", "5,400.00"), ("Green tea sachets", "0902", "40", "85.50", "3,420.00"), ("Ceramic tea pots", "6911", "6", "600.00", "3,600.00")):
        y -= 26
        c.drawString(50, y, d); c.drawString(250, y, h)
        for x, t in ((350, q), (450, u), (560, a)): c.drawRightString(x, y, t)
        if d.startswith("Assam"): c.drawString(50, y - 11, "second flush, loose")
    y -= 40
    for l, v in (("Sub Total", "12,420.00"), ("Discount", "420.00"), ("CGST 6%", "720.00"), ("SGST 6%", "720.00"), ("Round Off", "0.00"), ("Grand Total", "Rs. 13,440.00")):
        c.drawRightString(460, y, l); c.drawRightString(560, y, v); y -= 15
    c.save()


CLAUSES = [("Definitions", "In this lease, Premises means the ground floor unit at 9 Mill Lane and Term means the period in clause 2."),
           ("Term", "The lease runs for 36 months from 1 October 2026. Renewal requires written consent of both parties."),
           ("Rent", "The monthly rent is INR 85,000.00, payable in advance on or before the fifth day of each month."),
           ("Late payment", "Interest at 1.5% per month applies to any rent that remains unpaid after the due date."),
           ("Security deposit", "The tenant shall deposit INR 255,000.00. The landlord must return it within 45 days after the premises are vacated."),
           ("Repairs", "The landlord maintains the roof and external walls. The tenant maintains fixtures inside the premises."),
           ("Termination", "Either party may end this lease by giving three months of written notice. During the first 12 months neither party may terminate."),
           ("Use of premises", "The premises may be used only as a cafe and bakery. Storage of fuel is prohibited.")]


def lease():
    c = canvas.Canvas(str(OUT / "cafe_lease_agreement.pdf"), pagesize=A4, invariant=1)
    def top(n):
        c.setFont("Helvetica-Bold", 15); c.drawString(60, 790, "COMMERCIAL LEASE AGREEMENT") if n == 1 else None
        c.setFont("Helvetica", 8); c.drawString(60, 30, f"Lease LK-9 | page {n}")
    n = 1; top(n); y = 755
    c.setFont("Helvetica", 10); c.drawString(60, y, "Between Mill Lane Estates (landlord) and Lakeview Cafe (tenant)."); y -= 30
    for i, (h, t) in enumerate(CLAUSES, 1):
        if i == 5: c.showPage(); n += 1; top(n); y = 780
        c.setFont("Helvetica-Bold", 11); c.drawString(60, y, f"{i}. {h}"); y -= 16
        c.setFont("Helvetica", 10)
        line = ""
        for w in t.split():
            if c.stringWidth(line + " " + w, "Helvetica", 10) > 450: c.drawString(60, y, line); y -= 13; line = w
            else: line = (line + " " + w).strip()
        c.drawString(60, y, line); y -= 28
    c.save()


def mixed():
    """Digital text plus a pasted picture of a receipt on the same page."""
    im = Image.new("RGB", (900, 420), "white"); d = ImageDraw.Draw(im)
    f = lambda s: ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", s)
    d.rectangle((4, 4, 895, 415), outline="black", width=3)
    for i, t in enumerate(("Riverside Print Shop", "Receipt RPS-3321", "Menu cards 200 pcs", "Paid: INR 4,600.00")): d.text((40, 40 + i * 85), t, fill="black", font=f(38))
    b = io.BytesIO(); im.save(b, "PNG"); b.seek(0)
    c = canvas.Canvas(str(OUT / "expense_note_with_receipt_photo.pdf"), pagesize=A4, invariant=1)
    c.setFont("Helvetica-Bold", 14); c.drawString(60, 780, "Expense note")
    c.setFont("Helvetica", 10); c.drawString(60, 755, "Submitted by Lakeview Cafe for November 2026. The receipt is pasted below.")
    c.drawImage(ImageReader(b), 60, 480, 450, 210); c.drawString(60, 450, "Approved by the shift manager on 20 November 2026."); c.save()


cgst_invoice(); lease(); mixed()
print(*sorted(p.name for p in OUT.iterdir()), sep="\n")
