"""Data exchange with Mail Desk, an optional companion app (folder set as "mail_desk" in config/settings.json).

Reads  <mail_desk>\\_exports\\  (statements.csv, todo.csv, investments.csv; see its README.md)
Writes PersonalFinance\\exports\\for-maildesk.csv (+ README.md): payment, balance, autopay and shortfall rows.

Used by tools/build_dashboard.py, which runs after every import (and on the dashboard's Refresh button).
Matches are only flags: the user confirms and marks items on the Mail Desk page.
With no Mail Desk folder set, every reader returns nothing and no export is written.
"""
import csv
import glob
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).parent))
from settings import S  # noqa: E402

ENABLED = bool(S["mail_desk"])
MD_EXPORTS = Path(S["mail_desk"]) / "_exports" if ENABLED else ROOT / "no-mail-desk"
OUT_DIR = ROOT / "exports"
LOAN_TYPES = {"Mortgage", "HELOC", "Line of Credit", "Auto Loan"}
OWED_TYPES = LOAN_TYPES | {"Credit Card"}
STALE_DAYS = 75  # investment values older than this are left out (closed or not updated)

COLUMNS = ["type", "date", "last4", "to_last4", "payee", "amount", "balance", "as_of", "ledger_account",
           "owner", "account_name", "frequency", "source_id", "basis", "flag"]


def last4(text):
    m = re.findall(r"(\d{4})(?!.*\d{4})", text or "")
    return m[-1] if m else ""


def acct_last4(acct):
    """Last 4 of a balance-sheet account (Assets/Liabilities); categories have none."""
    return last4(acct) if acct.startswith(("Assets:", "Liabilities:")) else ""


def owners_by_last4():
    """Mail Desk's owner for each account number it has seen (statement and investment rows)."""
    out = {}
    for r in _rows("statements.csv") + _rows("investments.csv"):
        for k in (r.get("last4", ""), r.get("feed_last4", "")):
            if re.fullmatch(r"\d{4}", k or "") and r.get("owner") and r["owner"] != "UNKNOWN":
                out.setdefault(k, r["owner"])
    return out


def _rows(name):
    p = MD_EXPORTS / name
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _num(s):
    try:
        return float(str(s).replace(",", "").replace("$", ""))
    except ValueError:
        return None


# ---------------------------------------------------------------- reading Mail Desk
def statement_balances():
    """Newest statement balance per ledger account: {ledger_account: {...}} (loans/cards owed are positive)."""
    best = {}
    for r in _rows("statements.csv"):
        acct, bal = r.get("ledger_account", ""), _num(r.get("balance"))
        if not acct or bal is None:
            continue
        if acct not in best or r["statement_date"] > best[acct]["date"]:
            best[acct] = {"date": r["statement_date"], "balance": bal, "doc_type": r["doc_type"], "apr": r.get("apr", ""),
                          "file": r.get("file_path", ""), "institution": r.get("institution", ""), "title": r.get("title", "")}
    return best


def todos():
    out = []
    for r in _rows("todo.csv"):
        out.append({"due": r.get("due_date", ""), "action": r.get("action", ""), "owner": r.get("owner", ""),
                    "institution": r.get("institution", ""), "title": r.get("title", ""), "amount": _num(r.get("amount_due")),
                    "last4": r.get("last4", ""), "feed_last4": r.get("feed_last4", ""), "ledger": r.get("ledger_account", ""),
                    "notes": r.get("notes", ""), "file": r.get("file_path", ""), "key": r.get("mark_key", "")})
    return out


def not_household():
    """SimpleFIN investment accounts that aren't ours (parents'), by last 4."""
    p = ROOT / "config" / "investment-overrides.csv"
    if not p.exists():
        return set()
    with open(p, encoding="utf-8") as f:
        return {r["last4"].strip() for r in csv.DictReader(l for l in f if not l.startswith("#")) if r["action"].strip() == "not-household"}


def statement_investments(today, feed_last4s, manual_institutions):
    """Investment accounts from Mail Desk statements that no other source covers (newest value per account)."""
    skip = {}
    p = ROOT / "config" / "investment-overrides.csv"
    if p.exists():
        with open(p, encoding="utf-8") as f:
            for r in csv.DictReader(l for l in f if not l.startswith("#")):
                if r["action"].strip() in ("skip", "not-household"):
                    skip[r["last4"].strip()] = r["note"]
    best, skipped = {}, []
    for r in _rows("investments.csv"):
        key = r["link_id"] or r["account"]
        if key not in best or r["as_of"] > best[key]["as_of"]:
            best[key] = r
    out = []
    for r in best.values():
        l4, why = r.get("last4", ""), None
        if l4 in skip:
            why = skip[l4]
        elif l4 and l4 in feed_last4s:
            why = "in the SimpleFIN feed"
        elif r["institution"] in manual_institutions:
            why = "entered by hand (manual-holdings.csv)"
        elif (today - date.fromisoformat(r["as_of"])).days > STALE_DAYS:
            why = f"last value {r['as_of']} (stale or closed)"
        if why:
            skipped.append({"account": f"{r['institution']} {r['account']} {l4}".strip(), "why": why})
            continue
        u = (r["account"] + " " + r["group"]).upper()
        kind = ("Roth" if "ROTH" in u else "College" if "COLLEGE" in u or "UTMA" in u or "EDUCATION" in u
                else "Retirement" if "IRA" in u or "RETIRE" in u else "Taxable")
        out.append({"inst": r["institution"], "name": f"{r['account']} ({l4})" if l4 else r["account"], "kind": kind,
                    "bal": _num(r["value"]) or 0.0, "asOf": r["as_of"], "pos": [], "statement": True, "source": r["source"]})
    return out, skipped


def card_statements(year):
    """Latest credit card statement per card, plus interest charged on this year's statements: {last4: {...}}."""
    cards = {}
    for r in _rows("statements.csv"):
        if r.get("doc_type") != "Credit Card":
            continue
        key = r.get("feed_last4") or r.get("last4")
        c = cards.setdefault(key, {"interestYtd": 0.0, "statements": 0})
        if r["statement_date"].startswith(str(year)):
            c["interestYtd"] += _num(r.get("interest_charged")) or 0.0
            c["statements"] += 1
        if r["statement_date"] >= c.get("stmtDate", ""):
            c.update({"stmtDate": r["statement_date"], "stmtBal": _num(r.get("balance")), "due": r.get("due_date", ""),
                      "amountDue": _num(r.get("amount_due")), "autopay": r.get("autopay", ""), "paysFrom": r.get("pays_from", ""),
                      "lastInterest": _num(r.get("interest_charged")), "apr": r.get("apr", ""), "owner": r.get("owner", ""),
                      "institution": r.get("institution", ""), "title": r.get("title", ""), "file": r.get("file_path", ""),
                      "last4": key, "ledger": r.get("ledger_account", "")})
    return cards


# ---------------------------------------------------------------- statement bills (Mail Desk) in the cash forecast
# What an autopay drafts, from the newest statement (first rule that applies):
#   1. the notes name the draft amount ("Autopay $123", "AutoPay $45.67", "Autopay takes the $89 minimum");
#      a range ("$0-$300") or an estimate ("~$123") doesn't count;
#   2. the notes say the autopay pays the full balance ("Autopay full balance", "Full-balance autopay") -> statement balance;
#   3. otherwise the statement's amount due (the minimum payment, or the loan's installment).
EXPLICIT_RE = re.compile(r"auto-?pay(?:ment)?\s+(?:takes\s+(?:the\s+)?|of\s+|is\s+)?\$(\d[\d,]*(?:\.\d\d)?)(?![\d,.]*\s*-\s*\$)", re.I)
FULL_RE = re.compile(r"auto-?pay\w*\s+(?:of\s+)?(?:the\s+)?(?:full|statement|new)\s+balance|full[- ]balance\s+auto-?pay"
                     r"|auto-?pays?\s+in\s+full", re.I)
PAYER_NOTE_RE = re.compile(r"\bfrom\s+(?:[A-Za-z]+\s+){0,3}(\d{4})\b")
INST_WORDS = {"wells fargo": ("wells fargo", "wf "), "american express": ("amex", "american express"),
              "bank of america": ("bank of america",), "usaa": ("usaa credit card",), "citibank": ("citi",)}


def draft_amount(r):
    """(amount, basis) an autopay takes for statement row r; rules above."""
    notes = r.get("notes", "")
    m = EXPLICIT_RE.search(notes)
    if m:
        return _num(m.group(1)), "notes amount"
    bal = _num(r.get("balance"))
    if FULL_RE.search(notes) and bal:
        return bal, "statement balance"
    return _num(r.get("amount_due")), "amount due"


def _inst_words(inst):
    i = (inst or "").lower()
    for k, v in INST_WORDS.items():
        if i.startswith(k):
            return v
    return (i.split()[0],) if i else ()


def current_bills(today):
    """Newest card/loan statement per account whose due date hasn't passed and that isn't marked paid."""
    best = {}
    for r in _rows("statements.csv"):
        if r.get("doc_type") not in OWED_TYPES:
            continue
        key = r.get("feed_last4") or r.get("last4")
        if key and (key not in best or r["statement_date"] > best[key]["statement_date"]):
            best[key] = r
    return [r for r in best.values() if r.get("due_date", "") >= today.isoformat()
            and r.get("status") != "Paid" and not r.get("paid_on")]


def _already_paid(r, amt, payments):
    """A feed payment to this card/loan after the statement date for this amount (the draft has posted)."""
    keys = {k for k in (r.get("last4"), r.get("feed_last4")) if re.fullmatch(r"\d{4}", k or "")}
    for t in payments:
        if t["d"] <= r["statement_date"] or abs(abs(t["a"]) - amt) > max(1.0, amt * 0.01):
            continue
        if (r.get("ledger_account") and r["ledger_account"] in t["accts"]) or any(k in t["text"] for k in keys):
            return t
    return None


def statement_bills(today, items, banks, payments):
    """Put Mail Desk's real card and loan bills into the cash forecast.

    items:    predicted lines (household recurring() + side_forecast items), each {d, p, n, b, a, cat, ...}
    banks:    {last4: ledger account} of every bank account that has a forecast
    payments: feed lines [{d, a, accts, text}], to skip a bill whose draft already posted
    Autopay bill: its feed prediction (same card/loan, or same lender from the same paying account near the due date) is
    replaced by the statement amount (draft_amount) on the due date, from the paying account: Mail Desk's pays_from, else
    the account the feed prediction came from, else an account named in the notes ("from Checking 1234").
    Bill to pay by hand (autopay No, or Mail Desk status Open + action Pay): added as kind "manual", amount due.
    Returns (items, unplaced). unplaced = bills whose paying account has no forecast (unknown, or not in the feed): exported
    but not projected. Every item carries src ("feed" or "stmt:<last4>:<statement date>"), basis and flag.
    """
    items = [{**i, "src": i.get("src", "feed"), "basis": i.get("basis", "feed history"), "flag": i.get("flag", "")} for i in items]
    horizon = (today + timedelta(days=35)).isoformat()
    bills = []
    for r in current_bills(today):
        l4 = r.get("feed_last4") or r.get("last4")
        ap = r.get("autopay", "").strip().lower()
        manual = (ap == "no" and r.get("status") not in ("Done", "Paid")) or (r.get("status") == "Open" and r.get("action") == "Pay")
        if ap == "yes":
            amt, basis = draft_amount(r)
            if amt and not _already_paid(r, amt, payments):
                bills.append({"r": r, "l4": l4, "payer": last4(r.get("pays_from", "")), "amt": amt, "basis": basis, "kind": "autopay"})
        if manual:
            amt = _num(r.get("amount_due"))
            if amt:
                bills.append({"r": r, "l4": l4, "payer": last4(r.get("pays_from", "")), "amt": amt, "basis": "amount due",
                              "kind": "manual"})

    # Pair autopay bills with the feed predictions they replace; best pairs first, each prediction used once.
    pairs = []
    for bi, b in enumerate(bills):
        if b["kind"] != "autopay":
            continue
        r, due = b["r"], date.fromisoformat(b["r"]["due_date"])
        keys = {k for k in (r.get("last4"), r.get("feed_last4")) if re.fullmatch(r"\d{4}", k or "")}
        words = _inst_words(r.get("institution"))
        for ii, i in enumerate(items):
            if i["a"] >= 0 or i["src"] != "feed" or not i["b"].startswith("Assets:Bank"):
                continue
            if b["payer"] in banks and i["b"] != banks[b["payer"]]:
                continue
            days = abs((date.fromisoformat(i["d"]) - due).days)
            text = f"{i['p']} {i.get('n', '')}".lower()
            if (r.get("ledger_account") and i.get("cat") == r["ledger_account"]) or acct_last4(i.get("cat", "")) in keys \
                    or any(k in text for k in keys):
                pairs.append((0, days, bi, ii))
            elif b["payer"] in banks and words and any(w in text for w in words) and days <= 12 \
                    and 0.5 <= abs(i["a"]) / b["amt"] <= 2:
                pairs.append((1, days, bi, ii))
    used_b, used_i, match = set(), set(), {}
    for _, _, bi, ii in sorted(pairs):
        if bi not in used_b and ii not in used_i:
            used_b.add(bi)
            used_i.add(ii)
            match[bi] = ii

    out = [i for ii, i in enumerate(items) if ii not in used_i]
    unplaced = []
    for bi, b in enumerate(bills):
        r = b["r"]
        old = items[match[bi]] if bi in match else None
        note = PAYER_NOTE_RE.search(r.get("notes", ""))
        payer = b["payer"] or (last4(old["b"]) if old else "") or (note.group(1) if note else "")
        how = "pays_from" if b["payer"] else "feed" if old else "notes" if payer else ""
        acct = banks.get(payer, "")
        flags = []
        if b["kind"] == "manual":
            flags.append("pay by hand: " + ("autopay is off" if r.get("autopay", "").strip().lower() == "no" else "Mail Desk says Open / Pay"))
        if not payer:
            flags.append("paying account unknown")
        elif not acct:
            flags.append(f"paying account {payer} has no feed forecast")
        elif how != "pays_from":
            flags.append(f"paying account from the {how}")
        if old:
            flags.append(f"replaces feed guess {-old['a']:.2f} on {old['d']}")
        name = f"{r.get('institution', '')} {b['l4']}".strip()
        item = {"d": r["due_date"], "p": f"{name} {r['doc_type'].lower()} ({'pay by hand' if b['kind'] == 'manual' else 'autopay'})",
                "n": r.get("title", ""), "b": acct, "a": -round(b["amt"], 2),
                "cat": r.get("ledger_account", "") or (old or {}).get("cat", ""),
                "every": "statement", "seen": 0, "src": f"stmt:{b['l4']}:{r['statement_date']}", "basis": b["basis"],
                "flag": "; ".join(flags), "to": b["l4"], "payer": payer, "kind": b["kind"], "owner": r.get("owner", "")}
        (out if acct and item["d"] <= horizon else unplaced).append(item)
    return sorted(out, key=lambda x: x["d"]), sorted(unplaced, key=lambda x: x["d"])

# ---------------------------------------------------------------- matching to-dos with the feed
def likely_paid(todo, txns):
    """A feed payment for this to-do: the paid account's last 4 (or ledger account) and the amount agree, near the due date."""
    if not todo["amount"] or not todo["due"]:
        return None
    keys = {k for k in (todo["last4"], todo["feed_last4"]) if re.fullmatch(r"\d{4}", k or "")}
    due = date.fromisoformat(todo["due"])
    for t in sorted(txns, key=lambda t: t["d"], reverse=True):
        d = date.fromisoformat(t["d"])
        if not (due - timedelta(days=30) <= d <= due + timedelta(days=10)):
            continue
        if abs(abs(t["a"]) - todo["amount"]) > max(1.0, todo["amount"] * 0.01):
            continue
        accts = [a for a, _ in t["post"]]
        text = " ".join([t["p"], t["n"], *accts])
        if (todo["ledger"] and todo["ledger"] in accts) or any(k in text for k in keys):
            return {"d": t["d"], "a": abs(t["a"]), "from": t["b"].split(":")[-1]}
    return None


# ---------------------------------------------------------------- writing for Mail Desk
def raw_balances():
    """Every account in the newest SimpleFIN pull, household or not (set-aside accounts too)."""
    pulls = [p for p in sorted(glob.glob(str(ROOT / "inbox" / "simplefin" / "*.json"))) if not p.endswith("_balances.json")]
    if not pulls:
        return []
    with open(ROOT / "config" / "simplefin-accounts.csv", encoding="utf-8") as f:
        amap = {r["SimpleFIN ID"]: r for r in csv.DictReader(f)}
    seen, known = {}, owners_by_last4()
    for run in json.load(open(pulls[-1], encoding="utf-8")):
        conns = {c["conn_id"]: c["name"] for c in run.get("connections", [])}
        for a in run.get("accounts", []):
            m = amap.get(a["id"], {})
            led = m.get("Ledger account", "")
            note = m.get("Notes", "") + " " + a["name"]
            name = re.sub(r"\s+", " ", re.sub(r"[^ -~]", "", a["name"])).strip()
            l4 = acct_last4(led) or last4(name)  # the ledger number wins for reissued cards (the bank may show a new card number)
            # Owner: Mail Desk's name for this account number first, then what the account mapping says.
            owner = known.get(l4) or known.get(last4(name))
            if not owner:
                owner = (S["household"] if led and led != "SKIP" else
                         next((o for rx, o in S["owner_rules"] if re.search(rx, note)), ""))
            bal = float(a["balance"])
            seen[a["id"]] = {"last4": l4, "account_name": name,
                             "institution": conns.get(a.get("conn_id"), ""), "ledger": "" if led == "SKIP" else led, "owner": owner,
                             "balance": abs(bal) if bal < 0 else bal, "owed": bal < 0, "signed": bal,
                             "mapped": a["id"] in amap, "note": m.get("Notes", ""),
                             "as_of": datetime.fromtimestamp(int(a["balance-date"]), timezone.utc).date().isoformat()}
    return list(seen.values())


def owner_of(acct):
    return next((o for part, o in S["owner_by_account"] if part in acct), S["household"])


def write_export(today, txns, recurring, projection, fed, unplaced=None):
    """exports/for-maildesk.csv: payment / balance / autopay / shortfall rows. Written atomically."""
    if not ENABLED:
        return {}
    rows = []
    since = (today - timedelta(days=45)).isoformat()
    for t in txns:
        if t["d"] < since or t["a"] >= 0 or not t["b"].startswith("Assets:Bank"):
            continue
        other = next((a for a, _ in t["post"] if a != t["b"]), "")
        rows.append({"type": "payment", "date": t["d"], "last4": last4(t["b"]), "to_last4": acct_last4(other), "payee": t["p"] or t["n"],
                     "amount": f"{-t['a']:.2f}", "ledger_account": other, "owner": S["household"],
                     "account_name": t["b"].split(":")[-1], "source_id": t.get("id", "")})
    raws = raw_balances()
    for b in raws:
        rows.append({"type": "balance", "last4": b["last4"], "balance": f"{b['balance']:.2f}", "as_of": b["as_of"],
                     "ledger_account": b["ledger"], "owner": b["owner"], "account_name": f"{b['institution']} {b['account_name']}".strip(),
                     "payee": "owed" if b["owed"] else ""})
    bal_owner = {b["last4"]: b["owner"] for b in raws if b["owner"]}
    own = lambda acct: bal_owner.get(last4(acct)) or owner_of(acct)
    for r in list(recurring) + list(unplaced or []):
        if r["a"] >= 0 or (r["b"] and not r["b"].startswith("Assets:Bank")):
            continue
        stmt = r.get("src", "feed") != "feed"
        rows.append({"type": "manual" if r.get("kind") == "manual" else "autopay", "date": r["d"],
                     "last4": last4(r["b"]) if r["b"] else r.get("payer", ""),
                     "to_last4": r.get("to") or acct_last4(r["cat"]), "payee": r["p"],
                     "amount": f"{-r['a']:.2f}", "ledger_account": r["cat"],
                     "owner": r["owner"] if stmt and r.get("owner") else own(r["b"]),
                     "account_name": r["b"].split(":")[-1], "frequency": r["every"],
                     "source_id": r["src"] if stmt else "", "basis": r.get("basis", "feed history"), "flag": r.get("flag", "")})
    for acct, o in projection.items():
        if o["low"] < 0:
            li = o["lowItem"] or {}
            rows.append({"type": "shortfall", "date": o["lowDate"], "last4": last4(acct), "payee": li.get("p", ""),
                         "amount": f"{-o['low']:.2f}", "balance": f"{o['now']:.2f}", "as_of": today.isoformat(),
                         "ledger_account": acct, "owner": own(acct), "account_name": acct.split(":")[-1],
                         "source_id": li["src"] if li.get("src", "feed") != "feed" else "",
                         "flag": "; ".join(f"{x['p']} {-x['a']:.2f} on {x['d']}" for x in o.get("stmtItems", [])
                                           if x["d"] <= o["lowDate"])})
    OUT_DIR.mkdir(exist_ok=True)
    tmp = OUT_DIR / "for-maildesk.csv.tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in COLUMNS})
    os.replace(tmp, OUT_DIR / "for-maildesk.csv")
    return {k: sum(1 for r in rows if r["type"] == k) for k in ("payment", "balance", "autopay", "manual", "shortfall")}


def projection(today, recurring, bank_balances, days=35):
    """Running balance of each bank account through the predicted items; lowest point per account."""
    end = (today + timedelta(days=days)).isoformat()
    run = dict(bank_balances)
    out = {a: {"now": v, "low": v, "lowDate": today.isoformat(), "lowItem": None, "stmtItems": []} for a, v in run.items()}
    for r in sorted(recurring, key=lambda r: r["d"]):
        if r["d"] > end or r["b"] not in run:
            continue
        run[r["b"]] += r["a"]
        if r.get("src", "feed") != "feed":
            out[r["b"]]["stmtItems"].append(r)
        if run[r["b"]] < out[r["b"]]["low"]:
            out[r["b"]].update(low=run[r["b"]], lowDate=r["d"], lowItem=r)
    return out
