"""Repeatable end-to-end evaluation through the public API.

  python eval/run_eval.py --base http://localhost:8000

Creates two throwaway firms each run, uploads the fixtures, checks results against expected.json and writes
eval/results/latest.{json,md}. Failure-injection checks need DEMO_MODE=true on the server."""
import argparse
import json
import re
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from client import Session

ROOT = Path(__file__).resolve().parents[1]
FX = ROOT / "fixtures"
EXP = json.loads((ROOT / "eval/expected.json").read_text())
results = []


def check(id, area, name, given, expected, fn):
    t = time.time()
    try:
        ok, observed = fn()
        note = "" if ok else "See observed value"
    except Exception as e:
        ok, observed, note = False, f"{type(e).__name__}: {e}", "Check raised an error"
    results.append({"id": id, "area": area, "check": name, "input": given, "expected": expected, "observed": observed, "passed": bool(ok),
                    "note": note, "seconds": round(time.time() - t, 1)})
    print(("PASS " if ok else "FAIL "), id, name, "|", str(observed)[:230])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    base = ap.parse_args().base
    tag, pw = secrets.token_hex(4), secrets.token_urlsafe(16)
    mail = lambda n: f"{n}-{tag}@example.com"
    A, B, acc = Session(base), Session(base), Session(base)
    firm = A.signup(mail("owner-a"), pw, "Owner A", f"Eval Firm A {tag}")["firmId"]
    firm_b = B.signup(mail("owner-b"), pw, "Owner B", f"Eval Firm B {tag}")["firmId"]
    cid = {n: A.post(f"/firms/{firm}/clients", {"name": n})["id"] for n in ("Juniper Transit", "Meridian Venue Works", "Cedar Fulfilment", "Lakeview Cafe", "Recovery Lab")}
    b_client = B.post(f"/firms/{firm_b}/clients", {"name": "Harbour Foods"})["id"]
    inv = A.post(f"/firms/{firm}/invites", {"email": mail("acc"), "role": "accountant", "client_id": cid["Juniper Transit"]})
    acc.signup(mail("acc"), pw, "Accountant")
    acc.post("/invites/accept", {"token": inv["token"]})

    # ---- uploads -------------------------------------------------------------
    folder = {"Juniper Transit": "01_Juniper_Transit", "Meridian Venue Works": "02_Meridian_Venue_Works", "Cedar Fulfilment": "03_Cedar_Fulfilment"}
    doc = {}
    R = cid["Recovery Lab"]

    def up(client, paths, **k):
        out = A.upload(client, paths, **k)
        for p, r in zip(paths, out):
            doc[str(p.relative_to(FX))] = (client, r.get("documentId"))
        return out

    t0 = time.time()
    first = up(cid["Cedar Fulfilment"], [FX / "03_Cedar_Fulfilment/02_vendor_agreement_24_pages.pdf"])
    ack = time.time() - t0
    A.wait(cid["Cedar Fulfilment"])
    q_dead = EXP["questions"][2]["q"]

    def concurrent():
        up(cid["Juniper Transit"], sorted((FX / folder["Juniper Transit"]).glob("*.pdf")))
        scan = doc["01_Juniper_Transit/02_timber_handwritten_scan.pdf"][1]
        before = acc.ask(cid["Juniper Transit"], "What GSTIN is listed for the timber supplier?")
        t = time.time()
        a = A.ask(cid["Cedar Fulfilment"], "How long do we have to dispute an invoice?")
        took = time.time() - t
        st = A.docs(cid["Juniper Transit"])[scan]["status"]
        A.wait(cid["Juniper Transit"])
        after = acc.ask(cid["Juniper Transit"], "What GSTIN is listed for the timber supplier?")
        ok = a["status"] == "answered" and st in ("queued", "processing") and "05DEMOX0205T1ZX" not in before["answer"] and "05DEMOX0205T1ZX" in after["answer"]
        return ok, f"answered in {took:.2f}s while scan was '{st}'; timber GSTIN before ready: {before['status']}, after ready: {after['status']}"

    check("P1", "Processing", "Query an indexed document while another file is processing; new file becomes searchable", "Timber scan upload + agreement question",
          "Old answer available; new document absent until ready, then present", concurrent)
    check("P2", "Processing", "Upload is acknowledged without waiting for processing", "24-page agreement", "202 with document and job ID in under 3 s",
          lambda: (ack < 3 and first[0]["documentId"] and first[0]["jobId"], f"{ack:.2f}s, status {first[0]['status']}"))

    up(cid["Meridian Venue Works"], sorted((FX / folder["Meridian Venue Works"]).glob("*.pdf")))
    up(cid["Cedar Fulfilment"], [p for p in sorted((FX / folder["Cedar Fulfilment"]).glob("*.pdf")) if "agreement" not in p.name])
    up(cid["Lakeview Cafe"], sorted((FX / "05_Unseen_Layouts").glob("*.pdf")))
    rec = sorted((FX / "04_OCR_And_Recovery").iterdir())
    up(R, rec)
    for c in cid.values():
        A.wait(c)
    detail = lambda key: A.get(f"/clients/{doc[key][0]}/documents/{doc[key][1]}")

    # ---- extraction ----------------------------------------------------------
    n_ok = n_all = 0
    for i, (path, e) in enumerate(EXP["invoices"].items(), 1):
        def one(path=path, e=e):
            nonlocal n_ok, n_all
            v = detail(path)["extraction"]["invoice"]
            got = {k: (v[k] or {}).get("value") if v[k] else None for k in ("vendor", "vendor_gstin", "invoice_number", "date", "currency", "total")}
            got.update(rows=len(v["line_items"]), check=v["check"]["status"])
            bad = {k: got[k] for k in e if got[k] != e[k]}
            n_all += len(e)
            n_ok += len(e) - len(bad)
            return not bad, f"{len(e) - len(bad)}/{len(e)} fields correct" + (f"; wrong: {bad}" if bad else "")
        check(f"E{i}", "Extraction", f"Invoice fields, rows and total check: {Path(path).name}", path, json.dumps(e), one)

    def register():
        d = detail("02_Meridian_Venue_Works/04_GST_sectionwise_invoice_register.pdf")
        num = lambda s: float(s.replace(",", ""))
        rows = [r for p in d["pages"] for b in p["blocks"] if b["type"] == "table" for r in b["rows"]]
        seq = [int(r[0]["text"]) for r in rows] == list(range(1, 174))
        full = all(len(r) == 12 and all(r) for r in rows)
        math = sum(abs(num(r[9]["text"]) + num(r[10]["text"]) - num(r[11]["text"])) < .01 for r in rows)
        return len(rows) == 173 and seq and full and math == 173, f"{len(rows)} rows, in order: {seq}, all 12 cells present: {full}, taxable+tax=gross on {math}"
    check("E12", "Extraction", "Dense register keeps every row and column", "7-page register", "173 rows, 12 cells each, arithmetic holds", register)

    def hand():
        d = detail("03_Cedar_Fulfilment/03_mixed_packet_handwritten_receiving_log.pdf")
        p2 = d["pages"][1]
        table = next(b for b in p2["blocks"] if b["type"] == "table")
        flagged = sum(1 for r in table["rows"] for c in r if c and c.get("review"))
        cells = sum(1 for r in table["rows"] for c in r if c)
        codes = {w["code"] for w in p2["warnings"]}
        truth = [16, 12, 47, 29, 8, 4, 21, 32, 9, 18, 13, 48, 17, 22]
        silent = [(t, r[1]["text"]) for t, r in zip(truth, table["rows"]) if r[1]["text"] != str(t) and not r[1].get("review")]
        misread = sum(r[1]["text"] != str(t) for t, r in zip(truth, table["rows"]))
        ok = d["pages"][0]["method"] == "digital" and p2["method"] == "ocr" and len(table["rows"]) == 14 and not silent and {"ILLEGIBLE_REGION", "NEEDS_REVIEW"} <= codes
        return ok, f"page 1 {d['pages'][0]['method']}, page 2 {p2['method']}; {len(table['rows'])} rows; {flagged}/{cells} handwritten cells flagged; quantities misread: {misread}, unflagged misreads: {len(silent)}; scribble flagged illegible: {'ILLEGIBLE_REGION' in codes}"
    check("E9", "Extraction", "Handwriting is transcribed but never presented as verified", "Mixed packet, handwritten page 2", "Every misread cell is flagged; scribble marked illegible", hand)

    def order():
        d = detail("01_Juniper_Transit/02_timber_handwritten_scan.pdf")
        t = d["pages"][0]["text"]
        marks = ["TAX INVOICE", "SUPPLIER", "Cedarline Timber Company", "Document series", "REFERENCE / DISPATCH", "Document no.", "BUYER / BILL TO", "Accounts ref",
                 "CONSIGNEE", "Manufacturer:", "Description of goods", "lot 07", "lot 14", "lot 22", "Page subtotal", "Dispatch notes"]
        pos = [t.find(m) for m in marks]
        pairs = [(a, b) for i, a in enumerate(pos) for b in pos[i + 1:]]
        good = sum(0 <= a < b for a, b in pairs)
        return good / len(pairs) >= .95, f"{good}/{len(pairs)} marker pairs in the right order"
    check("E10", "Extraction", "Reading order on a tilted two-column scan", "Timber scan page 1", "At least 95% of marker pairs in order", order)

    def anchors():
        bad = n = 0
        def walk(x, pages):
            nonlocal bad, n
            if isinstance(x, dict):
                s = x.get("source")
                if isinstance(s, dict) and "bbox" in s:
                    n += 1
                    p = pages.get(s["page"])
                    b = s["bbox"]
                    if not p or not s["documentId"] or not (-1 <= b[0] < b[2] <= p["width"] + 1 and -1 <= b[1] < b[3] <= p["height"] + 1) or not s["text"]:
                        bad += 1
                for v in x.values():
                    walk(v, pages)
            elif isinstance(x, list):
                for v in x:
                    walk(v, pages)
        for path in EXP["invoices"]:
            d = detail(path)
            walk(d["extraction"], {p["page"]: p for p in d["pages"]})
        return bad == 0 and n > 500, f"{n} sourced values checked, {bad} without a valid page and box"
    check("E11", "Extraction", "Every extracted value points to a document, page and box", "All invoices", "No value without a source", anchors)

    # ---- retrieval -----------------------------------------------------------
    for q in EXP["questions"]:
        def ask(q=q):
            a = A.ask(cid[q["client"]], q["q"])
            cites = [f"{c['filename']}#{c['page']}" for c in a["citations"]]
            text = a["answer"]
            miss = [s for s in q.get("contains", []) if s.lower() not in text.lower()] + [s for s in q.get("cites", []) if s not in cites]
            extra = [s for s in q.get("excludes", []) if s.lower() in text.lower()]
            if q.get("distinct") and not any(q["distinct"] in d["citation"]["quote"] for d in a["distinctions"]):
                miss.append("distinction: " + q["distinct"])
            if any(not c["bboxes"] or not c["quote"] for c in a["citations"]):
                miss.append("citation without anchor")
            ok = a["status"] in q["status"] and not miss and not extra
            return ok, f"[{a['status']}] {re.sub(chr(10), ' / ', text)[:420]} | cites {sorted(set(cites))}" + (f" | missing {miss}" if miss else "") + (f" | unexpected {extra}" if extra else "")
        check(q["id"], {"Q": "Retrieval", "N": "No answer", "X": "Conflict", "U": "Unseen layout", "V": "Unseen, no answer"}[q["id"][0]], q["q"], q["client"], f"{q['status'][0]}; {', '.join(q.get('contains', []) + q.get('cites', []))}", ask)

    def quotes():
        a = A.ask(cid["Cedar Fulfilment"], q_dead)
        n = 0
        for c in a["citations"]:
            p = A.get(f"/clients/{cid['Cedar Fulfilment']}/documents/{c['documentId']}")["pages"][c["page"] - 1]
            flat = re.sub(r"\s+", " ", p["text"])
            if re.sub(r"\s+", " ", c["quote"]) not in flat:
                return False, f"quote not on page: {c['quote'][:80]}"
            r = A.req("GET", f"/clients/{cid['Cedar Fulfilment']}/documents/{c['documentId']}/pages/{c['page']}/image", ok=None)
            n += r.status_code == 200
        return n == len(a["citations"]) > 0, f"{n} citations: quote found verbatim on the cited page and page image opens"
    check("Q12", "Retrieval", "Citations open and the quote is really on that page", q_dead, "All citations verifiable", quotes)

    # ---- cache ---------------------------------------------------------------
    def reuse():
        c, q = cid["Cedar Fulfilment"], "Who must keep both seal serials visible?"
        a, b = A.ask(c, q), A.ask(c, "  " + q.upper() + " ")
        doc_only = A.ask(c, q, document_id=doc["03_Cedar_Fulfilment/02_vendor_agreement_24_pages.pdf"][1])
        extra = FX / "04_OCR_And_Recovery/01_text_invoice.pdf"
        r = A.upload(c, [extra])
        A.wait(c, [r[0]["documentId"]])
        d = A.ask(c, q)
        A.req("DELETE", f"/clients/{c}/documents/{r[0]['documentId']}")
        e = A.ask(c, q)
        st = [x["retrieval"]["cache"] for x in (a, b, doc_only, d, e)]
        same = a["retrieval"]["computedAt"] == b["retrieval"]["computedAt"]
        return st == ["miss", "hit", "miss", "miss", "miss"] and same, f"first {st[0]} {a['retrieval']['evidenceMs']} ms, repeat {st[1]} {b['retrieval']['evidenceMs']} ms, other filter {st[2]}, after new document {st[3]}, after delete {st[4]}; index version {a['retrieval']['indexVersion']} -> {e['retrieval']['indexVersion']}"
    check("C1", "Reuse", "Repeat query reuses evidence; filter, new document and delete invalidate it", "Same question five times", "miss, hit, miss, miss, miss", reuse)

    # ---- recovery ------------------------------------------------------------
    def dup():
        p = FX / "04_OCR_And_Recovery/01_text_invoice.pdf"
        before = len(A.docs(R))
        r = A.upload(R, [p], names={str(p): "renamed copy.pdf"})[0]
        a = A.ask(R, "Who supplied the cable trays?")
        vend = [c for c in a["citations"] if c["role"] == "seller"]
        return r["duplicate"] and len(A.docs(R)) == before and len(vend) == 1, f"duplicate={r['duplicate']}, same document ID, documents {before} -> {len(A.docs(R))}, supplier hits {len(vend)}"
    check("R1", "Recovery", "Uploading the same bytes again creates no second record", "Text invoice under a new name", "Existing ID returned; one search hit", dup)

    def same_name():
        p, other = FX / "04_OCR_And_Recovery/01_text_invoice.pdf", FX / "01_Juniper_Transit/03_safety_footwear_invoice.pdf"
        r = A.upload(R, [other], names={str(other): "01_text_invoice.pdf"})[0]
        A.wait(R, [r["documentId"]])
        return not r["duplicate"] and r["documentId"] != doc[str(p.relative_to(FX))][1], f"duplicate={r['duplicate']}, new ID issued"
    check("R2", "Recovery", "Same filename with different bytes is a new document", "Footwear invoice named 01_text_invoice.pdf", "New document", same_name)

    def broken():
        d = A.docs(R)
        key = "04_OCR_And_Recovery/corrupted_invoice_expected_failure.pdf"
        x = d[doc[key][1]]
        others = [v["status"] for k, v in d.items() if k != doc[key][1]]
        return x["status"] == "failed" and x["stage"] == "extraction" and set(others) == {"ready"}, f"{x['status']} at {x['stage']} ({x['error_code']}), attempts {x['attempts']}; other files: {others.count('ready')}/{len(others)} ready"
    check("R3", "Recovery", "Damaged file fails clearly without blocking others", "corrupted_invoice_expected_failure.pdf", "Failed at extraction; the rest ready", broken)

    def transient():
        p = FX / "03_Cedar_Fulfilment/02_vendor_agreement_24_pages.pdf"
        r = A.upload(R, [p], fault="indexing_once")[0]
        d = A.wait(R, [r["documentId"]])[r["documentId"]]
        ev = A.get(f"/clients/{R}/documents/{r['documentId']}")["events"]
        a = A.ask(R, "How long do we have to dispute an invoice?", document_id=r["documentId"])
        pages = [e["event"] for e in ev]
        passages = next(e["detail"] for e in ev if e["event"] == "ready")
        return d["status"] == "ready" and "retry_scheduled" in pages and a["status"] == "answered" and len(a["citations"]) == 1, f"events {pages}; {passages}; one citation in search"
    check("R4", "Recovery", "Simulated indexing error after a partial write recovers without duplicates", "fault=indexing_once", "Retry, then ready; single search hit", transient)

    # ---- access --------------------------------------------------------------
    def isolation():
        c, d = doc["02_Meridian_Venue_Works/01_steel_distributor_invoice.pdf"]
        paths = [f"/clients/{c}/documents", f"/clients/{c}/documents/{d}", f"/clients/{c}/documents/{d}/export.json", f"/clients/{c}/documents/{d}/pages/1/image",
                 f"/clients/{c}/documents/{d}/file", f"/clients/{c}/chats"]
        codes = {}
        for who, s in (("unassigned member", acc), ("other firm", B), ("signed out", Session(base))):
            codes[who] = sorted({s.req("GET", p, ok=None).status_code for p in paths} | {s.req("POST", f"/clients/{c}/ask", ok=None, json={"question": "Who supplied steel?"}).status_code})
        own = {A.req("GET", p, ok=None).status_code for p in paths}
        cross = acc.req("GET", f"/clients/{cid['Juniper Transit']}/documents/{d}", ok=None).status_code     # own client, someone else's document
        return codes == {"unassigned member": [404], "other firm": [404], "signed out": [401]} and own == {200} and cross == 404, f"{codes}; owner {sorted(own)}; document ID under another client: {cross}"
    check("A1", "Access", "Files, data, export, image, chat and search are denied outside the client", "Meridian links opened by others", "404 for members without access and other firms", isolation)

    def steel():
        q = "Who supplied our steel?"
        j, m = acc.ask(cid["Juniper Transit"], q), A.ask(cid["Meridian Venue Works"], q)
        return "Northforge" in j["answer"] and "Rivetlane" in m["answer"] and "Rivetlane" not in j["answer"] and "Northforge" not in m["answer"], f"Juniper: {j['answer']} | Meridian: {m['answer']}"
    check("A2", "Access", "Same question in two clients gives two different answers", "Who supplied our steel?", "Northforge vs Rivetlane", steel)

    def two_firms():
        r = B.upload(b_client, [FX / "04_OCR_And_Recovery/timber_invoice_handwritten_page.png"])[0]
        a = A.ask(cid["Meridian Venue Works"], "Who manufactured our steel?")
        st = B.docs(b_client)[r["documentId"]]["status"]
        B.wait(b_client)
        return a["status"] == "answered" and st in ("queued", "processing"), f"Firm A answered in {a['retrieval']['totalMs']} ms while Firm B's upload was '{st}'"
    check("A3", "Access", "One firm can query while another firm's upload is processing", "PNG upload in firm B + question in firm A", "Answered", two_firms)

    def invites():
        t = inv["token"]
        again = B.req("POST", "/invites/accept", ok=None, json={"token": t}).status_code
        i2 = A.post(f"/firms/{firm}/invites", {"email": "someone-else@example.com", "role": "admin"})
        wrong = B.req("POST", "/invites/accept", ok=None, json={"token": i2["token"]}).status_code
        esc = acc.req("POST", f"/firms/{firm}/invites", ok=None, json={"email": "x@example.com", "role": "admin"}).status_code
        return (again, wrong, esc) == (409, 409, 403), f"reused link {again}, wrong email {wrong}, accountant inviting an admin {esc}"
    check("A4", "Access", "Invites are single-use, bound to one email, and admin-only", "Reused and misdirected links", "409, 409, 403", invites)

    out = ROOT / "eval/results"
    out.mkdir(exist_ok=True)
    passed = sum(r["passed"] for r in results)
    meta = {"runAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "base": base, "passed": passed, "total": len(results), "invoiceFieldAccuracy": f"{n_ok}/{n_all}"}
    (out / "latest.json").write_text(json.dumps({**meta, "results": results}, indent=1))
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
    md = [f"# Evaluation run\n\n{meta['runAt']} against `{base}`: **{passed}/{len(results)} passed**. Invoice fields correct: {meta['invoiceFieldAccuracy']}.\n",
          "| ID | Area | Check | Input | Expected | Observed | Result |", "|---|---|---|---|---|---|---|"]
    md += [f"| {r['id']} | {r['area']} | {esc(r['check'])} | {esc(r['input'])} | {esc(r['expected'])} | {esc(r['observed'])} | {'Pass' if r['passed'] else 'FAIL: ' + r['note']} |" for r in results]
    (out / "latest.md").write_text("\n".join(md) + "\n")
    print(f"\n{passed}/{len(results)} passed; invoice fields {n_ok}/{n_all}")
    sys.exit(passed != len(results))


if __name__ == "__main__":
    main()
