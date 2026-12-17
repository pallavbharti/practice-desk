"""Creates the demo firms, users and documents through the public API. Safe to run again.
DEMO_PASSWORD=... python eval/seed_demo.py --base http://localhost:8000"""
import argparse
import os
import sys
from pathlib import Path
from client import Session

FX = Path(__file__).resolve().parents[1] / "fixtures"
FIRMS = [
    ("Harbour and Finch Accountants", "owner@harbourfinch.example.com", "Asha Rao",
     {"Juniper Transit": "01_Juniper_Transit", "Meridian Venue Works": "02_Meridian_Venue_Works", "Cedar Fulfilment": "03_Cedar_Fulfilment", "Recovery Lab": "04_OCR_And_Recovery"},
     [("juniper.accountant@harbourfinch.example.com", "Dev Menon", "accountant", "Juniper Transit"),
      ("unassigned@harbourfinch.example.com", "Ira Sen", "accountant", None),
      ("client@junipertransit.example.com", "Juniper client user", "client", "Juniper Transit")]),
    ("Northlight Accounts", "owner@northlight.example.com", "Tara Das", {"Lakeview Cafe": "05_Unseen_Layouts"}, []),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    base, pw = ap.parse_args().base, os.environ.get("DEMO_PASSWORD", "")
    if len(pw) < 10:
        sys.exit("Set DEMO_PASSWORD (10 characters or more)")
    for firm, email, name, clients, people in FIRMS:
        s = Session(base)
        r = s.req("POST", "/login", ok=None, json={"email": email, "password": pw})
        if r.status_code != 200:
            s.signup(email, pw, name, firm)
        f = s.get("/me")["firms"][0]
        ids = {c["name"]: c["id"] for c in f["clients"]}
        for cname, folder in clients.items():
            if cname not in ids:
                ids[cname] = s.post(f"/firms/{f['id']}/clients", {"name": cname})["id"]
            out = s.upload(ids[cname], sorted(p for p in (FX / folder).iterdir() if p.is_file()))
            print(f"{firm} / {cname}: {sum(not x['duplicate'] for x in out)} uploaded, {sum(x['duplicate'] for x in out)} already there")
        have = {m["email"] for m in s.get(f"/firms/{f['id']}/members")["members"]}
        for e, n, role, c in people:
            if e not in have:
                t = s.post(f"/firms/{f['id']}/invites", {"email": e, "role": role, "client_id": ids.get(c)})["token"]
                g = Session(base)
                g.signup(e, pw, n)
                g.post("/invites/accept", {"token": t})
        for c in clients:
            s.wait(ids[c])
    print("Demo data ready")


if __name__ == "__main__":
    main()
