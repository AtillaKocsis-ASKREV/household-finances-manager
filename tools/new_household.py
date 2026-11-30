"""Start your own books: set the demo family aside and write an empty household to fill in.

Run:  .venv\\Scripts\\python tools\\new_household.py
The demo's books, settings, rules and bank pulls move to demo-backup\\<date-time>\\ (nothing is deleted).
Your own books, settings and bank pulls are then added to .gitignore, so they stay off GitHub if you use git.
Next: connect SimpleFIN (README, "Start your own books").
"""
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOVE = ["household", "config", "inbox", "REVIEW.md", "dashboard/household-dashboard.html", "exports"]

CATEGORIES = """; Income and expense categories. Add your own: copy a line and change the name (no spaces; use - between words).
; Rental lines use Schedule E names. To add a rental, copy the commented block at the bottom.
; note: shows on the Categories page (edit it there with the pencil).

2000-01-01 open Income:Salary:You
2000-01-01 open Income:Salary:Partner
2000-01-01 open Income:Interest
2000-01-01 open Income:Dividends
2000-01-01 open Income:Tax-Refunds
2000-01-01 open Income:Other

; ---------------------------------------------------------------- Home
2000-01-01 open Expenses:Home:Mortgage-Interest
2000-01-01 open Expenses:Home:Property-Tax
2000-01-01 open Expenses:Home:Insurance
2000-01-01 open Expenses:Home:Utilities:Energy
2000-01-01 open Expenses:Home:Utilities:Water
2000-01-01 open Expenses:Home:Utilities:Internet-Phone
2000-01-01 open Expenses:Home:Repairs-Maintenance
2000-01-01 open Expenses:Home:Lawn-Garden
2000-01-01 open Expenses:Home:Furnishings-Supplies
; ---------------------------------------------------------------- Everyday
2000-01-01 open Expenses:Food:Groceries
2000-01-01 open Expenses:Food:Dining
2000-01-01 open Expenses:Auto:Fuel
2000-01-01 open Expenses:Auto:Insurance
2000-01-01 open Expenses:Auto:Repairs
2000-01-01 open Expenses:Auto:Registration
2000-01-01 open Expenses:Clothing
2000-01-01 open Expenses:Personal-Care
2000-01-01 open Expenses:Medical:Doctor
2000-01-01 open Expenses:Medical:Dental
2000-01-01 open Expenses:Medical:Pharmacy
2000-01-01 open Expenses:Insurance:Life
2000-01-01 open Expenses:Pets
2000-01-01 open Expenses:Subscriptions
2000-01-01 open Expenses:Shopping
2000-01-01 open Expenses:Leisure:Entertainment
2000-01-01 open Expenses:Travel:Vacation
2000-01-01 open Expenses:Charity
2000-01-01 open Expenses:Gifts
2000-01-01 open Expenses:Cash-Withdrawals
2000-01-01 open Expenses:Children:Childcare
2000-01-01 open Expenses:Children:Activities
2000-01-01 open Expenses:Children:School
; ---------------------------------------------------------------- Money
2000-01-01 open Expenses:Interest:Credit-Cards
2000-01-01 open Expenses:Interest:Loans
2000-01-01 open Expenses:Bank-Fees
2000-01-01 open Expenses:Taxes:Federal
2000-01-01 open Expenses:Taxes:State
2000-01-01 open Expenses:Investment-Fees
2000-01-01 open Expenses:Misc
2000-01-01 open Expenses:Uncategorized
  note: "Lines no rule knows yet. Sort them on the Sort tab."

; ---------------------------------------------------------------- A rental (remove the ; to use; also add it to "properties" in config/settings.json)
;2000-01-01 open Income:Rental:Main-St-12:Rent
;2000-01-01 open Expenses:Rental:Main-St-12:Mortgage-Interest
;2000-01-01 open Expenses:Rental:Main-St-12:Taxes
;2000-01-01 open Expenses:Rental:Main-St-12:Insurance
;2000-01-01 open Expenses:Rental:Main-St-12:Repairs
;2000-01-01 open Expenses:Rental:Main-St-12:Cleaning-Maintenance
;2000-01-01 open Expenses:Rental:Main-St-12:Utilities
;2000-01-01 open Expenses:Rental:Main-St-12:Management
;2000-01-01 open Expenses:Rental:Main-St-12:Other
"""

ACCOUNTS = """; Balance-sheet accounts: banks, cards, loans, property.
; tools/map_accounts.py adds one for each bank account SimpleFIN finds. Rename them here before the first import if you like
; (change the name in config/simplefin-accounts.csv too). Starting balances are filled in automatically from the bank.
; role: what the account is for. note: your own notes (also editable on the Accounts page).

; ---------------------------------------------------------------- Equity
2000-01-01 open Equity:Opening-Balances
2000-01-01 open Equity:Gap-Before-SimpleFIN
"""

RULES = """pattern,scope,target,flag,note,amount
# First match wins. pattern: regex (case-insensitive) on "description | payee | memo". scope: regex on the bank account (blank = any).
# target: ledger account; @pair = transfer between two of your fed accounts (matched by amount and date); FLAG = goes to Expenses:Uncategorized.
# flag: Y = use target but still list for review. note: shown on the review list (no commas). amount: optional exact amount to tell look-alikes apart.
# The Sort tab adds rules under the next line when you tick "Every time".
# ---------------------------------------------------------------- from the Sort tab
# ---------------------------------------------------------------- transfers between your own accounts
ONLINE TRANSFER|FUNDS TRANSFER|XFER,,@pair,,
PAYMENT.*THANK YOU|AUTOPAY PAYMENT|CARD PAYMENT,,@pair,,
# ---------------------------------------------------------------- common lines
INTEREST PAID|INTEREST EARNED|DIVIDEND EARNED,,Income:Interest,,
ATM WITHDRAWAL|CASH WITHDRAWAL,,Expenses:Cash-Withdrawals,,
MONTHLY SERVICE FEE|OVERDRAFT|ATM FEE|FOREIGN TRANSACTION FEE,,Expenses:Bank-Fees,,
INTEREST CHARGE|PURCHASE INTEREST,,Expenses:Interest:Credit-Cards,,
IRS.*TAX|USATAXPYMT,,Expenses:Taxes:Federal,,
"""

HEADERS = {
    "simplefin-accounts.csv": "SimpleFIN ID,SimpleFIN name,Ledger account,Notes\n",
    "transfer-codes.csv": "cents,from,to,ledger account\n# Optional: a transfer of $X.NN between your accounts can carry a code NN naming the other account.\n",
    "property-debt.csv": "key,name,kind,ledger account,value,as of,source,rate,property,share,paid via,entity\n"
                         "# Home and rental values and loan balances the feed can't supply. kind: property | mortgage | heloc | line.\n",
    "manual-holdings.csv": "account,institution,kind,ledger account,symbol,description,shares,price,market value,total cost,contributions,as of,source\n"
                           "# Accounts with no feed (a 401(k), a 529): one row per position. kind: Taxable | Retirement | Roth | College.\n",
    "advisory-fees.csv": "account,institution,billed,rate,last fee,last fee date,ytd fees,ytd through,value,source\n",
    "investment-overrides.csv": "last4,action,note\n# not-household: leave this feed account out of Investing and net worth.\n",
    "sort-decisions.csv": "sfin_id,account,date,payee\n",
    "notes.csv": "key,note,updated\n",
    "txn-notes.csv": "sfin_id,note,updated\n",
    "review-notes.md": "",
}
SETTINGS = {"title": "My Household", "household": "Household", "subtitle": "Household money from SimpleFIN.", "mail_desk": "",
            "investment_feeds": [["", ""]], "properties": {}, "property_tags": {}, "pass_through": {}, "interest_pads": {},
            "watched_owners": ["Household"], "text": {}}
PRIVATE = "\n# Your own finances (added by tools/new_household.py): keep them off GitHub\nhousehold/\nconfig/\ninbox/\nREVIEW.md\n"


def main():
    if "--yes" not in sys.argv:
        ans = input("Set the demo family aside and start empty books? Nothing is deleted. [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("Nothing changed.")
            return
    backup = ROOT / "demo-backup" / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    backup.mkdir(parents=True)
    for rel in MOVE:
        p = ROOT / rel
        if p.exists():
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(backup / rel))
    h = ROOT / "household"
    (h / "txns").mkdir(parents=True)
    (h / "main.beancount").write_text('; Household books\n; View in Fava:  .venv\\Scripts\\fava household\\main.beancount\n\n'
                                      'option "title" "Household"\noption "operating_currency" "USD"\n\ninclude "accounts.beancount"\n'
                                      'include "categories.beancount"\ninclude "opening-balances.beancount"\ninclude "txns/*.beancount"\n', encoding="utf-8")
    (h / "accounts.beancount").write_text(ACCOUNTS, encoding="utf-8")
    (h / "categories.beancount").write_text(CATEGORIES, encoding="utf-8")
    (h / "opening-balances.beancount").write_text("; Optional. Starting balances come from the bank automatically (Equity:Gap-Before-SimpleFIN).\n"
                                                  "; To start earlier, set a balance from a statement, e.g.:\n"
                                                  ";2025-12-31 pad Assets:Bank:MyBank:Checking-1234 Equity:Opening-Balances\n"
                                                  ";2026-01-01 balance Assets:Bank:MyBank:Checking-1234  2500.00 USD\n", encoding="utf-8")
    (h / "txns" / "README.beancount").write_text("; Imported transactions: one file per month, plus SimpleFIN balances and gap pads.\n", encoding="utf-8")
    c = ROOT / "config"
    c.mkdir()
    (c / "settings.json").write_text(json.dumps(SETTINGS, indent=1) + "\n", encoding="utf-8")
    (c / "rules.csv").write_text(RULES, encoding="utf-8")
    for name, text in HEADERS.items():
        (c / name).write_text(text, encoding="utf-8")
    (ROOT / "inbox" / "simplefin").mkdir(parents=True)
    gi = ROOT / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    if "household/" not in text:
        gi.write_text(text + PRIVATE, encoding="utf-8")
    print(f"The demo family is in {backup.relative_to(ROOT)}. Empty books are ready.")
    print("Next: connect SimpleFIN:  .venv\\Scripts\\python tools\\simplefin_connect.py   (see README)")


if __name__ == "__main__":
    main()
