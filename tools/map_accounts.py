"""Add every new SimpleFIN account to the books, with a suggested ledger name.

Run after a pull:  .venv\\Scripts\\python tools\\map_accounts.py
For each account in the newest pull that config/simplefin-accounts.csv doesn't list yet:
  bank accounts  -> Assets:Bank:<Institution>:<Name>-<last 4>
  cards          -> Liabilities:Card:<Institution>-<last 4>
  loans          -> Liabilities:Loan:<Institution>-<last 4>
  investments    -> SKIP (they show on the Investing tab from the feed's holdings, not in the books)
It adds the row to config/simplefin-accounts.csv and an `open` line to household/accounts.beancount.
Rename any of them in both files before the first import if you like. Use --dry-run to only show the plan.
"""
import csv
import glob
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAP = ROOT / "config" / "simplefin-accounts.csv"
ACCOUNTS = ROOT / "household" / "accounts.beancount"
INVEST = re.compile(r"\bIRA\b|401|403|ROTH|BROKERAGE|529|UTMA|UGMA|INVEST|HSA|WROS|TRUST", re.I)
CARD = re.compile(r"CARD|VISA|MASTERCARD|AMEX|AMERICAN EXPRESS|DISCOVER|CREDIT", re.I)
LOAN = re.compile(r"LOAN|MORTGAGE|HELOC|LINE OF CREDIT|AUTO", re.I)


def part(text):
    """A ledger name part: words joined by -, starting with a capital letter."""
    words = re.findall(r"[A-Za-z0-9]+", text)
    s = "-".join(w.capitalize() if w.isupper() or w.islower() else w for w in words[:3]) or "Account"
    return s if s[0].isalpha() else "A" + s


def main():
    dry = "--dry-run" in sys.argv
    pulls = [p for p in sorted(glob.glob(str(ROOT / "inbox" / "simplefin" / "*.json"))) if not p.endswith("_balances.json")]
    if not pulls:
        sys.exit("No SimpleFIN pull yet. Run:  .venv\\Scripts\\python tools\\simplefin_fetch.py --days 90")
    known = set()
    if MAP.exists():
        with open(MAP, encoding="utf-8") as f:
            known = {r["SimpleFIN ID"] for r in csv.DictReader(f)}
    new_rows, opens, taken = [], [], set(re.findall(r"open (\S+)", ACCOUNTS.read_text(encoding="utf-8")))
    for run in json.load(open(pulls[-1], encoding="utf-8")):
        conns = {c["conn_id"]: c.get("name") or c.get("org_name", "") for c in run.get("connections", [])}
        for a in run.get("accounts", []):
            if a["id"] in known:
                continue
            name, inst = re.sub(r"\s+", " ", a["name"]).strip(), conns.get(a.get("conn_id"), "") or "Bank"
            l4 = (re.findall(r"(\d{4})(?!.*\d{4})", name) or ["0000"])[-1]
            short = part(inst.split()[0] if inst.split() else inst)
            if a.get("holdings") or INVEST.search(name):
                led, note = "SKIP", "Investments: shown on the Investing tab"
            elif CARD.search(name):
                led, note = f"Liabilities:Card:{short}-{l4}", ""
            elif LOAN.search(name):
                led, note = f"Liabilities:Loan:{short}-{l4}", ""
            else:
                kind = "Savings" if re.search(r"SAV", name, re.I) else "Checking" if re.search(r"CHK|CHECK", name, re.I) else part(re.sub(r"\(?\d{4}\)?|\.{2,}", "", name))
                led, note = f"Assets:Bank:{short}:{kind}-{l4}", ""
            base, n = led, 2
            while led != "SKIP" and led in taken:
                led, n = f"{base}-{n}", n + 1
            taken.add(led)
            new_rows.append([a["id"], name, led, note])
            if led != "SKIP":
                opens.append(f'\n2000-01-01 open {led}  USD\n  institution: "{inst}"\n')
            print(f"{inst:28} {name:40} -> {led}")
    if not new_rows:
        print("Every account in the newest pull is already mapped.")
        return
    if dry:
        print("(dry run: nothing written)")
        return
    write_header = not MAP.exists() or not MAP.read_text(encoding="utf-8").strip()
    with open(MAP, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        if write_header:
            w.writerow(["SimpleFIN ID", "SimpleFIN name", "Ledger account", "Notes"])
        w.writerows(new_rows)
    with open(ACCOUNTS, "a", encoding="utf-8") as f:
        f.write("".join(opens))
    print(f"Added {len(new_rows)} accounts. Next:  .venv\\Scripts\\python tools\\simplefin_import.py   then Dashboard.bat")


if __name__ == "__main__":
    main()
