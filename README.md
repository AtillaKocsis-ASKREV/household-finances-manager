# Household Finances Manager

A private, plain-text replacement for Quicken. Your bank and card activity comes in through [SimpleFIN Bridge](https://bridge.simplefin.org) (read-only), lands in double-entry books kept by [Beancount](https://github.com/beancount/beancount), and shows on a dashboard that runs on your own PC. Nothing is uploaded anywhere.

**Try it first:** [live demo](https://dphen.com/household-finances/demo.html) with a fictional family, Marc and Claire Francois. Every amount and transaction in it is made up.

## What it does

- **Home:** cash check for the next 14 days, bills due this week, net worth, income and spending by month.
- **Spending:** every transaction, searchable, by category and by month, compared with last year (from a Quicken report, optional).
- **Sort:** lines no rule recognizes wait here. Pick a category; tick *Every time* and it becomes a rule. You can type a new category and it's created.
- **Bills & Income:** a 35-day forecast per bank account, built from the repeating lines in your history, with low-balance warnings.
- **Credit Cards, Investing, Property & Debt, Rental Property, Business:** card balances, holdings and advisory fees from the feed, home and rental values and loans, rental cash flow by property (Schedule E lines), and money that passes through a side business.
- **Notes everywhere:** keep the bank's memo on each transaction, add your own note (✎) to any transaction, account or category, and search them.
- **Refresh button:** pulls from the banks, imports, categorizes and rebuilds the page in about a minute.
- **Fava:** the full Beancount web interface for reports, balance sheets and queries.

## What you need

- Windows 10 or 11 (Mac and Linux work too: see the end).
- [Python](https://www.python.org/downloads/) 3.11 or newer. During the install, tick **Add python.exe to PATH**.
- To connect your own banks: a [SimpleFIN Bridge](https://bridge.simplefin.org) account (about $15 a year, US banks and card issuers). The demo needs nothing.

## Install

1. **Download** the [latest .zip](https://dphen.com/household-finances/household-finances-manager.zip) and unzip it somewhere you'll keep it (for example `Documents\household-finances-manager`), or clone this repository.
2. **Run `setup.bat`** (double-click it). It makes a private Python environment in `.venv`, installs Beancount, Fava and openpyxl, and builds the dashboard. This takes a few minutes the first time.
3. **Run `Dashboard.bat`.** It opens http://127.0.0.1:5050 in your browser, showing the demo family. Keep the window open while you use it; close it to stop.

If Windows warns that the file came from the internet, choose *More info* → *Run anyway*. Both `.bat` files are plain text, so you can open them in Notepad and read them first.

## Start your own books

1. **Set the demo aside:** in a terminal in the folder, run
   ```
   .venv\Scripts\python tools\new_household.py
   ```
   The demo moves to `demo-backup\` (nothing is deleted). Your own books, settings and bank data are added to `.gitignore`.
2. **Connect SimpleFIN:** sign up at https://bridge.simplefin.org and link your banks and cards there (you sign in to your banks on SimpleFIN's site; your bank passwords never come to this program). Then on the Bridge choose *Apps* → *New connection* and copy the setup token. Run
   ```
   .venv\Scripts\python tools\simplefin_connect.py
   ```
   and paste the token when it asks (the input is hidden). It is exchanged for a read-only access link saved in `%APPDATA%\SimpleFIN\access-url.txt`, outside this folder. Don't paste the token anywhere else; it's a one-time key.
3. **First pull** (the Bridge holds about 90 days):
   ```
   .venv\Scripts\python tools\simplefin_fetch.py --days 90
   .venv\Scripts\python tools\map_accounts.py
   .venv\Scripts\python tools\simplefin_import.py
   ```
   `map_accounts.py` adds each account it finds to the books with a suggested name (rename them in `household\accounts.beancount` and `config\simplefin-accounts.csv` first if you like). Starting balances are filled in from the bank automatically.
4. **Name your household:** in `config\settings.json`, set `title` and `household`. Then run `Dashboard.bat`.
5. **Sort:** open the Sort tab and categorize what the rules don't know yet. Tick *Every time* for anything that repeats. After a week or two most lines sort themselves.

From then on, press **Refresh** on the dashboard once a day or so. SimpleFIN allows a modest number of pulls per day; one a day is plenty.

## Make it yours

| File | What it holds |
|---|---|
| `config\settings.json` | Your household's name, properties (for the Rental tab), business accounts, loans whose interest is worked out from the balance, and the notes shown on the tabs. |
| `config\rules.csv` | Categorizing rules, first match wins. The Sort tab adds to it. Notes can't contain commas. |
| `household\categories.beancount` | Income and expense categories. Add a line to add a category. |
| `household\accounts.beancount` | Bank, card, loan and property accounts. |
| `config\property-debt.csv` | Home and rental values and loan balances the feed can't supply. |
| `config\manual-holdings.csv` | Investment accounts with no feed (a 401(k), a 529), typed in from statements. |
| `config\transfer-codes.csv` | Optional: a transfer of $X.NN can carry cents NN that name the other account. |
| `tools\quicken_baseline.py` | Optional: turn a Quicken *Itemized Categories* report into last year's monthly totals for the comparisons. |

**Fava:** `.venv\Scripts\fava household\main.beancount`, then open http://localhost:5000.

**Start at login (optional):** make a shortcut to `.venv\Scripts\pythonw.exe` with the argument `tools\serve_dashboard.py --no-browser`, "Start in" set to this folder, and put it in your Startup folder (Win+R, `shell:startup`).

## Privacy and safety

- Everything runs on your PC. The dashboard server listens only on 127.0.0.1, so other devices can't reach it.
- SimpleFIN access is **read-only**: it can see balances and transactions and can never move money. Delete the app on the Bridge to cut access at once.
- Your books are plain text files you own. Back up the folder like any other documents.
- If you use git, don't push your own `household\`, `config\` or `inbox\` folders anywhere public; `new_household.py` adds them to `.gitignore` for you.

## Mac and Linux

Use `python3 -m venv .venv`, `.venv/bin/pip install -r requirements.txt`, then `.venv/bin/python tools/serve_dashboard.py` in place of the `.bat` files, with `/` in the paths.

## Not financial advice

This is a bookkeeping tool. It doesn't give financial, tax or investment advice, and forecasts are estimates from your own history. Check important numbers against your statements.

## License

MIT (see `LICENSE`). Beancount (GPL-2.0), Fava (MIT) and openpyxl (MIT) are installed separately by `setup.bat` under their own licenses.
