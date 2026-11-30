"""Turn SimpleFIN pulls (inbox/simplefin/*.json) into household ledger entries, then rebuild REVIEW.md.

  .venv\\Scripts\\python tools\\simplefin_import.py           import anything new
  .venv\\Scripts\\python tools\\simplefin_import.py --dry-run show what would be written
  .venv\\Scripts\\python tools\\simplefin_import.py --recategorize  re-run the rules on entries still flagged '!'

- Accounts come from config/simplefin-accounts.csv (SKIP = not household).
- Categories come from config/rules.csv (first match wins); no match or FLAG -> Expenses:Uncategorized, flagged '!'.
- @pair rules join the two halves of a transfer between fed accounts into one entry.
- Every entry carries sfin-id, so re-running never duplicates. Pending transactions wait until they post.
- Each run adds a balance assertion per account from SimpleFIN's latest balance.
"""
import argparse
import csv
import glob
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from beancount import loader
from beancount.core import data

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).parent))
from settings import S  # noqa: E402
TXNS = ROOT / "household" / "txns"
GAP_FILE = TXNS / "simplefin-gap.beancount"
BAL_FILE = TXNS / "simplefin-balances.beancount"
UNCAT = "Expenses:Uncategorized"
PAIR_DAYS = 4
BASELINE = ROOT / "config" / "balance-baseline.json"
# Loans in the feed: the payment goes in full to the loan, so the difference from the bank's balance is interest.
INTEREST_PADS = S["interest_pads"]  # config/settings.json


def day(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).date()


def q(s):
    return '"' + re.sub(r"\s+", " ", str(s or "")).strip().replace("\\", "/").replace('"', "'") + '"'


# The bank's memo is kept as `memo:` on the entry, unless it only names the transaction type or repeats the description.
GENERIC_MEMO = re.compile(r"ACH WITHDRAWAL|ACH DEP(OSIT)?|ACH PAYMENT|EXTERNAL BILL PAYMENT|ATM WITHDRAWAL|DEBIT CARD PURCHASE|POS DEBIT", re.I)


def keep_memo(t):
    m = re.sub(r"\s+", " ", t.get("memo") or "").strip()
    if not m or GENERIC_MEMO.fullmatch(m) or m.upper() in re.sub(r"\s+", " ", t.get("desc") or "").upper():
        return ""
    return m


def backfill_memos(txns):
    """Add the bank memo to entries written before memos were kept. Safe to run every time."""
    added = 0
    for p in TXNS.glob("20*.beancount"):
        lines = p.read_text(encoding="utf-8").splitlines(True)
        out, changed = [], False
        for i, l in enumerate(lines):
            out.append(l)
            m = re.match(r'  sfin-id: "([^"]+)"', l)
            if not m or m.group(1) not in txns:
                continue
            j = i + 1  # the entry's other metadata lines follow; skip if one is already a memo
            while j < len(lines) and re.match(r"  [a-z][\w-]*:", lines[j]) and not lines[j].startswith("  memo:"):
                j += 1
            if j < len(lines) and lines[j].startswith("  memo:"):
                continue
            memo = keep_memo(txns[m.group(1)])
            if memo:
                out.append(f"  memo: {q(memo)}\n")
                changed, added = True, added + 1
        if changed:
            p.write_text("".join(out), encoding="utf-8")
    return added


def load_rules():
    rules = []
    with open(ROOT / "config" / "rules.csv", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for r in reader:
            pat = (r["pattern"] or "").strip()
            if not pat or pat.startswith("#"):
                continue
            amount = (r.get("amount") or "").strip()
            if None in r or (amount and not re.fullmatch(r"\d+(\.\d+)?", amount)):
                sys.exit(f"config/rules.csv line {reader.line_num}: too many columns or a bad amount. "
                         f"A comma in the note splits it; remove the comma. Rule: {pat}")
            rules.append({"re": re.compile(pat, re.I), "scope": (r.get("scope") or "").strip(),
                          "target": r["target"].strip(), "flag": (r.get("flag") or "").strip().upper() == "Y",
                          "note": (r.get("note") or "").strip(),
                          "amount": float(amount) if amount else None})
    return rules


def load_decisions():
    """{sfin-id: ledger account} from the dashboard's Sort tab (config/sort-decisions.csv)."""
    p = ROOT / "config" / "sort-decisions.csv"
    if not p.exists():
        return {}
    with open(p, encoding="utf-8", newline="") as f:
        return {r["sfin_id"]: r["account"] for r in csv.DictReader(f)}


def load_codes():
    """{cents: (name, ledger account)} from config/transfer-codes.csv."""
    codes = {}
    with open(ROOT / "config" / "transfer-codes.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["cents"].strip().isdigit():
                codes[int(r["cents"])] = (r["to"].strip(), r["ledger account"].strip())
    return codes


def pretty(acct):
    return acct.split(":")[-1].replace("-", " ")


def classify(rules, acct, amt, text):
    """(target, flag, note) for one bank line; first matching rule wins."""
    for r in rules:
        if r["scope"] and not re.search(r["scope"], acct):
            continue
        if r["amount"] is not None and abs(abs(amt) - r["amount"]) > 0.005:
            continue
        if r["re"].search(text):
            return r["target"], r["flag"], r["note"]
    return "FLAG", True, "No rule matched."


XFER_NOTE = "Transfer with no matching other side in the fed accounts. From/to which account?"


def link_existing(t):
    """Attach bank line t to an already-booked entry that is the other half of the same transfer.

    Matches an entry from another fed account whose other leg is t's account (or an unmatched-transfer
    flag), with the opposite amount within PAIR_DAYS. Adds sfin-id2 and, for a flagged one, fills in the account.
    """
    for p in sorted(TXNS.glob("20*.beancount")):
        text = p.read_text(encoding="utf-8")
        blocks = text.split("\n\n")
        for i, b in enumerate(blocks):
            tail = b[len(b.rstrip("\n")):]
            lines = b.rstrip("\n").split("\n")
            m = re.match(r"^(\d{4}-\d\d-\d\d) ([*!]) ", lines[0])
            if not m or "sfin-id2:" in b or "sfin-id:" not in b:
                continue
            posts = [POSTING.match(l) for l in lines if POSTING.match(l)]
            if len(posts) != 1:
                continue
            acct, amt = posts[0].group(1), float(posts[0].group(2))
            other = lines[-1].strip()
            unmatched = other == UNCAT and XFER_NOTE in b
            if acct == t["acct"] or round(amt + t["amt"], 2) != 0:
                continue
            if not (other == t["acct"] or (unmatched and t["target"] in ("@pair", acct))):
                continue
            if t["target"] not in ("@pair", acct):
                continue
            if abs((date.fromisoformat(m.group(1)) - t["date"]).days) > PAIR_DAYS:
                continue
            sid = next(j for j, l in enumerate(lines) if l.startswith("  sfin-id:"))
            lines.insert(sid + 1, f'  sfin-id2: "{t["id"]}"')
            if unmatched:
                lines[0] = lines[0].replace(" ! ", " * ", 1)
                lines = [l for l in lines if not l.startswith("  review:")]
                lines[-1] = f"  {t['acct']}"
            blocks[i] = "\n".join(lines) + tail
            p.write_text("\n\n".join(blocks), encoding="utf-8")
            return True
    return False


HEAD = re.compile(r'^(\d{4}-\d\d-\d\d) ! "([^"]*)" "([^"]*)"$')
POSTING = re.compile(r"^  ([A-Z][^ ]*) +(-?[\d.]+) USD$")


def recategorize(rules):
    """Re-run the rules on imported entries still flagged '!', rewriting them in place."""
    changed, decisions = 0, load_decisions()
    for p in sorted(TXNS.glob("20*.beancount")):
        blocks = p.read_text(encoding="utf-8").split("\n\n")
        for i, b in enumerate(blocks):
            tail = b[len(b.rstrip("\n")):]
            lines = b.rstrip("\n").split("\n")
            m = HEAD.match(lines[0])
            if not m or "sfin-id2:" in b:
                continue
            posts = [POSTING.match(l) for l in lines if POSTING.match(l)]
            if len(posts) != 1:
                continue
            acct, amt = posts[0].group(1), float(posts[0].group(2))
            target, flag, note = classify(rules, acct, amt, f"{m.group(3)} | {m.group(2)} | ")
            sid = re.search(r'sfin-id: "([^"]+)"', b)
            if sid and sid.group(1) in decisions:
                target, flag, note = decisions[sid.group(1)], False, ""
            if target == "@pair":
                continue
            still = flag or target == "FLAG"
            new = [lines[0] if still else lines[0].replace(" ! ", " * ", 1)]
            new += [l for l in lines[1:-1] if not l.startswith("  review:")]
            if still:
                new.insert(2, f"  review: {q(note)}")
            new.append(f"  {UNCAT if target == 'FLAG' else target}")
            if new != lines:
                blocks[i] = "\n".join(new) + tail
                changed += 1
        p.write_text("\n\n".join(blocks), encoding="utf-8")
    print(f"Recategorized {changed} flagged entries")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--recategorize", action="store_true")
    ap.add_argument("--rebuild", action="store_true",
                    help="delete all SimpleFIN-made entries and re-import every saved pull with the current rules")
    a = ap.parse_args()

    with open(ROOT / "config" / "simplefin-accounts.csv", encoding="utf-8") as f:
        amap = {r["SimpleFIN ID"]: r["Ledger account"] for r in csv.DictReader(f)}
    fed = {v for v in amap.values() if v != "SKIP"}
    rules = load_rules()
    if a.recategorize:
        recategorize(rules)
        write_review()
        return
    if a.rebuild and not a.dry_run:
        for p in list(TXNS.glob("20*.beancount")) + [GAP_FILE, BAL_FILE]:
            p.unlink(missing_ok=True)

    done = set()
    for p in TXNS.glob("*.beancount"):
        done.update(re.findall(r'sfin-id2?: "([^"]+)"', p.read_text(encoding="utf-8")))

    # ------------------------------------------------ gather posted transactions and latest balances
    txns, balances, history, unknown = {}, {}, {}, set()
    for f in sorted(glob.glob(str(ROOT / "inbox" / "simplefin" / "*.json"))):
        for run in json.load(open(f, encoding="utf-8")):
            for acc in run.get("accounts", []):
                led = amap.get(acc["id"])
                if led is None:
                    unknown.add(acc["name"])
                    continue
                if led == "SKIP":
                    continue
                bd = int(acc["balance-date"])
                if led not in balances or bd >= balances[led][0]:
                    balances[led] = (bd, acc["balance"])
                history.setdefault(led, {})[day(bd)] = acc["balance"]
                for t in acc.get("transactions", []):
                    if t.get("pending") or not t.get("posted"):
                        continue
                    txns[t["id"]] = {"id": t["id"], "acct": led, "date": day(t["posted"]),
                                     "amt": round(float(t["amount"]), 2), "desc": t.get("description", ""),
                                     "payee": t.get("payee") or "", "memo": t.get("memo") or ""}
    if unknown:
        print("Not in config/simplefin-accounts.csv (ignored until mapped):", ", ".join(sorted(unknown)))

    if not a.dry_run:
        n = backfill_memos(txns)
        if n:
            print(f"Added the bank memo to {n} earlier entries")
    new = sorted((t for t in txns.values() if t["id"] not in done), key=lambda t: (t["date"], t["amt"]))

    # ------------------------------------------------ categorize
    for t in new:
        text = f'{t["desc"]} | {t["payee"]} | {t["memo"]}'
        t["target"], t["flag"], t["note"] = classify(rules, t["acct"], t["amt"], text)

    # ------------------------------------------------ transfer cent codes (config/transfer-codes.csv)
    # A transfer of $X.NN carries code NN for the other account. Use it to place transfers the text
    # doesn't explain, and flag ones whose cents disagree with what the text says.
    codes = load_codes()
    for t in new:
        if not re.search(r"TRANSFER|TRNSFER|TRNSFR", t["desc"], re.I):
            continue
        code = codes.get(round(abs(t["amt"]) * 100) % 100)
        if not code:
            continue
        t["code"] = code
        cents = f".{round(abs(t['amt']) * 100) % 100:02d}"
        if t["target"] == "FLAG":
            t["target"], t["flag"], t["note"] = code[1], False, ""
        elif t["target"] not in ("@pair",) and not t["target"].startswith(code[1]):
            t["flag"] = True
            t["note"] = f"Cent code {cents} says {code[0]}, but the bank text points to {pretty(t['target'])}. Which is right?"

    # Choices made on the dashboard's Sort tab beat every rule.
    decisions = load_decisions()
    for t in new:
        if t["id"] in decisions:
            t["target"], t["flag"], t["note"] = decisions[t["id"]], False, ""

    # ------------------------------------------------ pair transfers between fed accounts
    # A transfer is a line whose rule says @pair or names another fed account. Both halves become one entry.
    def is_xfer(t):
        return t["target"] == "@pair" or t["target"] in fed

    def fits(t, u):
        return (u["acct"] != t["acct"] and u["amt"] == -t["amt"] and abs((u["date"] - t["date"]).days) <= PAIR_DAYS
                and t["target"] in ("@pair", u["acct"]) and u["target"] in ("@pair", t["acct"]))

    used = set()
    for t in new:
        if not is_xfer(t) or t["amt"] >= 0 or t["id"] in used:
            continue
        u = next((u for u in new if u["id"] not in used and is_xfer(u) and fits(t, u)), None)
        if u:
            t["pair"] = u
            used.update({t["id"], u["id"]})

    # The other half may already be in the books from an earlier run: attach to that entry instead.
    linked = 0
    if not a.dry_run:
        for t in new:
            if t["id"] not in used and is_xfer(t) and link_existing(t):
                used.add(t["id"])
                t["linked"] = True
                linked += 1
    for t in new:
        if t["target"] == "@pair" and "pair" not in t and t["id"] not in used:
            if "code" in t:  # no partner in the feed, but the cents say where it went
                t["target"], t["flag"], t["note"] = t["code"][1], False, ""
            else:
                t["target"], t["flag"] = "FLAG", True
                t["note"] = XFER_NOTE

    # ------------------------------------------------ write entries
    out, nflag, npair = {}, 0, 0
    for t in new:
        if t["id"] in used and "pair" not in t:
            continue  # other half, written with its partner or linked to an existing entry
        flag = "!" if t["flag"] or t["target"] == "FLAG" else "*"
        target = UNCAT if t["target"] == "FLAG" else t["target"]
        lines = [f'{t["date"]} {flag} {q(t["payee"] or t["desc"])} {q(t["desc"])}', f'  sfin-id: "{t["id"]}"']
        if keep_memo(t):
            lines.append(f"  memo: {q(keep_memo(t))}")
        if flag == "!":
            lines.append(f"  review: {q(t['note'])}")
            nflag += 1
        if "pair" in t:
            u = t["pair"]
            target = u["acct"]
            lines.insert(2, f'  sfin-id2: "{u["id"]}"')
            npair += 1
        lines += [f'  {t["acct"]}  {t["amt"]:.2f} USD', f"  {target}"]
        out.setdefault(f'{t["date"]:%Y-%m}', []).append("\n".join(lines))

    # ------------------------------------------------ gap pads and balance assertions
    gap_text = GAP_FILE.read_text(encoding="utf-8") if GAP_FILE.exists() else (
        "; Temporary: fills each fed account up to where SimpleFIN's history begins.\n"
        "; Remove an account's pad once its Jan-Jul 2026 bank download is imported.\n\n")
    first = {}
    for t in txns.values():
        first[t["acct"]] = min(first.get(t["acct"], t["date"]), t["date"])
    for led in balances:
        if led not in first and abs(float(balances[led][1])) < 0.015:
            continue  # nothing to fill; a pad here would go unused
        if f" pad {led} " not in gap_text:
            start = min(history[led]) if led in INTEREST_PADS else first.get(led, day(balances[led][0]))
            pd = start - timedelta(days=1)
            gap_text += f"{pd} pad {led} Equity:Gap-Before-SimpleFIN\n"
    # Only the newest balance is asserted: a bank's balance and its transaction list don't update together,
    # so same-day checks fail on timing. Unexplained differences go to REVIEW.md as soft notes instead.
    bal_lines = ["; Newest balance per account from SimpleFIN (checked at the start of the day after).\n\n"]
    for led, (bd, amt) in sorted(balances.items()):
        if led in INTEREST_PADS:
            for i, (d, v) in enumerate(sorted(history[led].items())):
                d += timedelta(days=1)
                bal_lines.append(f"{d} balance {led}  {float(v):.2f} USD\n")
                pad = f"{d - timedelta(days=1)} pad {led} {INTEREST_PADS[led]}\n"
                if i and pad not in gap_text:
                    gap_text += pad
        else:
            bal_lines.append(f"{day(bd) + timedelta(days=1)} balance {led}  {float(amt):.2f} USD\n")
    bal_text = "".join(bal_lines)

    print(f"{len(new)} new bank lines -> {sum(len(v) for v in out.values())} entries "
          f"({npair} transfers paired, {linked} linked to earlier entries, {nflag} flagged)")
    if a.dry_run:
        for k in sorted(out):
            print(f"\n; ---- {k}\n" + "\n\n".join(out[k]))
        return

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    for k, entries in sorted(out.items()):
        p = TXNS / f"{k}.beancount"
        head = "" if p.exists() else f"; Household transactions {k}\n"
        with open(p, "a", encoding="utf-8") as f:
            f.write(head + f"\n; ---- SimpleFIN import {stamp}\n\n" + "\n\n".join(entries) + "\n")
    GAP_FILE.write_text(gap_text, encoding="utf-8")
    BAL_FILE.write_text(bal_text, encoding="utf-8")
    # A pad that has nothing to fill (history starts at zero) is an error in Beancount: drop it.
    _, errors, _ = loader.load_file(str(ROOT / "household" / "main.beancount"))
    unused = [f"{e.entry.date} pad {e.entry.account} " for e in errors
              if "Unused Pad" in e.message and e.source["filename"].endswith(GAP_FILE.name)]
    if unused:
        GAP_FILE.write_text("".join(l for l in gap_text.splitlines(True) if not l.startswith(tuple(unused))), encoding="utf-8")
    write_review()


def balance_notes(entries):
    """Soft balance check: has the bank's balance moved away from what the listed transactions explain?

    The gap pad is (bank balance - listed transactions). Against its baseline, a change means something is in the
    balance but not the feed yet. Timing differences clear themselves; one that stays is a missing transaction.
    """
    gaps = {}
    for e in entries:
        if isinstance(e, data.Transaction) and e.flag == "P" and any(p.account.startswith("Equity:Gap") for p in e.postings):
            gaps[e.postings[0].account] = float(e.postings[0].units.number)
    base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
    if any(a not in base for a in gaps):
        base = {**gaps, **base}
        BASELINE.write_text(json.dumps(base, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    out = []
    for a, g in sorted(gaps.items()):
        diff = round(g - base[a], 2)
        if abs(diff) >= 0.01:
            side = "more" if diff > 0 else "less"
            out.append(f"- **{pretty(a)}:** the bank shows ${abs(diff):,.2f} {side} than the listed transactions explain. "
                       "Usually an item not in the feed yet, and it clears when it posts. If it stays, a transaction is missing.")
    return ["## Balance checks", ""] + out + [""] if out else []


def write_review():
    entries, errors, _ = loader.load_file(str(ROOT / "household" / "main.beancount"))
    flagged = [e for e in entries if isinstance(e, data.Transaction) and e.flag == "!"]
    lines = ["# To review", "",
             f"{len(flagged)} transactions need a decision (generated {datetime.now():%Y-%m-%d %H:%M}).",
             "Sort them on the dashboard's Sort tab, or add a rule to config/rules.csv. "
             "Numbers change after each import, so answer from the latest copy.", ""]
    n = 0
    groups = {}
    for e in flagged:
        groups.setdefault(e.meta.get("review", ""), []).append(e)
    for note, es in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        lines += [f"## {note or 'Check'}", "", "| # | Date | Account | Amount | Payee | Bank text |", "|---:|---|---|---:|---|---|"]
        for e in es:
            n += 1
            bank = next((p for p in e.postings if p.account.startswith(("Assets", "Liabilities"))), e.postings[0])
            lines.append(f"| {n} | {e.date} | {bank.account.split(':')[-1]} | {bank.units.number:,.2f} | {e.payee} | {e.narration} |")
        lines.append("")
    lines += balance_notes(entries)
    notes = ROOT / "config" / "review-notes.md"
    if notes.exists():
        lines += [notes.read_text(encoding="utf-8").strip(), ""]
    if errors:
        lines += ["## Ledger errors", ""] + [f"- {getattr(err, 'message', err)}" for err in errors] + [""]
    (ROOT / "REVIEW.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"REVIEW.md: {len(flagged)} to review; ledger errors: {len(errors)}")


if __name__ == "__main__":
    sys.exit(main())
