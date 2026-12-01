"""Household-specific settings, read from config/settings.json.

Everything that names this household (title, owner label, properties, set-aside accounts, optional Mail Desk link,
notes shown on the tabs) lives in that one file, so the code itself is the same for every household.
Missing keys fall back to the defaults below, which suit a plain household with no extras.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "config" / "settings.json"

DEFAULTS = {
    "title": "Household Finances",
    "household": "Household",            # owner label for the household's own accounts
    "subtitle": "Household money from SimpleFIN.",
    "mail_desk": "",                      # folder of the optional Mail Desk app; "" = not used
    "investment_feeds": [["", ""]],       # [institution starts with, account name contains]; ["", ""] = every investment-looking account
    "properties": {},                     # key: [name, mortgage ledger account]
    "property_tags": {},                  # key: regex on the bank text / Quicken tag that names the property
    "llc_feed": {},                       # last4 of an LLC checking account in the feed: property key
    "pass_through": {},                   # ledger account: label (money handled for someone else, or a business)
    "side_accounts": {},                  # last4: [ledger name, display name, owner] for accounts outside the books
    "rent_accounts": [],                  # last4s of side accounts that collect rent
    "owner_rules": [],                    # [regex on the account note, owner] for feed accounts outside the books
    "owner_by_account": [],               # [text in the ledger account, owner]
    "watched_owners": ["Household"],      # owners whose accounts get low-balance alerts
    "household_match": "",                # regex: a bill's entity belongs to the household
    "interest_pads": {},                  # loan ledger account: interest expense account (interest booked from balance changes)
    "llc_name": "LLC",                    # how the page names the LLC owners
    "rental_app": {"file": "", "match": {}, "rent_from_app": []},  # optional CSV of rent charged and payments from a rental-management app
                                          # (columns: kind, property, unit, tenant, date, amount, method, reference, month,
                                          # charge_type); "match": {property key: regex on its address}, else property_tags;
                                          # "rent_from_app": property keys (or "all") whose Rent figure comes from it, not bank deposits
    "quicken_groups": [],                 # [Quicken category prefix, dashboard group] for tools/quicken_baseline.py
    "demo": False,                        # true = fictional demo: read-only page with a banner
    "text": {                             # free-text notes shown on the tabs (HTML allowed)
        "rental": "",
        "net_worth_missing": "",
        "income_hint": "salary, interest",
        "lines_hint": "",
        "investing": [],
        "overrides_hint": "",
    },
}


def load():
    s = json.loads(json.dumps(DEFAULTS))
    if FILE.exists():
        user = json.loads(FILE.read_text(encoding="utf-8"))
        text = {**s["text"], **user.get("text", {})}
        s.update(user)
        s["text"] = text
    if __import__("os").environ.get("HFM_DEMO") == "1":  # build the read-only online demo page
        s["demo"] = True
    return s


S = load()


def investment_feed(inst, name):
    """Does a feed account at this institution belong on the Investing tab?"""
    u = name.upper()
    for prefix, contains in S["investment_feeds"]:
        if inst.startswith(prefix) and (not contains or contains.upper() in u):
            if prefix or contains:
                return True
            return bool(__import__("re").search(r"IRA|401|403|BROKERAGE|ROTH|UTMA|529|INVEST|WROS|HSA", u))
    return False
