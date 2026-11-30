"""Turn a Quicken "Itemized Categories" report (tab-delimited .TXT) into a monthly baseline to compare 2026 against.

Run:  .venv\\Scripts\\python tools\\quicken_baseline.py "E:\\...\\2025 Category spending.TXT"
Writes config/baseline-2025.csv: group, quicken category, tag, month, amount, count.
group = the dashboard's spending group (first part after Expenses:); edit GROUPS below to move a Quicken category.
Groups starting with "-" are left out of spending comparisons (transfers, rent, money passing through).
"""
import csv
import re
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).parent))
from settings import S  # noqa: E402
OUT = ROOT / "config" / "baseline-2025.csv"

# Quicken top-level category -> dashboard group. First matching prefix wins; the household's own
# entries ("quicken_groups" in config/settings.json) come first.
GROUPS = [tuple(g) for g in S["quicken_groups"]] + [
    ("Rents Received", "-Rent"), ("Rent Received", "-Rent"), ("Salary", "-Income"), ("Interest Inc", "-Income"),
    ("USMall", "-Income"), ("WF-USMall", "-Income"), ("Finance Charge", "Interest"), ("Interest Exp", "Interest"),
    ("Home", "Home"), ("Household", "Home"), ("Utilities", "Home"),
    ("Groceries", "Food"), ("Leisure:Dining", "Food"), ("Leisure:Food Delivery", "Food"),
    ("Leisure:Taxi", "Travel"), ("Vacation", "Travel"), ("Timeshare", "Travel"),
    ("Leisure", "Leisure"), ("Auto", "Auto"), ("Child", "Children"), ("Children", "Children"), ("Education", "Children"),
    ("Clothing", "Clothing"), ("Dry Cleaners", "Clothing"), ("Hair and Beauty", "Personal-Care"), ("Personal Care", "Personal-Care"),
    ("Medical", "Medical"), ("Insurance", "Insurance"), ("Life Insurance", "Insurance"), ("Charity", "Charity"),
    ("Gift", "Gifts"), ("Pets", "Pets"), ("Postage", "Shopping"), ("Cash", "Cash-Withdrawals"), ("Bank Charge", "Bank-Fees"),
    ("Legal-Prof Fees", "Legal-Professional"), ("Business", "-Business"),
    ("Tax", "-Taxes"), ("Loan to Family", "-Family pass-through"),
    ("Credit Card Payment", "-Transfer"), ("Misc", "-Misc"), ("Uncategorized", "-Uncategorized"),
]
SECTIONS = {"INCOME", "EXPENSES", "TRANSFERS", "OVERALL TOTAL"}


def group_of(cat):
    return next((g for p, g in GROUPS if cat.startswith(p)), "-Other " + cat.split(":")[0])


def main(src):
    src = Path(src)
    cat, section = "", ""
    agg = defaultdict(lambda: [0.0, 0])
    for line in src.read_text(encoding="latin-1").splitlines():
        f = line.split("\t")
        if len(f) < 9 or not f[1].strip() or f[1] == "Date":
            continue
        name, amount = f[1].strip(), f[8].replace(",", "").strip()
        if re.fullmatch(r"\d+/\d+/\d{4}", name):
            month = datetime.strptime(name, "%m/%d/%Y").strftime("%Y-%m")
            tag = f[6].strip() if cat.startswith(("Rent Received", "Rents Received")) else ""
            tag = re.sub(r"\+.*", "", tag)  # "1412 Elm+100" -> property only
            k = (group_of(cat), cat, tag, month)
            agg[k][0] += float(amount or 0)
            agg[k][1] += 1
        elif name in SECTIONS:
            section = name
        elif section != "TRANSFERS":
            # Category header; "Other X" lines hold X's own (non-subcategory) transactions.
            cat = re.sub(r"^Other ", "", name)
    with open(OUT, "w", newline="", encoding="utf-8") as fo:
        w = csv.writer(fo)
        w.writerow(["group", "quicken category", "tag", "month", "amount", "count"])
        for (g, c, t, m), (a, n) in sorted(agg.items()):
            w.writerow([g, c, t, m, f"{a:.2f}", n])
    dest = ROOT / "documents" / "quicken" / src.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    print(f"{OUT.name}: {len(agg)} rows from {sum(n for _, n in agg.values())} transactions; copy filed in documents/quicken/")


if __name__ == "__main__":
    main(sys.argv[1])
