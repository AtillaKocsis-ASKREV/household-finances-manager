"""Build dashboard/household-dashboard.html from the household ledger and the latest SimpleFIN pull.

Run:  .venv\\Scripts\\python tools\\build_dashboard.py
Tabs: Home, Spending, Bills & Income, Investing, Property & Debt, Rental Property, Business.
Sources: household/main.beancount, inbox/simplefin (holdings), config/property-debt.csv,
and the optional Mail Desk app (folder in config/settings.json). The output holds balances and is not in git.
"""
import csv
import glob
import json
import re
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import openpyxl

import maildesk
from settings import S, investment_feed
from beancount import loader
from beancount.core import data

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "household" / "main.beancount"
TEMPLATE = ROOT / "dashboard" / "template.html"
OUT = ROOT / "dashboard" / "household-dashboard.html"

# Household-specific lists come from config/settings.json (see tools/settings.py).
PROPERTIES = {k: tuple(v) for k, v in S["properties"].items()}  # property -> (name, its mortgage), so rental cash flow counts the full payment
LLC_FEED = S["llc_feed"]  # LLC checking account in the feed (last 4) -> its property, sorted by config/llc-rules.csv
PASS_THROUGH = S["pass_through"]  # money that moves through the household for someone else, or into a business
BANKISH = ("Assets:Bank", "Assets:Cash", "Liabilities:Card", "Liabilities:Loan", "Liabilities:Mortgage")


def label(acct):
    return acct.split(":")[-1].replace("-", " ")


def add_month(d):
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    for dd in (d.day, 30, 29, 28):
        try:
            return date(y, m, dd)
        except ValueError:
            continue


def recurring(txns, fed, today):
    """Predict the next 35 days of repeating bank/card lines (bills, card payments, pay, rent)."""
    groups = defaultdict(list)
    for t in txns:
        # Every fed bank/card leg counts, so a transfer shows as money out of one account and into the other.
        for acct, amt in t["post"]:
            if acct not in fed or not acct.startswith(("Assets:Bank", "Liabilities:Card")):
                continue
            other = next((a for a, _ in t["post"] if a != acct), "")
            if other.startswith(("Assets:Business", "Income:Business")):
                continue  # business and LLC money moves when needed, not on a schedule
            if acct.startswith("Liabilities:Card") and other.startswith("Assets:Bank"):
                continue  # a card payment is listed once, from the paying bank
            words = re.findall(r"[a-z']{2,}", (t["p"] or t["n"]).lower())
            if not words or words[0] == "atm":
                continue
            leg = {**t, "b": acct, "a": amt, "c": other}
            groups[(acct, " ".join(words[:3]), amt < 0)].append(leg)
    # Split each payee by amount, so two mortgages with one servicer stay two bills.
    clusters = []
    for ts in groups.values():
        cur = []
        for t in sorted(ts, key=lambda t: abs(t["a"])):
            if cur and abs(t["a"]) > abs(cur[0]["a"]) * (1.05 if t["b"].startswith("Liabilities:Card") else 1.15):
                clusters.append(cur)
                cur = []
            cur.append(t)
        clusters.append(cur)
    out = []
    for ts in clusters:
        dates = sorted({date.fromisoformat(t["d"]) for t in ts})
        if len(dates) < 2 or len({d.strftime("%Y-%m") for d in dates}) < 2:
            continue
        gap = statistics.median([(b - a).days for a, b in zip(dates, dates[1:])])
        if not (12 <= gap <= 18 or 25 <= gap <= 35):
            continue
        last = max(ts, key=lambda t: t["d"])
        amounts = [abs(t["a"]) for t in ts]
        if abs(last["a"]) < 20 or max(amounts) > 2.5 * min(amounts):
            continue
        ld = date.fromisoformat(last["d"])
        if (today - ld).days > 45:
            continue
        step = (lambda d: add_month(d)) if gap >= 25 else (lambda d: d + timedelta(days=round(gap)))
        nxt = step(ld)  # the last one already happened; a due date up to 3 days back may just not have posted yet
        while nxt <= today - timedelta(days=3):
            nxt = step(nxt)
        if nxt > today + timedelta(days=35):
            continue
        out.append({"d": nxt.isoformat(), "p": last["p"] or last["n"], "n": last["n"], "b": last["b"], "a": round(last["a"], 2),
                    "cat": last["c"], "every": "monthly" if gap >= 25 else "twice a month", "seen": len(ts)})
    return sorted(out, key=lambda x: x["d"])


def mail_desk(today):
    """Upcoming items from the newest Mail Desk log's Autopay sheet."""
    logs = sorted(Path(S["mail_desk"]).glob("MailLog_*.xlsx")) if S["mail_desk"] else []
    if not logs:
        return None, []
    ws = openpyxl.load_workbook(logs[-1], read_only=True, data_only=True)["Autopay"]
    rows = []
    for r in list(ws.iter_rows(values_only=True))[1:]:
        if not r[0] or not r[1]:
            continue
        try:
            d = r[0] if isinstance(r[0], (datetime, date)) else datetime.strptime(str(r[0])[:10], "%Y-%m-%d")
        except ValueError:
            continue
        d = d.date() if isinstance(d, datetime) else d
        if d < today - timedelta(days=3):
            continue
        rows.append({"d": d.isoformat(), "acct": r[1], "last4": str(r[2] or ""), "entity": r[3] or "",
                     "min": r[4], "max": r[5], "from": r[6] or "?", "basis": r[7] or ""})
    return logs[-1].name, rows


def holdings():
    """Investment accounts with positions from the newest SimpleFIN pull ("investment_feeds" in config/settings.json)."""
    pulls = [p for p in sorted(glob.glob(str(ROOT / "inbox" / "simplefin" / "*.json"))) if not p.endswith("_balances.json")]
    if not pulls:
        return None, []
    accts = {}
    for run in json.load(open(pulls[-1], encoding="utf-8")):
        conns = {c["conn_id"]: c["name"] for c in run.get("connections", [])}
        for a in run.get("accounts", []):
            inst, name = conns.get(a.get("conn_id"), ""), re.sub(r"\s+", " ", a["name"])
            u = name.upper()
            if not investment_feed(inst, name):
                continue
            kind = ("Roth" if "ROTH" in u else "College" if "UTMA" in u or "EDUCATION" in u
                    else "Retirement" if "IRA" in u or "401" in u else "Taxable")
            pos = [{"sym": h.get("symbol") or "", "desc": h.get("description", ""), "sh": float(h.get("shares") or 0),
                    "mv": float(h.get("market_value") or 0)} for h in a.get("holdings") or []]
            accts[a["id"]] = {"inst": inst.split()[0], "name": name, "kind": kind, "bal": float(a["balance"]),
                              "asOf": datetime.fromtimestamp(int(a["balance-date"]), timezone.utc).date().isoformat(),
                              "pos": [p for p in pos if abs(p["mv"]) >= 0.5]}
    notours = maildesk.not_household()
    return Path(pulls[-1]).name, [a for a in accts.values() if abs(a["bal"]) >= 0.5 and maildesk.last4(a["name"]) not in notours]


FEE_RE = re.compile(r"ASSET ADVISOR|ADVISORY FEE|ADV FEE|MANAGEMENT FEE|WRAP FEE|PROGRAM FEE", re.I)


def advisory_fees(today):
    """Advisory fees per investment account: found in the SimpleFIN feed, plus statement figures from config/advisory-fees.csv."""
    out, seen, latest = {}, set(), {}
    for p in sorted(glob.glob(str(ROOT / "inbox" / "simplefin" / "*.json"))):
        if p.endswith("_balances.json"):
            continue
        for run in json.load(open(p, encoding="utf-8")):
            conns = {c["conn_id"]: c["name"] for c in run.get("connections", [])}
            for a in run.get("accounts", []):
                inst, name = conns.get(a.get("conn_id"), ""), re.sub(r"\s+", " ", a["name"])
                if not investment_feed(inst, name):
                    continue
                latest[name] = (inst.split()[0], float(a["balance"]))
                for t in a.get("transactions", []):
                    if t["id"] in seen or not FEE_RE.search(t.get("description", "")) or float(t["amount"]) >= 0:
                        continue
                    seen.add(t["id"])
                    d = datetime.fromtimestamp(int(t["posted"] or t["transacted_at"]), timezone.utc).date()
                    out.setdefault(name, []).append({"d": d.isoformat(), "a": -float(t["amount"]), "desc": t["description"]})
    rows = []
    for name, fees in out.items():
        fees.sort(key=lambda x: x["d"])
        inst, value = latest[name]
        last90 = [f for f in fees if f["d"] > (today - timedelta(days=91)).isoformat()]
        annual = sum(f["a"] for f in last90) * 4
        rows.append({"account": name, "inst": inst, "billed": "from the feed", "value": value, "fees": fees,
                     "last": fees[-1]["a"], "lastDate": fees[-1]["d"], "annual": annual,
                     "rate": annual / value * 100 if value else 0, "seen": sum(f["a"] for f in fees),
                     "seenFrom": fees[0]["d"], "source": "SimpleFIN feed: " + ", ".join(sorted({f["desc"] for f in fees}))})
    p = ROOT / "config" / "advisory-fees.csv"
    if p.exists():
        with open(p, encoding="utf-8") as f:
            for r in csv.DictReader(l for l in f if not l.startswith("#")):
                value, rate = float(r["value"]), float(r["rate"])
                rows.append({"account": r["account"], "inst": r["institution"], "billed": r["billed"], "value": value,
                             "last": float(r["last fee"]), "lastDate": r["last fee date"], "annual": value * rate / 100,
                             "rate": rate, "ytd": float(r["ytd fees"]), "ytdThrough": r["ytd through"], "source": r["source"]})
    return rows


def manual_holdings():
    """Accounts with no feed, from config/manual-holdings.csv (one row per position)."""
    p = ROOT / "config" / "manual-holdings.csv"
    if not p.exists():
        return []
    accts = {}
    with open(p, encoding="utf-8") as f:
        for r in csv.DictReader(l for l in f if not l.startswith("#")):
            a = accts.setdefault(r["account"], {"inst": r["institution"], "name": r["account"], "kind": r["kind"], "bal": 0.0,
                                                "asOf": r["as of"], "pos": [], "manual": True, "source": r["source"]})
            mv = float(r["market value"] or 0)
            a["bal"] += mv
            a["asOf"] = min(a["asOf"], r["as of"])
            a["pos"].append({"sym": r["symbol"], "desc": r["description"], "sh": float(r["shares"] or 0), "mv": mv,
                             "cost": float(r["total cost"] or 0), "contrib": float(r["contributions"] or 0)})
    return list(accts.values())


SIDE_ACCOUNTS = {k: tuple(v) for k, v in S["side_accounts"].items()}  # checking accounts outside the household books, forecast from the raw feed
RENT_ACCOUNTS = set(S["rent_accounts"])  # tenants pay in many small payments: rent repeats last month's receipts
RENT_RE = re.compile(r"zelle|venmo|mobile deposit", re.I)
DRAW_RE = re.compile(r"online transfer", re.I)
HORIZON = 35


def side_raw():
    """Every saved feed line of the set-aside checking accounts, by ledger name, and each one's newest balance."""
    raw, bal = {v[0]: {} for v in SIDE_ACCOUNTS.values()}, {}
    for p in sorted(glob.glob(str(ROOT / "inbox" / "simplefin" / "*.json"))):
        if p.endswith("_balances.json"):
            continue
        for run in json.load(open(p, encoding="utf-8")):
            for a in run.get("accounts", []):
                l4 = maildesk.last4(a["name"])
                if l4 not in SIDE_ACCOUNTS or "CARD" in a["name"].upper():
                    continue
                acct = SIDE_ACCOUNTS[l4][0]
                bal[acct] = (float(a["balance"]), datetime.fromtimestamp(int(a["balance-date"]), timezone.utc).date().isoformat())
                for t in a.get("transactions", []):
                    if t.get("posted") and not t.get("pending"):
                        raw[acct][t["id"]] = t
    return raw, bal


def llc_lines():
    """LLC checking feed lines ("llc_feed" in settings) sorted into rent, mortgage and Schedule E lines for the Rental tab."""
    rules = []
    if not LLC_FEED or not (ROOT / "config" / "llc-rules.csv").exists():
        return []
    with open(ROOT / "config" / "llc-rules.csv", encoding="utf-8") as f:
        for r in csv.DictReader(l for l in f if not l.startswith("#")):
            rules.append((re.compile(r["pattern"] or ".", re.I), r["sign"].strip(), r["line"].strip()))
    raw, _ = side_raw()
    out = []
    for l4, prop in LLC_FEED.items():
        for t in raw.get(SIDE_ACCOUNTS[l4][0], {}).values():
            amt = round(float(t["amount"]), 2)
            line = next((ln for rx, sg, ln in rules if rx.search(t["description"]) and (not sg or (sg == "+") == (amt > 0))), "Other")
            if line == "Transfer":
                continue
            out.append({"d": datetime.fromtimestamp(int(t["posted"]), timezone.utc).date().isoformat(), "prop": prop,
                        "line": line, "a": amt if line == "Rent" else -amt, "p": (t.get("payee") or t["description"])[:40]})
    return sorted(out, key=lambda x: x["d"])


def rental_app():
    """Rent charged and payments received from the rental-management app's export ("rental_app" in settings), each row
    matched to a property by its address. Missing file = nothing (the Rental tab then shows bank deposits only)."""
    cfg = {"file": "", "match": {}, **(S.get("rental_app") or {})}
    f = Path(cfg["file"]) if cfg["file"] else None
    if f and not f.is_absolute():
        f = ROOT / f
    if not f or not f.exists():
        return {"file": "", "rows": []}
    match = [(k, re.compile(rx, re.I)) for k, rx in ({**S["property_tags"], **cfg["match"]}).items() if k in PROPERTIES]
    rows = []
    with open(f, encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            key = next((k for k, rx in match if rx.search(r["property"])), None)
            if not key or r["kind"] not in ("charge", "payment"):
                continue
            rows.append({"k": key, "kind": r["kind"][0], "unit": r.get("unit", ""), "who": r.get("tenant", ""), "d": r["date"],
                         "a": round(float(r["amount"] or 0), 2), "m": r["month"], "ct": r.get("charge_type", ""),
                         "how": r.get("method", ""), "ref": r.get("reference", "")})
    return {"file": str(f.relative_to(ROOT)) if f.is_relative_to(ROOT) else str(f),
            "asOf": datetime.fromtimestamp(f.stat().st_mtime).date().isoformat(), "rows": rows}


def baseline():
    """2025 from Quicken (config/baseline-2025.csv, made by tools/quicken_baseline.py): spending groups and rent by property."""
    f = ROOT / "config" / "baseline-2025.csv"
    if not f.exists():
        return []
    with open(f, encoding="utf-8") as fh:
        return [{"g": r["group"], "tag": r["tag"], "m": r["month"], "a": float(r["amount"])}
                for r in csv.DictReader(fh) if not r["group"].startswith("-") or r["group"] == "-Rent"]


def side_forecast(today):
    """Cash forecast for checking accounts outside the household books: repeating lines from the feed; for rent-collecting
    accounts, rent as last month's receipts."""
    raw, bal = side_raw()
    first = today.replace(day=1)
    last_month = (first - timedelta(days=1)).strftime("%Y-%m")
    out = []
    for l4, (acct, name, owner) in SIDE_ACCOUNTS.items():
        if acct not in bal:
            continue
        ts = []
        for t in raw[acct].values():
            d = datetime.fromtimestamp(int(t["posted"]), timezone.utc).date().isoformat()
            amt = round(float(t["amount"]), 2)
            ts.append({"d": d, "p": t.get("payee") or t["description"], "n": t["description"], "f": "*", "b": acct, "a": amt,
                       "c": "", "post": [(acct, amt), ("LLC", -amt)]})
        text = lambda t: f"{t['p']} {t['n']}"
        if l4 not in RENT_ACCOUNTS:
            items = recurring(ts, {acct}, today)
            out.append({"acct": acct, "name": name, "owner": owner, "bal": bal[acct][0], "asOf": bal[acct][1], "items": items, "rent": False})
            continue
        # Bills: repeating outflows only. Rent, repairs and owner transfers don't follow a schedule by payee.
        bills = [r for r in recurring([t for t in ts if not RENT_RE.search(text(t)) and not DRAW_RE.search(text(t))], {acct}, today)
                 if r["a"] < 0]
        # Rent: last month's receipts, repeated on the same days of the month.
        rent = defaultdict(float)
        horizon = today + timedelta(days=HORIZON)
        for t in ts:
            if t["a"] > 0 and t["d"][:7] == last_month and RENT_RE.search(text(t)):
                dom = min(int(t["d"][8:]), 28)
                for m in (first, add_month(first)):
                    d = m.replace(day=dom)
                    if today < d <= horizon:
                        rent[d.isoformat()] += t["a"]
        label = f"Rent (same as {datetime.strptime(last_month, '%Y-%m'):%b})"
        items = bills + [{"d": d, "p": label, "b": acct, "a": round(v, 2), "cat": "", "every": "monthly", "seen": 0} for d, v in rent.items()]
        items.sort(key=lambda x: x["d"])
        # Averages over full months for what the forecast leaves out.
        months = sorted({t["d"][:7] for t in ts if t["d"][:7] < today.strftime("%Y-%m")})[-3:]
        other = -sum(t["a"] for t in ts if t["d"][:7] in months and t["a"] < 0 and RENT_RE.search(text(t)))
        draws = -sum(t["a"] for t in ts if t["d"][:7] in months and t["a"] < 0 and DRAW_RE.search(text(t)))
        rent_avg = sum(t["a"] for t in ts if t["d"][:7] in months and t["a"] > 0 and RENT_RE.search(text(t)))
        n = max(1, len(months))
        out.append({"acct": acct, "name": name, "owner": owner, "rent": True, "bal": bal[acct][0], "asOf": bal[acct][1], "items": items,
                    "avgOther": round(other / n), "avgDraws": round(draws / n), "avgRent": round(rent_avg / n)})
    return out


def txn_notes():
    """Your own note per transaction, typed on the dashboard (config/txn-notes.csv: sfin_id,note,updated).
    Kept by bank id outside the books, so a --rebuild never loses them."""
    f = ROOT / "config" / "txn-notes.csv"
    if not f.exists():
        return {}
    with open(f, encoding="utf-8", newline="") as fh:
        return {r["sfin_id"]: r["note"] for r in csv.DictReader(fh) if r.get("note")}


def user_notes():
    """Notes typed on the dashboard for accounts that aren't in the books (config/notes.csv: key,note,updated)."""
    f = ROOT / "config" / "notes.csv"
    if not f.exists():
        return {}
    with open(f, encoding="utf-8", newline="") as fh:
        return {r["key"]: r["note"] for r in csv.DictReader(fh) if r.get("note")}


def account_registry(accounts, invest, side):
    """Every account we know of, one row each, for the Accounts tab and the account filter."""
    side_by_l4 = {v[0]: k for k, v in SIDE_ACCOUNTS.items()}
    rows, seen = [], set()
    for b in maildesk.raw_balances():
        u = b["account_name"].upper()
        kind = ("Credit card" if "CARD" in u or "VISA" in u or b["ledger"].startswith("Liabilities:Card") else
                "Loan" if "LOAN" in u else
                "Investment" if re.search(r"IRA|BROKERAGE|WELLSTRADE|WROS|UTMA|TRANSFERS TO MINORS|FAMILY FUND", u) else "Bank")
        side_acct = next((v[0] for k, v in SIDE_ACCOUNTS.items() if k == b["last4"] and kind == "Bank"), "")
        books = "In the books" if b["ledger"] else "Set aside" if b["mapped"] else "Needs a decision"
        if kind == "Investment":
            books = "Not household" if b["last4"] in maildesk.not_household() else "Investing tab"
        key = b["ledger"] or side_acct or f"inv:{b['last4']}"
        seen.add(b["ledger"])
        rows.append({"key": key, "name": b["account_name"], "inst": b["institution"].split()[0] if b["institution"] else "", "last4": b["last4"],
                     "owner": b["owner"], "kind": kind, "source": "SimpleFIN", "books": books, "bal": b["signed"], "asOf": b["as_of"], "note": b["note"]})
    for a in accounts:
        if a["acct"] in seen:
            continue
        rows.append({"key": a["acct"], "name": a["name"], "inst": a["inst"], "last4": maildesk.last4(a["acct"]), "owner": S["household"],
                     "kind": {"Card": "Credit card", "Loan": "Loan", "Mortgage": "Loan", "Bank": "Bank", "Cash": "Bank"}.get(a["group"], a["group"]),
                     "source": "Mail Desk statement" if a.get("statement") else "Not connected", "books": "In the books",
                     "bal": a["bal"] if a.get("statement") else None, "asOf": a["asOf"], "note": ""})
    for a in invest:
        if a.get("manual") or a.get("statement"):
            rows.append({"key": f"inv:{a['name']}", "name": a["name"], "inst": a["inst"], "last4": maildesk.last4(a["name"]), "owner": "",
                         "kind": "Investment", "source": "Entered by hand" if a.get("manual") else "Mail Desk statement",
                         "books": "Investing tab", "bal": a["bal"], "asOf": a["asOf"], "note": ""})
    order = {"Bank": 0, "Credit card": 1, "Loan": 2, "Investment": 3}
    return sorted(rows, key=lambda r: (order.get(r["kind"], 9), r["name"]))


def downloads():
    """What came in and when: each SimpleFIN pull, each institution's status, and the other sources."""
    pulls, seen, per_inst, log = sorted(glob.glob(str(ROOT / "inbox" / "simplefin" / "*.json"))), set(), {}, []
    for p in pulls:
        name = Path(p).name
        when = datetime.strptime(name[:17], "%Y-%m-%d_%H%M%S").replace(tzinfo=timezone.utc).astimezone()
        insts, accts, lines, fresh, errs = defaultdict(int), set(), 0, 0, []
        for run in json.load(open(p, encoding="utf-8")):
            conns = {c["conn_id"]: c["name"] for c in run.get("connections", [])}
            errs += [e.get("msg", "") for e in run.get("errlist", []) or []]
            for a in run.get("accounts", []):
                inst = conns.get(a.get("conn_id"), "") or "Unknown"
                accts.add(a["id"])
                s = per_inst.setdefault(inst, {"inst": inst, "accounts": set(), "lastPull": "", "lastNew": "", "lines": 0, "lastBal": ""})
                s["accounts"].add(a["id"])
                s["lastPull"] = when.strftime("%Y-%m-%d %H:%M")
                s["lastBal"] = max(s["lastBal"], datetime.fromtimestamp(int(a["balance-date"]), timezone.utc).date().isoformat())
                for t in a.get("transactions", []):
                    lines += 1
                    if t["id"] not in seen:
                        seen.add(t["id"])
                        fresh += 1
                        insts[inst] += 1
                        s["lines"] += 1
                        s["lastNew"] = when.strftime("%Y-%m-%d %H:%M")
        log.append({"when": when.strftime("%Y-%m-%d %H:%M"), "kind": "Balances only" if name.endswith("_balances.json") else "Transactions",
                    "accounts": len(accts), "lines": lines, "new": fresh, "byInst": dict(insts), "errors": sorted(set(errs)), "file": name})
    latest_err = log[-1]["errors"] if log else []
    sources = [{**{k: v for k, v in s.items() if k != "accounts"}, "accounts": len(s["accounts"])} for s in per_inst.values()]
    md = []
    for f in ("statements.csv", "investments.csv", "todo.csv"):
        p = maildesk.MD_EXPORTS / f
        if maildesk.ENABLED and p.exists():
            with open(p, encoding="utf-8", newline="") as fh:
                md.append({"file": f, "when": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"), "rows": sum(1 for _ in csv.DictReader(fh))})
    out = ROOT / "exports" / "for-maildesk.csv"
    sent = datetime.fromtimestamp(out.stat().st_mtime).strftime("%Y-%m-%d %H:%M") if out.exists() else ""
    return {"sources": sorted(sources, key=lambda s: s["inst"]), "log": log[::-1][:40], "errors": latest_err, "mailDesk": md, "sent": sent}


def card_table(raw, txns, today):
    """One row per credit card: feed balance joined with Mail Desk's latest statement and the payments seen in the feed."""
    stm = maildesk.card_statements(today.year)
    rows = {}
    for b in raw:
        u = b["account_name"].upper()
        if "CARD" in u or "VISA" in u or b["ledger"].startswith("Liabilities:Card"):
            rows[b["last4"]] = {"last4": b["last4"], "name": b["account_name"], "owner": b["owner"], "inst": b["institution"].split()[0],
                                "bal": -b["signed"] if b["signed"] else 0.0, "asOf": b["as_of"], "source": "SimpleFIN", "ledger": b["ledger"]}
    for k, s in stm.items():
        r = rows.setdefault(k, {"last4": k, "name": s["title"], "owner": s["owner"], "inst": s["institution"], "bal": s["stmtBal"],
                                "asOf": s["stmtDate"], "source": "Mail Desk statement", "ledger": s["ledger"]})
        r.update({x: s[x] for x in ("stmtDate", "stmtBal", "due", "amountDue", "autopay", "paysFrom", "lastInterest", "apr", "interestYtd", "file")})
        r["owner"] = s["owner"] or r["owner"]
    for r in rows.values():
        acct = r.get("ledger")
        if not acct:
            continue
        pays = [t for t in txns if t["d"] >= f"{today.year}-01-01" and any(a == acct and v > 0 for a, v in t["post"])
                and not any(a.startswith("Expenses:") for a, _ in t["post"])]
        if pays:
            last = max(pays, key=lambda t: t["d"])
            r["lastPay"], r["lastPayAmt"] = last["d"], next(v for a, v in last["post"] if a == acct)
        r["interestFeed"] = sum(v for t in txns for a, v in t["post"] if a == "Expenses:Interest:Credit-Cards" and any(x == acct for x, _ in t["post"]))
    return sorted(rows.values(), key=lambda r: (not str(r["owner"]).startswith(S["household"]), -(r.get("bal") or 0)))


def main():
    today = date.today()
    entries, errors, _ = loader.load_file(str(LEDGER))
    opens = {e.account: e for e in entries if isinstance(e, data.Open)}
    with open(ROOT / "config" / "simplefin-accounts.csv", encoding="utf-8") as f:
        fed = {r["Ledger account"] for r in csv.DictReader(f) if r["Ledger account"] != "SKIP"}

    txns, balances, as_of = [], defaultdict(float), {}
    tnotes = txn_notes()
    for e in entries:
        if isinstance(e, data.Balance):
            as_of[e.account] = max(as_of.get(e.account, e.date), e.date)
        if not isinstance(e, data.Transaction):
            continue
        for p in e.postings:
            balances[p.account] += float(p.units.number)
        if not e.meta.get("sfin-id"):
            continue  # opening balances and pads are not activity
        posts = [(p.account, round(float(p.units.number), 2)) for p in e.postings]
        bank = next((a for a, _ in posts if a in fed), posts[0][0])
        amt = next(v for a, v in posts if a == bank)
        other = [a for a, _ in posts if a != bank]
        sid = e.meta.get("sfin-id")
        txns.append({"id": sid, "d": e.date.isoformat(), "p": e.payee or "", "n": e.narration or "", "f": e.flag,
                     "b": bank, "a": amt, "c": other[0] if other else "", "post": posts,
                     "m": str(e.meta.get("memo", "")), "note": tnotes.get(sid) or tnotes.get(e.meta.get("sfin-id2"), "")})
    txns.sort(key=lambda t: t["d"])

    start = txns[0]["d"] if txns else today.isoformat()
    accounts = []
    for acct in sorted(opens):
        if not acct.startswith(BANKISH):
            continue
        connected = acct in fed
        bal = round(balances.get(acct, 0.0), 2)
        if not connected and abs(bal) < 0.005 and not acct.startswith("Liabilities:Card"):
            continue
        accounts.append({"acct": acct, "name": label(acct), "group": acct.split(":")[1],
                         "inst": opens[acct].meta.get("institution", ""), "bal": bal, "connected": connected,
                         "asOf": (as_of[acct] - timedelta(days=1)).isoformat() if acct in as_of else ""})

    # Mail Desk statements: newer loan balances replace hand entries; unlinked cards get their statement balance.
    stmts = maildesk.statement_balances()
    pd_file = ROOT / "config" / "property-debt.csv"
    pd = []
    if pd_file.exists():
        with open(pd_file, encoding="utf-8") as f:
            pd = list(csv.DictReader(l for l in f if not l.startswith("#")))
    for r in pd:
        r["value"], r["share"] = float(r["value"]), float(r["share"] or 1)
        s = stmts.get(r["ledger account"])
        if r["kind"] != "property" and s and s["date"] > r["as of"]:
            r.update({"value": s["balance"], "as of": s["date"], "source": f"Mail Desk: {s['title']}", "file": s["file"]})
            if s["apr"] and not r["rate"]:
                r["rate"] = s["apr"]
    # Loan balances in the feed (e.g. Freedom mortgages, mapped SKIP) replace older statement figures, matched by last 4.
    owed = {b["last4"]: b for b in maildesk.raw_balances() if b["owed"] and b["last4"]}
    for r in pd:
        b = owed.get(maildesk.last4(r["ledger account"]))
        if r["kind"] != "property" and b and b["as_of"] > r["as of"]:
            r.update({"value": b["balance"], "as of": b["as_of"], "source": f"SimpleFIN: {b['institution']} {b['account_name']}", "file": ""})
    for a in accounts:
        s = stmts.get(a["acct"])
        if not a["connected"] and s:
            a.update({"bal": -s["balance"] if s["doc_type"] in maildesk.OWED_TYPES else s["balance"],
                      "asOf": s["date"], "statement": True, "file": s["file"]})

    mail_file, mail_rows = mail_desk(today)
    hold_file, invest = holdings()
    manual = manual_holdings()
    feed_l4 = {maildesk.last4(a["name"]) for a in invest}
    from_stmts, skipped = maildesk.statement_investments(today, feed_l4, {a["inst"] for a in manual})
    invest += manual + from_stmts

    rec = recurring(txns, fed, today)
    banks = {a["acct"]: a["bal"] for a in accounts if a["group"] == "Bank" and a["connected"]}
    todo = maildesk.todos()
    for t in todo:
        t["paid"] = maildesk.likely_paid(t, txns)
    side = side_forecast(today)
    llc = [a for a in side if a["rent"]]
    # Mail Desk's statements: for cards and loans the real bill (amount, due date, paying account) replaces the feed's guess,
    # and bills to pay by hand are added (maildesk.statement_bills).
    side_accts = {a["acct"] for a in side}
    bank_by_l4 = {maildesk.last4(a): a for a in banks} | {maildesk.last4(a["acct"]): a["acct"] for a in side}
    payments = [{"d": t["d"], "a": t["a"], "accts": [a for a, _ in t["post"]], "text": f"{t['p']} {t['n']}"} for t in txns]
    for acct, lines in side_raw()[0].items():
        payments += [{"d": datetime.fromtimestamp(int(t["posted"]), timezone.utc).date().isoformat(), "a": float(t["amount"]),
                      "accts": [acct], "text": f"{t.get('payee') or ''} {t['description']}"} for t in lines.values()]
    items, unplaced = maildesk.statement_bills(today, rec + [i for a in side for i in a["items"]], bank_by_l4, payments)
    rec = [i for i in items if i["b"] not in side_accts]
    for a in side:
        a["items"] = [i for i in items if i["b"] == a["acct"]]
    proj = maildesk.projection(today, items, {**banks, **{a["acct"]: a["bal"] for a in side}}, days=HORIZON)
    counts = maildesk.write_export(today, txns, items, proj, fed, unplaced)

    # One forecast per bank account, household and set-aside alike
    forecast = [{"acct": a["acct"], "name": a["name"], "owner": "Household", "rent": False, "bal": a["bal"], "asOf": a["asOf"],
                 "items": [r for r in rec if r["b"] == a["acct"]]} for a in accounts if a["group"] == "Bank" and a["connected"]] + side
    raw = maildesk.raw_balances()

    d = {
        "generated": today.isoformat(),
        "settings": {k: S[k] for k in ("title", "household", "subtitle", "watched_owners", "household_match", "llc_name",
                                       "property_tags", "rental_app", "demo", "text")} | {"mailDesk": maildesk.ENABLED},
        "start": start,
        "txns": txns,
        "accounts": accounts,
        "categories": sorted(a for a in opens if a != "Expenses:Uncategorized" and a.startswith(
            ("Expenses:", "Income:", "Assets:Receivable", "Assets:Business", "Assets:Bank", "Assets:Cash", "Assets:RealEstate",
             "Liabilities:"))),
        # Notes: an account's or category's `note:` in the books (editable on the dashboard), plus role/confirm/quicken.
        "catInfo": {a: {k: str(o.meta.get(k, "")) for k in ("note", "quicken", "role", "confirm")} for a, o in opens.items()},
        "notes": user_notes(),
        "properties": [{"key": k, "name": v[0], "mortgage": v[1], "llc": k in LLC_FEED.values()} for k, v in PROPERTIES.items()],
        "llc": llc_lines(),
        "rentApp": rental_app(),
        "baseline": baseline(),
        "passThrough": [{"acct": k, "name": v} for k, v in PASS_THROUGH.items()],
        "propertyDebt": pd,
        "recurring": rec,
        "unplaced": unplaced,
        "mailDesk": {"file": mail_file, "rows": mail_rows},
        "todo": todo,
        "forecast": forecast,
        "registry": account_registry(accounts, invest, side),
        "downloads": downloads(),
        "cards": card_table(raw, txns, today),
        "invest": {"file": hold_file, "accounts": invest, "fees": advisory_fees(today), "skipped": skipped},
        "errors": [str(getattr(x, "message", x)) for x in errors],
    }
    html = TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("/*__DATA__*/null", json.dumps(d, separators=(",", ":")))
    OUT.write_text(html, encoding="utf-8")
    print(f"Wrote {OUT.relative_to(ROOT)}: {len(txns)} transactions, {len(accounts)} accounts, "
          f"{len(d['recurring'])} upcoming recurring, {len(mail_rows)} Mail Desk items, {len(invest)} investment accounts")
    if maildesk.ENABLED:
        print(f"Mail Desk: {len(todo)} to-dos ({sum(1 for t in todo if t['paid'])} likely paid); "
              f"wrote exports/for-maildesk.csv {counts}")


if __name__ == "__main__":
    main()
