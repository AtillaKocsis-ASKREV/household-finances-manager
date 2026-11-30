"""Pull accounts, balances and transactions from SimpleFIN Bridge into inbox/simplefin/.

  .venv\\Scripts\\python tools\\simplefin_fetch.py --balances      list accounts and balances only
  .venv\\Scripts\\python tools\\simplefin_fetch.py --days 30       transactions for the last 30 days (default)
  .venv\\Scripts\\python tools\\simplefin_fetch.py --since 2026-08-01

Raw JSON is saved as inbox/simplefin/<run time>.json (inbox/ is not in git). Longer ranges are split
into 45-day requests. The bridge keeps limited history and allows a limited number of requests per day,
so older months come from bank downloads instead.
"""
import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = Path(os.environ.get("APPDATA", Path.home())) / "SimpleFIN" / "access-url.txt"
OUT = ROOT / "inbox" / "simplefin"
WINDOW = timedelta(days=45)  # bridge warns above 45 days per request
UA = "PersonalFinance-ledger/1.0"  # the bridge's firewall rejects Python's default agent


def get(access_url, params):
    u = urllib.parse.urlsplit(access_url)
    auth = base64.b64encode(f"{urllib.parse.unquote(u.username)}:{urllib.parse.unquote(u.password)}".encode()).decode()
    host = u.hostname + (f":{u.port}" if u.port else "")
    url = f"{u.scheme}://{host}{u.path}/accounts?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + auth, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            sys.exit("SimpleFIN refused access (403): the connection was revoked or the saved access is wrong. "
                     "Make a new setup token and run tools\\simplefin_connect.py --replace.")
        raise


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--balances", action="store_true")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--since")
    ap.add_argument("--auto", action="store_true", help="start 5 days before the newest saved pull, at least --days back")
    a = ap.parse_args()

    if not STORE.exists():
        sys.exit("Not connected yet. Run tools\\simplefin_connect.py first.")
    access_url = STORE.read_text(encoding="utf-8").strip()

    now = datetime.now(timezone.utc)
    start = datetime.fromisoformat(a.since).replace(tzinfo=timezone.utc) if a.since else now - timedelta(days=a.days)
    if a.auto:  # never leave a gap, however long it's been since the last pull
        pulls = sorted(p for p in OUT.glob("*.json") if not p.name.endswith("_balances.json")) if OUT.exists() else []
        if pulls:
            last = datetime.strptime(pulls[-1].name[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            start = min(start, last - timedelta(days=5))

    runs = []
    if a.balances:
        runs.append(get(access_url, {"version": 2, "balances-only": 1}))
    else:
        s = start
        while s < now:
            e = min(s + WINDOW, now + timedelta(days=1))
            runs.append(get(access_url, {"version": 2, "pending": 1,
                                         "start-date": int(s.timestamp()), "end-date": int(e.timestamp())}))
            s = e

    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{now.strftime('%Y-%m-%d_%H%M%S')}{'_balances' if a.balances else ''}.json"
    path.write_text(json.dumps(runs, indent=1), encoding="utf-8")

    # Summary: one line per account, from the last window (freshest balances)
    last = runs[-1]
    conns = {c["conn_id"]: c["name"] for c in last.get("connections", [])}
    ntx = {}
    for r in runs:
        for acc in r.get("accounts", []):
            ntx[acc["id"]] = ntx.get(acc["id"], 0) + len(acc.get("transactions", []))
    print(f"{'Institution':22} {'Account':34} {'Balance':>14}  {'As of':10}  Txns  ID")
    for acc in last.get("accounts", []):
        inst = conns.get(acc.get("conn_id"), (acc.get("org") or {}).get("name", ""))
        asof = datetime.fromtimestamp(int(acc["balance-date"]), timezone.utc).strftime("%Y-%m-%d")
        print(f"{inst[:22]:22} {acc['name'][:34]:34} {float(acc['balance']):>14,.2f}  {asof}  {ntx.get(acc['id'], 0):4}  {acc['id']}")
    for r in runs:
        for err in r.get("errlist", []) or [{"msg": m} for m in r.get("errors", [])]:
            print("SimpleFIN:", err.get("msg"))
    print(f"\nSaved {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
