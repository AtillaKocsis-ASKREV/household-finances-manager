"""Serve the household dashboard on this PC, with a Refresh button that updates it from the banks.

Run:  .venv\\Scripts\\python tools\\serve_dashboard.py      (or double-click Dashboard.bat)
Opens http://127.0.0.1:5050/ . Refresh runs, in order:
  simplefin_fetch.py --days 10 --auto  ->  simplefin_import.py  ->  build_dashboard.py
Only reachable from this computer (bound to 127.0.0.1). One refresh at a time; SimpleFIN allows a
limited number of pulls per day, so the button waits 10 minutes between bank pulls.
"""
import csv
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
PORT = 5050
STEPS = [
    ("Pulling from the banks", [PY, "tools/simplefin_fetch.py", "--days", "10", "--auto"]),
    ("Importing and categorizing", [PY, "tools/simplefin_import.py"]),
    ("Rebuilding the dashboard", [PY, "tools/build_dashboard.py"]),
]
MIN_GAP = 600  # seconds between bank pulls
STATE = {"running": False, "step": "", "log": [], "ok": None, "finished": 0.0, "last_pull": 0.0}
LOCK = threading.Lock()


SORT_STEPS = [
    ("Applying your choices", [PY, "tools/simplefin_import.py", "--recategorize"]),
    ("Rebuilding the dashboard", [PY, "tools/build_dashboard.py"]),
]
DECISIONS = ROOT / "config" / "sort-decisions.csv"
RULES = ROOT / "config" / "rules.csv"
RULE_MARK = "# ---------------------------------------------------------------- from the Sort tab"
GENERIC = re.compile(r"^(check|online transfer|mobile deposit|deposit|branch deposit|usaa funds transfer|wt |edeposit)", re.I)
LEAD = {"aplpay", "sq", "tst", "py", "pp", "bt", "paypal", "cash", "app"}


def open_accounts():
    text = "".join((ROOT / "household" / f).read_text(encoding="utf-8") for f in ("accounts.beancount", "categories.beancount"))
    return set(re.findall(r"^\d{4}-\d\d-\d\d open (\S+)", text, re.M))


CATEGORIES = ROOT / "household" / "categories.beancount"
NEW_CAT = re.compile(r"(Income|Expenses)(:[A-Z0-9][A-Za-z0-9-]*){2,}")


def add_category(acct, valid):
    """Open a new category from the Sort tab, under a group that already exists, next to its siblings."""
    parent = acct.rsplit(":", 1)[0]
    if not NEW_CAT.fullmatch(acct) or not any(a == parent or a.startswith(parent + ":") for a in valid):
        raise ValueError(f"can't create {acct}: new categories go under an existing group, e.g. Expenses:Home:Pool-Service")
    lines = CATEGORIES.read_text(encoding="utf-8").splitlines(True)
    at = len(lines)
    for i, l in enumerate(lines):
        m = re.match(r"^\d{4}-\d\d-\d\d open (\S+)", l)
        if m and (m.group(1) == parent or m.group(1).startswith(parent + ":")):
            at = i + 1
            while at < len(lines) and lines[at].startswith((" ", "\t")) and lines[at].strip():
                at += 1  # keep the sibling's metadata with it
    lines[at:at] = [f"2025-12-31 open {acct}\n", f'  note: "Added from the Sort tab {time.strftime("%Y-%m-%d")}"\n']
    CATEGORIES.write_text("".join(lines), encoding="utf-8")
    valid.add(acct)


LEDGER_FILES = [ROOT / "household" / "accounts.beancount", CATEGORIES]
NOTES = ROOT / "config" / "notes.csv"


def save_note(key, note):
    """Save a note typed on the dashboard. A book account or category keeps it as `note:` on its open line;
    anything else (set-aside or investment-only accounts) goes to config/notes.csv. Empty removes it."""
    key = str(key).strip()
    note = re.sub(r"\s*[\r\n]+\s*", " / ", str(note)).strip()[:2000]
    if not key or len(key) > 200 or re.search(r'[\r\n"]', key):
        raise ValueError("bad account")
    if key in open_accounts():
        esc = note.replace("\\", "\\\\").replace('"', '\\"')
        for path in LEDGER_FILES:
            lines = path.read_text(encoding="utf-8").splitlines(True)
            at = next((i for i, l in enumerate(lines) if re.match(r"^\d{4}-\d\d-\d\d open " + re.escape(key) + r"(\s|$)", l)), None)
            if at is None:
                continue
            j, found = at + 1, None
            while j < len(lines) and lines[j].startswith((" ", "\t")) and lines[j].strip():
                if re.match(r"\s+note:", lines[j]):
                    found = j
                j += 1
            new = [f'  note: "{esc}"\n'] if note else []
            if found is not None:
                lines[found:found + 1] = new
            else:
                lines[at + 1:at + 1] = new
            path.write_text("".join(lines), encoding="utf-8")
            return "books"
    rows = []
    if NOTES.exists():
        with open(NOTES, encoding="utf-8", newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["key"] != key]
    if note:
        rows.append({"key": key, "note": note, "updated": time.strftime("%Y-%m-%d")})
    with open(NOTES, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["key", "note", "updated"])
        w.writeheader()
        w.writerows(rows)
    return "notes.csv"


TXN_NOTES = ROOT / "config" / "txn-notes.csv"


def save_txn_note(sid, note):
    """Your note on one transaction, by its bank id (config/txn-notes.csv). Empty removes it."""
    sid = str(sid).strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{4,80}", sid):
        raise ValueError("bad transaction id")
    note = re.sub(r"\s*[\r\n]+\s*", " / ", str(note)).strip()[:2000]
    rows = []
    if TXN_NOTES.exists():
        with open(TXN_NOTES, encoding="utf-8", newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["sfin_id"] != sid]
    if note:
        rows.append({"sfin_id": sid, "note": note, "updated": time.strftime("%Y-%m-%d")})
    with open(TXN_NOTES, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["sfin_id", "note", "updated"])
        w.writeheader()
        w.writerows(rows)


def rule_pattern(narration):
    """A rule pattern from the bank text's first words, or None when the text says nothing about the payee."""
    if GENERIC.match(narration):
        return None
    # The merchant's first two real words: 2-letter words are usually a state or "TO"; a city would be too specific.
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z&']{2,}", narration) if w.lower() not in LEAD][:2]
    return ".*".join(re.escape(w) for w in words) or None


def save_sort(items):
    """Record the Sort tab's choices: each transaction by id, plus a rule for "every time" items."""
    valid = open_accounts()
    new_rows, new_rules = [], []
    for it in items:
        acct = it.get("account", "")
        if acct not in valid and it.get("new"):
            add_category(acct, valid)
        if acct not in valid:
            raise ValueError(f"unknown category: {acct}")
        for sid in it.get("ids", []):
            if not re.fullmatch(r"[A-Za-z0-9-]+", sid):
                raise ValueError("bad transaction id")
            new_rows.append([sid, acct, time.strftime("%Y-%m-%d"), it.get("payee", "").replace("\n", " ")])
        pat = rule_pattern(it.get("narration", "")) if it.get("always") else None
        if pat:
            new_rules.append(f"{pat},,{acct},,From the Sort tab\n")
    first = not DECISIONS.exists()
    with open(DECISIONS, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if first:
            w.writerow(["sfin_id", "account", "date", "payee"])
        w.writerows(new_rows)
    if new_rules:  # first match wins, so these go above the general rules
        lines = RULES.read_text(encoding="utf-8").splitlines(True)
        if not any(l.startswith(RULE_MARK) for l in lines):
            at = next(i for i, l in enumerate(lines) if i and not l.startswith("#"))
            lines[at:at] = [RULE_MARK + "\n"]
        at = next(i for i, l in enumerate(lines) if l.startswith(RULE_MARK)) + 1
        lines[at:at] = [r for r in new_rules if r not in lines]
        RULES.write_text("".join(lines), encoding="utf-8")
    return len(new_rows), len(new_rules)


def run_refresh(pull, steps=None):
    sort_run = steps is not None
    steps = steps or (STEPS if pull else STEPS[1:])
    STATE.update(running=True, ok=None, log=[] if pull or sort_run else ["Bank pull skipped: last one was under 10 minutes ago."])
    try:
        for name, cmd in steps:
            STATE["step"] = name
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=600)
            out = (r.stdout + r.stderr).strip().splitlines()
            # keep the summary lines, not the per-account tables
            STATE["log"] += [f"{name}:"] + [l for l in out if not l.startswith(("USAA", "Wells", "American", "Fidelity", "Institution"))][-6:]
            if r.returncode != 0:
                STATE.update(ok=False, step=f"{name} failed")
                return
            if pull and cmd is STEPS[0][1]:
                STATE["last_pull"] = time.time()
        STATE.update(ok=True, step="Done")
    except Exception as e:  # noqa: BLE001 - report anything to the page
        STATE.update(ok=False, step=f"Error: {e}")
    finally:
        STATE.update(running=False, finished=time.time())


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT / "dashboard"), **kw)

    def log_message(self, *a):
        pass

    def _json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self):
        if self.path.endswith(".html") or self.path == "/":
            self.send_header("Cache-Control", "no-store")  # always show the latest build
        super().end_headers()

    def do_GET(self):
        if self.path == "/":
            self.path = "/household-dashboard.html"
        if self.path == "/refresh/status":
            return self._json(200, {k: STATE[k] for k in ("running", "step", "log", "ok", "finished")})
        return super().do_GET()

    def do_POST(self):
        if self.path not in ("/refresh", "/sort", "/note", "/txnnote"):
            return self._json(404, {"error": "not found"})
        origin = self.headers.get("Origin", "")
        if origin and origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self._json(403, {"error": "refresh only from the dashboard itself"})
        if self.path in ("/note", "/txnnote"):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            with LOCK:
                if STATE["running"]:
                    return self._json(409, {"error": "Busy refreshing; try again in a moment"})
                try:
                    if self.path == "/txnnote":
                        save_txn_note(body.get("id", ""), body.get("note", ""))
                        where = "txn-notes.csv"
                    else:
                        where = save_note(body.get("key", ""), body.get("note", ""))
                except ValueError as e:
                    return self._json(400, {"error": str(e)})
                # rebuild so the note is still there after a reload (the page shows it right away)
                threading.Thread(target=run_refresh, args=(False, SORT_STEPS[1:]), daemon=True).start()
                STATE["running"] = True
            return self._json(200, {"saved": where})
        if self.path == "/sort":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            with LOCK:
                if STATE["running"]:
                    return self._json(409, {"error": "already refreshing"})
                try:
                    saved, rules = save_sort(body.get("items", []))
                except ValueError as e:
                    return self._json(400, {"error": str(e)})
                threading.Thread(target=run_refresh, args=(False, SORT_STEPS), daemon=True).start()
                STATE["running"] = True
            return self._json(202, {"started": True, "saved": saved, "rules": rules})
        with LOCK:
            if STATE["running"]:
                return self._json(409, {"error": "already refreshing"})
            pull = time.time() - STATE["last_pull"] >= MIN_GAP
            threading.Thread(target=run_refresh, args=(pull,), daemon=True).start()
            STATE["running"] = True
        return self._json(202, {"started": True, "pull": pull})


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"Dashboard at {url}  (close this window to stop it)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
