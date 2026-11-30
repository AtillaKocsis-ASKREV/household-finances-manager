"""One-time: trade a SimpleFIN setup token for a read-only access URL and save it outside the project.

Run in your own terminal:  .venv\\Scripts\\python tools\\simplefin_connect.py
It asks for the setup token (input is hidden). Don't paste the token into chat or any file.
The access URL is saved to %APPDATA%\\SimpleFIN\\access-url.txt, never in this repo.
A setup token works once; if this fails with 403, make a new token on the SimpleFIN site.
"""
import base64
import getpass
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

STORE = Path(os.environ.get("APPDATA", Path.home())) / "SimpleFIN" / "access-url.txt"

if STORE.exists() and "--replace" not in sys.argv:
    sys.exit(f"Already connected ({STORE}). Run with --replace to swap in a new token.")

token = getpass.getpass("Paste the SimpleFIN setup token (hidden), then Enter: ").strip()
try:
    claim_url = base64.b64decode(token).decode()
except Exception:
    sys.exit("That doesn't look like a setup token (it should be one long base64 string).")
if not claim_url.startswith("https://"):
    sys.exit("The token did not decode to an https claim URL; not using it.")

req = urllib.request.Request(claim_url, data=b"", method="POST", headers={"Content-Length": "0", "User-Agent": "PersonalFinance-ledger/1.0"})
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        access_url = r.read().decode().strip()
except urllib.error.HTTPError as e:
    if e.code == 403:
        sys.exit("SimpleFIN says this token was already used or doesn't exist. Make a new one. "
                 "If you didn't use it yourself, revoke it on the SimpleFIN site.")
    raise

STORE.parent.mkdir(parents=True, exist_ok=True)
STORE.write_text(access_url, encoding="utf-8")
print(f"Connected. Access saved to {STORE}")
print("Next: .venv\\Scripts\\python tools\\simplefin_fetch.py --balances")
