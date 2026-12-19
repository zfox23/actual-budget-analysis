#!/usr/bin/env python3
"""
actual-health.py - Actual Budget -> precomputed summary -> local LLM report.

What it does
  1. Pulls accounts, categories and every transaction out of Actual Budget with
     the official `actual` CLI (@actual-app/cli, needs Node >= 22).
  2. Does all the arithmetic itself: net worth (now and over time), monthly and
     yearly cash flow, savings rate, category trends, recurring charges, large
     purchases, debt costs, data-quality checks. Transfers and split parents
     are handled exactly, not guessed.
  3. Sends that compact summary, plus your my-situation.md and names.md, to a
     llama.cpp llama-server (OpenAI-compatible API) and saves the report.

Everything lands in  exports/<YYYY-MM-DD_HH-MM-SS>/ next to this script:
  summary.md    the numbers the model saw (worth reading on its own)
  prompt.md     the exact messages sent
  report.md     the model's analysis
  reasoning.md  the model's thinking, if the server returns it separately
  run.json      model, token counts, timings

Usage
  ./actual-health.py                         # full history, analysis ends today
  ./actual-health.py --start 2021-01-01 --end 2026-11-30
  ./actual-health.py --list-accounts         # account names, for names.md
  ./actual-health.py --no-send               # build summary + prompt only
  ./actual-health.py --reuse exports/2026-12-19_15-30-00   # re-ask the model
                                             # (after editing the prompt or
                                             # my-situation.md) without
                                             # re-exporting

Credentials (never taken as arguments; prompted with hidden input if unset)
  ACTUAL_SERVER_URL            e.g. https://actual.example.com
  ACTUAL_SYNC_ID               Settings -> Advanced settings -> Sync ID
  ACTUAL_PASSWORD              or ACTUAL_SESSION_TOKEN
  ACTUAL_ENCRYPTION_PASSWORD   only for end-to-end encrypted budgets
  Any of the three secrets can instead be given as a file path via
  ACTUAL_PASSWORD_FILE / ACTUAL_SESSION_TOKEN_FILE /
  ACTUAL_ENCRYPTION_PASSWORD_FILE (read by the CLI itself).

LLM settings
  LLM_URL        llama-server base URL, default http://localhost:8080/v1
  LLM_MODEL      default qwen4 (llama-server serves whatever it loaded)
  LLM_REASONING  off (or none), low, high, xhigh; default high (--reasoning)
  LLM_API_KEY    only if llama-server was started with --api-key
  LLM_CA_BUNDLE  path to a CA cert if your proxy uses a private CA

  Non-secret settings like these can go in a .env file next to this script
  (copy .env.example; .env is gitignored). Real env vars take precedence.

Other
  ACTUAL_CLI     override how the CLI is run, e.g. "npx --yes @actual-app/cli"

The decrypted budget is downloaded into a private temporary directory (in RAM
under $XDG_RUNTIME_DIR when available) and deleted when the script exits, so
nothing is left in ~/.actual-cli/data.
"""

import argparse
import bisect
import getpass
import json
import os
import re
import shlex
import shutil
import ssl
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent

DEFAULT_LLM_URL = "http://localhost:8080/v1"


def load_dotenv(path):
    """Minimal KEY=VALUE loader for a local, gitignored .env file.
    Real environment variables always win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = re.sub(r"^export\s+", "", k.strip())
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v

# --------------------------------------------------------------------------
# Account roles (set in names.md)
# --------------------------------------------------------------------------
ROLE_ALIASES = {
    "checking": "checking", "chequing": "checking", "current": "checking",
    "savings": "savings", "saving": "savings", "hysa": "savings",
    "high yield savings": "savings", "money market": "savings", "cd": "savings",
    "emergency fund": "savings",
    "cash": "cash", "wallet": "cash",
    "credit card": "credit card", "credit": "credit card", "card": "credit card",
    "cc": "credit card",
    "loan": "loan", "auto loan": "loan", "car loan": "loan",
    "student loan": "loan", "personal loan": "loan", "heloc": "loan",
    "mortgage": "mortgage",
    "brokerage": "brokerage", "taxable": "brokerage", "investment": "brokerage",
    "investments": "brokerage", "wealth management": "brokerage",
    "retirement": "retirement", "401k": "retirement", "401(k)": "retirement",
    "403b": "retirement", "ira": "retirement", "roth ira": "retirement",
    "roth": "retirement", "pension": "retirement", "tsp": "retirement",
    "education": "education", "529": "education", "i-bonds": "education",
    "i bonds": "education", "esa": "education",
    "hsa": "hsa",
    "property": "property", "home": "property", "real estate": "property",
    "vehicle": "property", "car": "property",
    "other": "other",
}
LIQUID_NOW = {"checking", "savings", "cash"}
LIQUID_SOON = {"brokerage"}
ILLIQUID = {"retirement", "education", "hsa", "property", "other"}
LIABILITY = {"credit card", "loan", "mortgage"}
SAVINGS_DEST = {"savings", "brokerage", "retirement", "education", "hsa"}

INTEREST_RE = re.compile(
    r"interest|finance charge|late fee|annual fee|over.?limit|cash advance fee",
    re.I)

CADENCES = [  # name, min days, max days, typical days
    ("weekly", 6, 8, 7),
    ("biweekly", 13, 16, 14),
    ("monthly", 26, 35, 30.4),
    ("quarterly", 84, 98, 91),
    ("semiannual", 175, 190, 182),
    ("annual", 350, 380, 365),
]


def die(msg):
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)


def warn(msg):
    print(f"Warning: {msg}", file=sys.stderr)


def info(msg):
    print(msg, file=sys.stderr)


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------
def usd(cents):
    if cents is None:
        return "n/a"
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def pct(x, digits=1):
    if x is None:
        return "n/a"
    return f"{x * 100:.{digits}f}%"


def ratio(a, b):
    return (a / b) if b else None


def md_table(headers, rows):
    def cell(v):
        return str(v).replace("|", "\\|").replace("\n", " ")
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(cell(v) for v in r) + " |" for r in rows]
    return "\n".join(out)


def clip(s, n=80):
    s = (s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# --------------------------------------------------------------------------
# Dates
# --------------------------------------------------------------------------
def parse_date(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def ym(d):
    return f"{d.year:04d}-{d.month:02d}"


def add_months(ym_str, n):
    y, m = map(int, ym_str.split("-"))
    idx = y * 12 + (m - 1) + n
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def month_end(ym_str):
    nxt = add_months(ym_str, 1)
    y, m = map(int, nxt.split("-"))
    return date(y, m, 1) - timedelta(days=1)


def month_range(a, b):
    out = []
    cur = a
    while cur <= b:
        out.append(cur)
        cur = add_months(cur, 1)
    return out


# --------------------------------------------------------------------------
# Local context files
# --------------------------------------------------------------------------
def strip_comments(text):
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def parse_md_table_section(text, heading_word):
    """Rows (lists of cells) of the first markdown table under a heading
    containing heading_word. Header and separator rows are skipped."""
    rows, in_section, table_lines = [], False, []
    for line in strip_comments(text).splitlines():
        s = line.strip()
        if s.startswith("#"):
            if in_section and table_lines:
                break
            in_section = heading_word.lower() in s.lower()
            continue
        if in_section and s.startswith("|"):
            table_lines.append(s)
        elif in_section and table_lines and not s:
            break
    for i, s in enumerate(table_lines):
        cells = [c.strip().replace("\\|", "|")
                 for c in re.split(r"(?<!\\)\|", s.strip("|"))]
        if i == 0 or all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if any(cells):
            rows.append(cells)
    return rows


def parse_number(s):
    s = (s or "").replace("$", "").replace(",", "").replace("%", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def load_names(path):
    if not path.exists():
        warn(f"{path.name} not found (copy names.example.md to {path.name}). "
             "Without account roles, liquidity tiers, contributions and debt "
             "payments can't be computed.")
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    accounts = {}
    for cells in parse_md_table_section(text, "account"):
        cells += [""] * (5 - len(cells))
        name, role_raw, limit, apr, note = cells[:5]
        if not name:
            continue
        role = ROLE_ALIASES.get(role_raw.lower().strip())
        if role_raw and not role:
            warn(f"names.md: unknown role '{role_raw}' for account '{name}' "
                 f"(use one of: {', '.join(sorted(set(ROLE_ALIASES.values())))})")
        accounts[name.lower()] = {
            "role": role, "limit": parse_number(limit),
            "apr": parse_number(apr), "note": note,
        }
    people = [c[0] for c in parse_md_table_section(text, "people") if c and c[0]]
    return text, accounts, people


def load_situation(path):
    if not path.exists():
        warn(f"{path.name} not found (copy my-situation.example.md to "
             f"{path.name} and fill it in). The model will have no household "
             "context.")
        return "", []
    text = path.read_text(encoding="utf-8")
    if "TODO" in strip_comments(text):
        warn(f"{path.name} still contains TODO markers. Fill them in or delete "
             "them for a better report.")
    essential = []
    m = re.search(r"^\s*Essential category groups\s*:\s*(.+)$",
                  strip_comments(text), re.M | re.I)
    if m and "TODO" not in m.group(1):
        essential = [g.strip() for g in m.group(1).split(",") if g.strip()]
    return text, essential


# --------------------------------------------------------------------------
# Talking to the Actual CLI
# --------------------------------------------------------------------------
def find_cli():
    if os.environ.get("ACTUAL_CLI"):
        return shlex.split(os.environ["ACTUAL_CLI"])
    if shutil.which("actual"):
        return ["actual"]
    if shutil.which("npx"):
        info("`actual` not on PATH; using `npx --yes @actual-app/cli` "
             "(slower; install with: npm install -g @actual-app/cli).")
        return ["npx", "--yes", "@actual-app/cli"]
    die("neither `actual` nor `npx` found. Install Node >= 22, then "
        "`npm install -g @actual-app/cli`.")


def gather_credentials(env):
    interactive = sys.stdin.isatty()

    def have(var):
        return bool(env.get(var) or env.get(var + "_FILE"))

    def ask(var, label, hidden=False):
        if not interactive:
            die(f"{var} is not set and there is no terminal to prompt on.")
        val = getpass.getpass(f"{label}: ") if hidden else input(f"{label}: ")
        if not val.strip():
            die(f"{label} is required.")
        env[var] = val.strip() if not hidden else val

    if not env.get("ACTUAL_SERVER_URL"):
        ask("ACTUAL_SERVER_URL", "Actual server URL (e.g. https://actual.example.com)")
    if not env.get("ACTUAL_SYNC_ID"):
        ask("ACTUAL_SYNC_ID", "Budget Sync ID")
    if not (have("ACTUAL_PASSWORD") or have("ACTUAL_SESSION_TOKEN")):
        ask("ACTUAL_PASSWORD", "Actual server password", hidden=True)
    if not have("ACTUAL_ENCRYPTION_PASSWORD") and interactive:
        ans = input("Is this budget end-to-end encrypted? [y/N] ").strip()
        if ans.lower().startswith("y"):
            ask("ACTUAL_ENCRYPTION_PASSWORD", "Encryption password", hidden=True)


class ActualCLI:
    def __init__(self, cli, env):
        self.cli, self.env = cli, env

    def json(self, *args):
        cmd = self.cli + list(args) + ["--format", "json"]
        p = subprocess.run(cmd, env=self.env, capture_output=True, text=True)
        if p.returncode != 0:
            die(f"`actual {' '.join(args[:2])}` failed:\n{p.stderr.strip()}")
        try:
            return json.loads(p.stdout)
        except json.JSONDecodeError:
            die(f"`actual {' '.join(args[:2])}` returned non-JSON output:\n"
                f"{p.stdout[:500]}")


def with_actual(fn):
    """Prompt for any missing credentials, then call fn(env) with the CLI's
    data dir pointed at a private temp folder that's deleted afterwards."""
    env = dict(os.environ)
    gather_credentials(env)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    tmp = tempfile.mkdtemp(prefix="actual-cli-",
                           dir=runtime if runtime and os.path.isdir(runtime) else None)
    env["ACTUAL_DATA_DIR"] = tmp
    env["ACTUAL_CACHE_TTL"] = "3600"
    try:
        return fn(env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        env.pop("ACTUAL_PASSWORD", None)
        env.pop("ACTUAL_ENCRYPTION_PASSWORD", None)


def list_accounts(env):
    """Print the CLI's account table, then the same accounts as rows ready to
    paste into the Accounts table in names.md."""
    cli = find_cli()
    p = subprocess.run(cli + ["accounts", "list", "--include-closed",
                              "--format", "table"], env=env)
    if p.returncode != 0:
        die("`actual accounts list` failed (see the error above).")
    accounts = ActualCLI(cli, env).json("accounts", "list", "--include-closed")

    # Open accounts first (on-budget, then off-budget), closed ones last.
    accounts.sort(key=lambda a: (bool(a.get("closed")), bool(a.get("offbudget")),
                                 a["name"].lower()))
    print("\nFor names.md (fill in Role, plus Credit limit / APR for cards and "
          "loans).\nOff-budget accounts need roles too. Closed accounts only "
          "need one if they\nhad activity in the period you're analyzing; "
          "delete the rest.\n")
    print("| Account | Role | Credit limit ($) | APR (%) | Note |")
    print("|---|---|---|---|---|")
    for a in accounts:
        name = a["name"].replace("|", "\\|")
        note = " closed " if a.get("closed") else " "
        print(f"| {name} | | | |{note}|")


def export_from_actual(env):
    cli = ActualCLI(find_cli(), env)
    info("Downloading budget and listing accounts...")
    accounts = cli.json("accounts", "list", "--include-closed")
    info("Reading categories...")
    categories = cli.json(
        "query", "run", "--table", "categories",
        "--select", "id,name,is_income,hidden,group.name")
    info("Reading all transactions (split parents excluded)...")
    txns = cli.json(
        "query", "run", "--table", "transactions",
        "--select", "id,date,account,amount,payee.name,imported_payee,"
                    "category,notes,transfer_id,starting_balance_flag,cleared",
        "--filter", json.dumps({"is_parent": False}),
        "--order-by", "date:asc")
    return accounts, categories, txns


# --------------------------------------------------------------------------
# Building the summary
# --------------------------------------------------------------------------
class Data:
    def __init__(self, accounts, categories, txns, names_accounts, people,
                 start, end, large_cents, essential_groups):
        self.end = end
        self.large = large_cents
        self.people = people
        self.essential = [g.lower() for g in essential_groups]
        self.warnings = []

        # Accounts
        self.accts = {}
        seen_names = set()
        for a in accounts:
            meta = names_accounts.get(a["name"].lower(), {})
            seen_names.add(a["name"].lower())
            self.accts[a["id"]] = {
                "id": a["id"], "name": a["name"],
                "offbudget": bool(a.get("offbudget")),
                "closed": bool(a.get("closed")),
                "balance_now": int(a.get("balance") or 0),
                "role": meta.get("role"), "limit": meta.get("limit"),
                "apr": meta.get("apr"), "note": meta.get("note", ""),
            }
        for n in names_accounts:
            if n not in seen_names:
                self.warnings.append(
                    f"names.md lists account '{n}', which doesn't exist in Actual "
                    "(names must match exactly, case-insensitive).")
        no_role = [a["name"] for a in self.accts.values()
                   if not a["role"] and not (a["closed"] and a["balance_now"] == 0)]
        if no_role:
            self.warnings.append(
                "Accounts with no role in names.md (classified by balance sign, "
                "excluded from liquidity tiers and savings/debt flows): "
                + ", ".join(no_role))

        # Categories
        self.cats = {}
        for c in categories:
            self.cats[c["id"]] = {
                "name": c.get("name") or "(unnamed)",
                "group": c.get("group.name") or "(no group)",
                "is_income": bool(c.get("is_income")),
            }

        # Transactions
        self.rows = []
        self.by_id = {}
        for t in txns:
            acct = self.accts.get(t.get("account"))
            if acct is None:
                continue
            cat = self.cats.get(t.get("category"))
            r = {
                "id": t["id"], "date": t["date"], "d": parse_date(t["date"]),
                "month": t["date"][:7], "amount": int(t.get("amount") or 0),
                "acct": acct,
                "payee": t.get("payee.name") or t.get("imported_payee") or "",
                "cat": cat, "notes": t.get("notes") or "",
                "transfer_id": t.get("transfer_id"),
                "starting": bool(t.get("starting_balance_flag")),
                "cleared": t.get("cleared"),
            }
            self.rows.append(r)
            self.by_id[r["id"]] = r
        self.rows.sort(key=lambda r: r["date"])
        if not self.rows:
            die("no transactions found.")

        # Window
        self.earliest = self.rows[0]["d"]
        self.start = start or self.earliest
        if self.end < self.start:
            die("--end is before --start.")
        self.last_full_month = (ym(self.end) if (self.end + timedelta(days=1)).day == 1
                                else add_months(ym(self.end), -1))
        self.t12 = month_range(add_months(self.last_full_month, -11),
                               self.last_full_month)
        self.months = month_range(ym(self.start), ym(self.end))
        self.window = [r for r in self.rows if self.start <= r["d"] <= self.end]

        # Per-account suffix sums for balance-at-date
        self._acct_dates = defaultdict(list)
        self._acct_amts = defaultdict(list)
        for r in self.rows:
            self._acct_dates[r["acct"]["id"]].append(r["date"])
            self._acct_amts[r["acct"]["id"]].append(r["amount"])
        self._suffix = {}
        for aid, amts in self._acct_amts.items():
            s, acc = [0] * (len(amts) + 1), 0
            for i in range(len(amts) - 1, -1, -1):
                acc += amts[i]
                s[i] = acc
            self._suffix[aid] = s

        self.classify_all()

    # --- balances -------------------------------------------------------
    def balance_at(self, acct, d):
        """Balance at end of day d = current balance minus everything after d."""
        dates = self._acct_dates.get(acct["id"], [])
        i = bisect.bisect_right(dates, d.isoformat())
        later = self._suffix[acct["id"]][i] if acct["id"] in self._suffix else 0
        return acct["balance_now"] - later

    def is_liability(self, acct, bal):
        if acct["role"]:
            return acct["role"] in LIABILITY
        return bal < 0

    def net_worth_at(self, d):
        assets = liabs = 0
        for a in self.accts.values():
            b = self.balance_at(a, d)
            if self.is_liability(a, b):
                liabs += b
            else:
                assets += b
        return assets, liabs, assets + liabs

    # --- classification -------------------------------------------------
    def classify(self, r):
        """Returns a kind for on-budget cash-flow purposes."""
        if r["starting"]:
            return "starting"
        if r["acct"]["offbudget"]:
            return "offbudget_xfer" if r["transfer_id"] else "offbudget_activity"
        if r["transfer_id"]:
            other = self.by_id.get(r["transfer_id"])
            if other is None:
                return "xfer_on"
            if other["acct"]["offbudget"]:
                if other["acct"]["role"] in LIABILITY and r["amount"] < 0:
                    return "debt_payment"
                return "xfer_off"
            return "xfer_on"
        if r["cat"] is None:
            return "uncat_out" if r["amount"] < 0 else "uncat_in"
        if r["cat"]["is_income"]:
            return "income"
        return "expense"

    def classify_all(self):
        for r in self.rows:
            r["kind"] = self.classify(r)
            r["other"] = self.by_id.get(r["transfer_id"]) if r["transfer_id"] else None
            # Spending category label (None if not spending)
            if r["kind"] == "expense":
                r["spend_key"] = (r["cat"]["group"], r["cat"]["name"])
            elif r["kind"] == "debt_payment":
                r["spend_key"] = ("Debt payments (to off-budget loans)",
                                  f"-> {r['other']['acct']['name']}")
            elif r["kind"] == "uncat_out":
                r["spend_key"] = ("(uncategorized)", "(uncategorized)")
            else:
                r["spend_key"] = None
            # Contribution to savings/investment accounts (from outside them)
            r["to_savings"] = 0
            if r["transfer_id"] and r["other"] is not None:
                if (r["acct"]["role"] in SAVINGS_DEST
                        and r["other"]["acct"]["role"] not in SAVINGS_DEST):
                    r["to_savings"] = r["amount"]

    # --- monthly aggregates ----------------------------------------------
    def year_complete(self, y):
        y = int(y)
        return (self.start <= date(y, 1, 1) and self.end >= date(y, 12, 31)
                and self.earliest <= date(y, 1, 31))

    def monthly(self):
        m = {k: defaultdict(int) for k in self.months}
        for r in self.window:
            b = m[r["month"]]
            k = r["kind"]
            if k == "income":
                b["income"] += r["amount"]
            elif r["spend_key"]:
                b["spending"] -= r["amount"]
                if k == "debt_payment":
                    b["debt"] -= r["amount"]
                if k == "uncat_out":
                    b["uncat"] -= r["amount"]
            elif k == "uncat_in":
                b["uncat_in"] += r["amount"]
            if r["to_savings"]:
                b["to_savings"] += r["to_savings"]
        return m


def build_summary(D):
    out = []
    w = out.append
    M = D.monthly()
    t12 = D.t12
    t12_set = set(t12)
    first6 = set(t12[:6])
    t12_rows = [r for r in D.window if r["month"] in t12_set]
    t12_label = f"T12 = {t12[0]} through {t12[-1]}"
    history_short = D.earliest > month_end(add_months(t12[0], -1))

    inc12 = sum(M[k]["income"] for k in t12 if k in M)
    sp12 = sum(M[k]["spending"] for k in t12 if k in M)
    sav12 = sum(M[k]["to_savings"] for k in t12 if k in M)
    debt12 = sum(M[k]["debt"] for k in t12 if k in M)
    avg_sp = sp12 / 12

    w("# Financial data summary\n")
    w("Computed by script from the full Actual Budget history. These figures are "
      "authoritative: do not re-add them.\n")
    w(f"- Export / as-of date: {D.end.isoformat()}")
    w(f"- Analysis window: {D.start.isoformat()} to {D.end.isoformat()} "
      f"(earliest transaction in database: {D.earliest.isoformat()})")
    w(f"- Trailing 12 months: {t12_label} (complete months only)"
      + (" - WARNING: history is shorter than 12 months, T12 figures are partial"
         if history_short else ""))
    w(f"- Transactions analysed: {len(D.window):,} (split transactions counted "
      "once, by their parts)\n")

    w("## Definitions used\n")
    w("- **Income**: transactions in categories Actual marks as income, in "
      "on-budget accounts. Uncategorized inflows are NOT counted as income "
      "(listed under data quality).")
    w("- **Spending**: on-budget outflows in expense categories (refunds net "
      "against their category), plus uncategorized outflows, plus transfers "
      "from on-budget accounts to off-budget loan/mortgage accounts (shown as "
      "'Debt payments').")
    w("- **Transfers** between accounts are never income or spending. They are "
      "identified exactly from Actual's transfer links, not guessed.")
    w("- **Surplus** = income - spending. **Savings rate** = surplus / income.")
    w("- **Contributions** = net transfers into savings/brokerage/retirement/"
      "education/HSA accounts (by the roles in names.md) from accounts outside "
      "that set. Negative = withdrawals. Payroll-deducted contributions that "
      "never pass through Actual are not visible here.")
    w("- Starting-balance entries are excluded from everything except balances.")
    w("- Amounts are USD. Positive = money in, negative = money out, except in "
      "spending tables where spending is shown as a positive number.\n")

    if D.warnings:
        w("## Script warnings\n")
        for x in D.warnings:
            w(f"- {x}")
        w("")

    # ---------------- Net worth -----------------------------------------
    w("## 1. Net worth statement (as of " + D.end.isoformat() + ")\n")
    rows = []
    tier_tot = defaultdict(int)
    for a in sorted(D.accts.values(),
                    key=lambda a: (a["role"] or "zz", a["name"].lower())):
        b = D.balance_at(a, D.end)
        if a["closed"] and b == 0:
            continue
        if a["role"] in LIQUID_NOW:
            tier = "cash (immediate)"
        elif a["role"] in LIQUID_SOON:
            tier = "liquid (~2 weeks)"
        elif a["role"] in ILLIQUID:
            tier = "illiquid"
        elif a["role"] in LIABILITY:
            tier = "liability"
        else:
            tier = "unclassified (no role)"
        tier_tot[tier] += b
        rows.append([a["name"], a["role"] or "?",
                     "off-budget" if a["offbudget"] else "on-budget",
                     tier, usd(b), a["note"] or ""])
    w(md_table(["Account", "Role", "Budget", "Liquidity tier", "Balance", "Note"],
               rows))
    assets, liabs, nw = D.net_worth_at(D.end)
    w("")
    w(md_table(["Total", "Amount"],
               [["Assets", usd(assets)], ["Liabilities", usd(liabs)],
                ["**Net worth**", f"**{usd(nw)}**"]]
               + [[f"Tier: {k}", usd(v)] for k, v in sorted(tier_tot.items())]))
    w("")

    # Net worth history
    w("### Net worth over time\n")
    pts = []
    for y in range(D.start.year, D.end.year):
        pts.append((f"{y}-12-31", date(y, 12, 31)))
    for k in t12:
        d = month_end(k)
        if (d.isoformat(), d) not in pts:
            pts.append((d.isoformat(), d))
    pts.append((D.end.isoformat(), D.end))
    seen, hist = set(), []
    for label, d in sorted(pts, key=lambda p: p[1]):
        if label in seen or d < D.earliest:
            continue
        seen.add(label)
        a_, l_, n_ = D.net_worth_at(d)
        hist.append([label, usd(a_), usd(l_), usd(n_)])
    w("Year-ends, then each month-end in T12. Off-budget accounts that are only "
      "updated occasionally (e.g. retirement) make this lumpy.\n")
    w(md_table(["Date", "Assets", "Liabilities", "Net worth"], hist))
    w("")

    # Emergency fund
    cash_now = tier_tot.get("cash (immediate)", 0)
    cash_note = ""
    if not any(a["role"] in LIQUID_NOW for a in D.accts.values()):
        cash_now = sum(max(0, D.balance_at(a, D.end)) for a in D.accts.values()
                       if not a["offbudget"])
        cash_note = (" (no checking/savings roles set in names.md, so this uses "
                     "all positive on-budget balances)")
    w("### Emergency fund\n")
    efrows = [["Immediate cash" + cash_note, usd(cash_now)],
              ["Average monthly spending, " + t12_label, usd(round(avg_sp))],
              ["Months of total spending covered",
               f"{cash_now / avg_sp:.1f}" if avg_sp > 0 else "n/a"]]
    if D.essential:
        ess = sum(-r["amount"] for r in t12_rows if r["spend_key"]
                  and r["spend_key"][0].lower() in D.essential)
        efrows += [["Essential groups used", ", ".join(D.essential)],
                   ["Average monthly essential spending", usd(round(ess / 12))],
                   ["Months of essential spending covered",
                    f"{cash_now / (ess / 12):.1f}" if ess > 0 else "n/a"]]
    w(md_table(["Measure", "Value"], efrows))
    w("")

    # ---------------- Cash flow -----------------------------------------
    w("## 2. Cash flow\n")
    w(f"### Trailing 12 months ({t12_label})\n")
    inc_list = [M[k]["income"] for k in t12 if k in M]
    cv = (statistics.pstdev(inc_list) / statistics.mean(inc_list)
          if inc_list and statistics.mean(inc_list) > 0 else None)
    w(md_table(["Measure", "Value"], [
        ["Income", usd(inc12)],
        ["Spending (incl. debt payments)", usd(sp12)],
        ["  of which debt payments to off-budget loans", usd(debt12)],
        ["Surplus", usd(inc12 - sp12)],
        ["Savings rate", pct(ratio(inc12 - sp12, inc12))],
        ["Net contributions to savings/investment accounts", usd(sav12)],
        ["Contribution rate (contributions / income)", pct(ratio(sav12, inc12))],
        ["Average monthly income", usd(round(inc12 / 12))],
        ["Average monthly spending", usd(round(avg_sp))],
        ["Monthly income variability (std dev / mean)", pct(cv)],
    ]))
    w("")

    w("### By month (whole window)\n")
    rows = []
    for k in D.months:
        b = M[k]
        partial = ""
        if k == ym(D.end) and k != D.last_full_month:
            partial = " (partial)"
        elif k == ym(D.start) and D.start.day != 1:
            partial = " (partial)"
        rows.append([k + partial, usd(b["income"]), usd(b["spending"]),
                     usd(b["income"] - b["spending"]),
                     pct(ratio(b["income"] - b["spending"], b["income"]), 0),
                     usd(b["to_savings"]), usd(b["debt"]), usd(b["uncat"])])
    w(md_table(["Month", "Income", "Spending", "Surplus", "Savings rate",
                "Contributions", "Debt pmts", "Uncategorized spend"], rows))
    w("")

    w("### By calendar year\n")
    years = sorted({k[:4] for k in D.months})
    rows = []
    for y in years:
        ks = [k for k in D.months if k.startswith(y)]
        i_ = sum(M[k]["income"] for k in ks)
        s_ = sum(M[k]["spending"] for k in ks)
        c_ = sum(M[k]["to_savings"] for k in ks)
        n = len(ks)
        if D.year_complete(y):
            label = y
        else:
            lo = max(D.start, date(int(y), 1, 1))
            hi = min(D.end, date(int(y), 12, 31))
            label = f"{y} (partial: {lo} to {hi})"
        rows.append([label, usd(i_), usd(s_), usd(i_ - s_),
                     pct(ratio(i_ - s_, i_)), usd(c_),
                     usd(round(s_ / n)) if n else "n/a"])
    w(md_table(["Year", "Income", "Spending", "Surplus", "Savings rate",
                "Contributions", "Avg monthly spending"], rows))
    w("")

    # Seasonality
    full_years = [y for y in years if D.year_complete(y)]
    if len(full_years) >= 2:
        w(f"### Seasonality (average spending by calendar month, complete years "
          f"{full_years[0]}-{full_years[-1]})\n")
        overall = statistics.mean(M[f"{y}-{m:02d}"]["spending"]
                                  for y in full_years for m in range(1, 13))
        rows = []
        for m in range(1, 13):
            v = statistics.mean(M[f"{y}-{m:02d}"]["spending"] for y in full_years)
            rows.append([date(2000, m, 1).strftime("%b"), usd(round(v)),
                         pct(ratio(v, overall) - 1 if overall else None, 0)])
        w(md_table(["Month", "Avg spending", "vs. average month"], rows))
        w("")

    # Income detail
    w(f"### Income sources ({t12_label})\n")
    inc_cat = defaultdict(int)
    inc_pay = defaultdict(Counter)
    for r in t12_rows:
        if r["kind"] == "income":
            inc_cat[r["cat"]["name"]] += r["amount"]
            inc_pay[r["cat"]["name"]][r["payee"] or "(no payee)"] += r["amount"]
    rows = [[c, usd(v), pct(ratio(v, inc12)),
             "; ".join(f"{p} {usd(a)}" for p, a in inc_pay[c].most_common(4))]
            for c, v in sorted(inc_cat.items(), key=lambda x: -x[1])]
    w(md_table(["Income category", "Total", "% of income", "Top payees"], rows)
      if rows else "_No income-category transactions in T12._")
    w("")

    # Spending by category
    cat_tot = defaultdict(int)
    cat_h1 = defaultdict(int)
    cat_h2 = defaultdict(int)
    cat_pay = defaultdict(Counter)
    for r in t12_rows:
        if not r["spend_key"]:
            continue
        v = -r["amount"]
        cat_tot[r["spend_key"]] += v
        (cat_h1 if r["month"] in first6 else cat_h2)[r["spend_key"]] += v
        cat_pay[r["spend_key"]][r["payee"] or "(no payee)"] += v
    w(f"### Spending by category ({t12_label}), ranked\n")
    w("H1 = first 6 months of T12, H2 = last 6 months. 'Change' compares H2 to H1.\n")
    rows = []
    for key, v in sorted(cat_tot.items(), key=lambda x: -x[1]):
        h1, h2 = cat_h1[key], cat_h2[key]
        chg = pct(ratio(h2 - h1, h1), 0) if h1 > 0 else ("new" if h2 > 0 else "n/a")
        rows.append([key[1], key[0], usd(v), pct(ratio(v, sp12)),
                     usd(round(v / 12)), usd(h1), usd(h2), chg,
                     "; ".join(f"{clip(p, 30)} {usd(a)}"
                               for p, a in cat_pay[key].most_common(3))])
    w(md_table(["Category", "Group", "T12 total", "% of spending", "Monthly avg",
                "H1", "H2", "Change", "Top payees"], rows))
    w("")

    grp = defaultdict(int)
    for k, v in cat_tot.items():
        grp[k[0]] += v
    w(f"### Spending by category group ({t12_label})\n")
    w(md_table(["Group", "T12 total", "% of spending", "Monthly avg"],
               [[g, usd(v), pct(ratio(v, sp12)), usd(round(v / 12))]
                for g, v in sorted(grp.items(), key=lambda x: -x[1])]))
    w("")

    # Year over year by category
    w("### Spending by category and year (year over year)\n")
    yc = defaultdict(lambda: defaultdict(int))
    for r in D.window:
        if r["spend_key"]:
            yc[r["spend_key"]][r["date"][:4]] += -r["amount"]
    ylabels = [y if D.year_complete(y) else f"{y}*" for y in years]
    rows = []
    for key in sorted(yc, key=lambda k: -sum(yc[k].values())):
        if sum(abs(v) for v in yc[key].values()) < 100:
            continue
        label = key[1] if key[0] == key[1] else f"{key[1]} ({key[0]})"
        rows.append([label] + [usd(yc[key].get(y, 0)) for y in years])
    w("`*` = partial year.\n")
    w(md_table(["Category (group)"] + ylabels, rows))
    w("")

    # Recurring
    w("### Recurring charges detected\n")
    rec, rec_payees = detect_recurring(D)
    if rec:
        w("Same payee at a regular interval in the last ~2 years (on-budget "
          "outflows, transfers excluded). 'Fixed' = 75%+ of charges within 10% of "
          "the typical amount. 'Active' = last charge within 1.5 intervals of the "
          "as-of date.\n")
        w(md_table(["Payee", "Category", "Cadence", "Amount type", "Typical",
                    "Annualized", "Charges", "First seen", "Last seen", "Active",
                    "First -> latest amount"], rec))
        n_active = sum(1 for r in rec if r[9] == "yes")
        w(f"\nActive recurring charges: {n_active}, annualized total "
          f"{usd(sum(_rec_ann_active))}\n")
    else:
        w("_None detected._\n")

    # Large one-offs
    w(f"### Large one-off purchases ({t12_label}, outflows of {usd(D.large)} or "
      "more, recurring payees excluded), top 15\n")
    big = sorted((r for r in t12_rows if r["spend_key"] and r["kind"] != "debt_payment"
                  and -r["amount"] >= D.large and r["payee"] not in rec_payees),
                 key=lambda r: r["amount"])[:15]
    w(md_table(["Date", "Payee", "Category", "Account", "Amount", "Notes"],
               [[r["date"], r["payee"] or "(no payee)",
                 r["spend_key"][1], r["acct"]["name"], usd(-r["amount"]),
                 clip(r["notes"])] for r in big])
      if big else "_None._")
    w("")

    # ---------------- Accounts & debt ------------------------------------
    w("## 3. Account activity and debt\n")
    w(f"### Every account over {t12_label}\n")
    t12_start_d = month_end(add_months(t12[0], -1))
    t12_end_d = month_end(t12[-1])
    rows = []
    for a in sorted(D.accts.values(), key=lambda a: a["name"].lower()):
        b0, b1 = D.balance_at(a, t12_start_d), D.balance_at(a, t12_end_d)
        if a["closed"] and b0 == 0 and b1 == 0:
            continue
        ar = [r for r in t12_rows if r["acct"] is a]
        xin = sum(r["amount"] for r in ar if r["transfer_id"])
        other = sum(r["amount"] for r in ar if not r["transfer_id"] and not r["starting"])
        mins = [D.balance_at(a, month_end(k)) for k in t12]
        rows.append([a["name"], a["role"] or "?",
                     "off" if a["offbudget"] else "on",
                     usd(b0), usd(b1), usd(b1 - b0), usd(xin), usd(other),
                     usd(min(mins)), len(ar)])
    w("'Net transfers in' = money moved from other accounts. 'Other activity' = "
      "everything else (spending/income for on-budget accounts; market changes, "
      "interest or direct entries for off-budget ones). 'Lowest month-end' "
      "shows money that sat untouched all year.\n")
    w(md_table(["Account", "Role", "Budget", f"Balance {t12_start_d}",
                f"Balance {t12_end_d}", "Change", "Net transfers in",
                "Other activity", "Lowest month-end", "Txns"], rows))
    w("")

    w(f"### Liabilities ({t12_label})\n")
    rows = []
    for a in sorted(D.accts.values(), key=lambda a: a["name"].lower()):
        b = D.balance_at(a, D.end)
        if not (a["role"] in LIABILITY or (not a["role"] and b < 0)):
            continue
        if a["closed"] and b == 0:
            continue
        ar = [r for r in t12_rows if r["acct"] is a]
        charges = -sum(r["amount"] for r in ar if r["amount"] < 0 and not r["transfer_id"])
        payments = sum(r["amount"] for r in ar if r["amount"] > 0)
        fees = -sum(r["amount"] for r in ar if r["amount"] < 0 and not r["transfer_id"]
                    and (INTEREST_RE.search(r["payee"]) or INTEREST_RE.search(r["notes"])
                         or (r["cat"] and INTEREST_RE.search(r["cat"]["name"]))))
        util = (f"{-b / (a['limit'] * 100) * 100:.1f}%" if a["limit"] and b < 0
                else "unknown (no limit in names.md)" if a["role"] == "credit card"
                else "n/a")
        est = (usd(round(-b * a["apr"] / 100 / 12)) if a["apr"] is not None and b < 0
               else "unknown (no APR in names.md)")
        last_pay = max((r["date"] for r in ar if r["amount"] > 0), default="none in T12")
        rows.append([a["name"], a["role"] or "?", usd(b),
                     usd(D.balance_at(a, t12_start_d)), util,
                     f"{a['apr']}%" if a["apr"] is not None else "?", est,
                     usd(charges), usd(payments),
                     f"{payments / charges:.2f}" if charges else "n/a",
                     usd(fees), last_pay])
    w("Interest/fees = rows whose payee, notes or category mention interest, "
      "finance charge, late/annual fee, etc. Payments/charges below about 1.0 on "
      "a credit card means the balance is growing.\n")
    w(md_table(["Account", "Role", "Balance now", f"Balance {t12_start_d}",
                "Utilization", "APR", "Est. monthly interest at current balance",
                "New charges", "Payments in", "Payments / charges",
                "Interest & fees found", "Last payment"], rows)
      if rows else "_No liabilities._")
    w("")

    # ---------------- Data quality ---------------------------------------
    w("## 4. Data quality\n")
    def coverage(rs):
        outs = [r for r in rs if r["kind"] in ("expense", "uncat_out")]
        n_c = sum(1 for r in outs if r["kind"] == "expense")
        v_all = -sum(r["amount"] for r in outs)
        v_c = -sum(r["amount"] for r in outs if r["kind"] == "expense")
        return (ratio(n_c, len(outs)), ratio(v_c, v_all), len(outs) - n_c)
    c12, call = coverage(t12_rows), coverage(D.window)
    w(md_table(["Period", "Categorized (by count)", "Categorized (by $)",
                "Uncategorized outflows"],
               [[t12_label, pct(c12[0]), pct(c12[1]), c12[2]],
                ["Whole window", pct(call[0]), pct(call[1]), call[2]]]))
    w("")
    unc = defaultdict(lambda: [0, 0, ""])
    for r in t12_rows:
        if r["kind"] == "uncat_out":
            u = unc[r["payee"] or "(no payee)"]
            u[0] += 1
            u[1] += -r["amount"]
            u[2] = max(u[2], r["date"])
    if unc:
        w(f"#### Top uncategorized outflows by payee ({t12_label})\n")
        w(md_table(["Payee", "Count", "Total", "Last date"],
                   [[p, v[0], usd(v[1]), v[2]] for p, v in
                    sorted(unc.items(), key=lambda x: -x[1][1])[:15]]))
        w("")
    uin = defaultdict(lambda: [0, 0])
    for r in t12_rows:
        if r["kind"] == "uncat_in":
            u = uin[r["payee"] or "(no payee)"]
            u[0] += 1
            u[1] += r["amount"]
    if uin:
        w(f"#### Uncategorized inflows, not counted as income ({t12_label})\n")
        w(md_table(["Payee", "Count", "Total"],
                   [[p, v[0], usd(v[1])] for p, v in
                    sorted(uin.items(), key=lambda x: -x[1][1])[:10]]))
        w("")
    if D.people:
        flagged = []
        for key, v in sorted(cat_tot.items(), key=lambda x: -x[1]):
            for person in D.people:
                if person.lower() in key[1].lower() or person.lower() in key[0].lower():
                    samples = list(dict.fromkeys(
                        clip(r["notes"], 50) for r in t12_rows
                        if r["spend_key"] == key and r["notes"]))[:5]
                    flagged.append([key[1], person, usd(v),
                                    "; ".join(f"{clip(p, 25)} {usd(a)}" for p, a in
                                              cat_pay[key].most_common(4)),
                                    " / ".join(samples) or "(no notes)"])
                    break
        if flagged:
            w(f"#### Categories named after people ({t12_label})\n")
            w("These hide what the money was actually for. Use payees and notes "
              "to infer the real purpose.\n")
            w(md_table(["Category", "Person", "T12 total", "Top payees",
                        "Sample notes"], flagged))
            w("")
    unclr = [r for r in t12_rows if r["cleared"] is False and not r["starting"]]
    no_pay = sum(1 for r in t12_rows if not r["payee"] and r["kind"] in
                 ("expense", "uncat_out"))
    w(f"- Uncleared transactions in T12: {len(unclr)} "
      f"(net {usd(sum(r['amount'] for r in unclr))})")
    w(f"- Spending transactions with no payee in T12: {no_pay}")
    orphan = sum(1 for r in D.window if r["transfer_id"] and r["other"] is None)
    if orphan:
        w(f"- Transfers whose other side is missing: {orphan}")
    w("")
    return "\n".join(out)


_rec_ann_active = []


def detect_recurring(D):
    """Returns (table rows, set of payees considered recurring)."""
    _rec_ann_active.clear()
    since = D.end - timedelta(days=760)
    groups = defaultdict(list)
    for r in D.window:
        if r["d"] >= since and r["kind"] in ("expense", "uncat_out") and r["payee"]:
            groups[r["payee"]].append(r)
    out = []
    payees = set()
    for payee, rs in groups.items():
        if len(rs) < 2:
            continue
        rs.sort(key=lambda r: r["date"])
        # collapse same-day duplicates
        days = sorted({r["d"] for r in rs})
        if len(days) < 2:
            continue
        gaps = [(b - a).days for a, b in zip(days, days[1:])]
        med = statistics.median(gaps)
        cad = next((c for c in CADENCES if c[1] <= med <= c[2]), None)
        if not cad:
            continue
        name, lo, hi, typ = cad
        min_n = 2 if name in ("annual", "semiannual") else 3
        if len(days) < min_n:
            continue
        regular = sum(1 for g in gaps if lo * 0.8 <= g <= hi * 1.2) / len(gaps)
        if regular < 0.6:
            continue
        amts = [-r["amount"] for r in rs]
        typical = statistics.median(amts)
        if typical <= 0:
            continue
        fixed_share = sum(1 for a in amts if abs(a - typical) <= 0.10 * typical) / len(amts)
        fixed = fixed_share >= 0.75
        if not fixed and name in ("weekly", "biweekly"):
            continue  # weekly variable spend (groceries, gas) isn't a subscription
        ann = round(typical * 365 / typ)
        active = (D.end - days[-1]).days <= typ * 1.5
        cats = Counter(r["spend_key"][1] for r in rs if r["spend_key"])
        out.append((ann, [payee, cats.most_common(1)[0][0] if cats else "",
                          name, "fixed" if fixed else "variable", usd(round(typical)),
                          usd(ann), len(rs), days[0].isoformat(),
                          days[-1].isoformat(), "yes" if active else "no",
                          f"{usd(amts[0])} -> {usd(amts[-1])}"]))
        payees.add(payee)
        if active:
            _rec_ann_active.append(ann)
    out.sort(key=lambda x: -x[0])
    return [r for _, r in out[:50]], payees


# --------------------------------------------------------------------------
# Prompt assembly and the LLM call
# --------------------------------------------------------------------------
def build_messages(prompt_dir, situation, names_text, summary, as_of):
    system = strip_comments(
        (prompt_dir / "prompt-system.md").read_text(encoding="utf-8"))
    task = strip_comments(
        (prompt_dir / "prompt-analysis.md").read_text(encoding="utf-8"))
    user = (task.replace("{{AS_OF}}", as_of)
                .replace("{{SITUATION}}", strip_comments(situation).strip()
                         or "_Not provided._")
                .replace("{{NAMES}}", strip_comments(names_text).strip()
                         or "_Not provided._")
                .replace("{{SUMMARY}}", summary.strip()))
    user = re.sub(r"\n{3,}", "\n\n", user).strip()
    return [{"role": "system", "content": system.strip()},
            {"role": "user", "content": user}]


REASONING_LEVELS = ["off", "low", "high", "xhigh"]


def reasoning_kwargs(level):
    """Chat-template kwargs for a Qwen4 reasoning level. llama-server ignores a
    top-level reasoning_effort for this template, so it goes in
    chat_template_kwargs. "off" is sent as enable_thinking=false because
    reasoning_effort="off" currently makes llama-server return HTTP 500."""
    if level == "off":
        return {"enable_thinking": False}
    return {"reasoning_effort": level}


def call_llm(url, model, messages, max_tokens, temperature, timeout, reasoning):
    body = {"model": model, "messages": messages, "stream": True,
            "max_tokens": max_tokens,
            "chat_template_kwargs": reasoning_kwargs(reasoning)}
    if temperature is not None:
        body["temperature"] = temperature
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if os.environ.get("LLM_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['LLM_API_KEY']}"
    req = urllib.request.Request(url.rstrip("/") + "/chat/completions",
                                 data=json.dumps(body).encode(), headers=headers,
                                 method="POST")
    ctx = ssl.create_default_context(cafile=os.environ.get("LLM_CA_BUNDLE") or None)

    content, reasoning = [], []
    meta = {"finish_reason": None, "timings": None, "usage": None}
    shown_thinking = shown_writing = False
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if "error" in chunk:
                    raise RuntimeError(json.dumps(chunk["error"]))
                for ch in chunk.get("choices", []):
                    delta = ch.get("delta") or {}
                    rc = delta.get("reasoning_content")
                    c = delta.get("content")
                    if rc:
                        reasoning.append(rc)
                        if not shown_thinking:
                            info("Model is thinking...")
                            shown_thinking = True
                        n = sum(len(x) for x in reasoning)
                        print(f"\r  {n:,} characters of reasoning", end="",
                              file=sys.stderr, flush=True)
                    if c:
                        if not shown_writing:
                            if shown_thinking:
                                print(file=sys.stderr)
                            info("Writing report:\n")
                            shown_writing = True
                        content.append(c)
                        sys.stdout.write(c)
                        sys.stdout.flush()
                    if ch.get("finish_reason"):
                        meta["finish_reason"] = ch["finish_reason"]
                if chunk.get("timings"):
                    meta["timings"] = chunk["timings"]
                if chunk.get("usage"):
                    meta["usage"] = chunk["usage"]
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:2000]
        raise RuntimeError(f"HTTP {e.code} from {url}: {detail}") from None
    except KeyboardInterrupt:
        meta["finish_reason"] = "interrupted"
    print(file=sys.stdout)
    meta["seconds"] = round(time.time() - t0, 1)

    text, think = "".join(content), "".join(reasoning)
    # Some setups return <think>...</think> inside content instead.
    m = re.match(r"\s*<think>(.*?)</think>\s*(.*)", text, re.S)
    if m:
        think = (think + "\n" + m.group(1)).strip()
        text = m.group(2)
    return text, think, meta


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main():
    load_dotenv(HERE / ".env")
    ap = argparse.ArgumentParser(
        description="Actual Budget -> financial summary -> local LLM report.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="See the docstring at the top of this file for env vars.")
    ap.add_argument("--start", help="analysis start date YYYY-MM-DD "
                    "(default: earliest transaction)")
    ap.add_argument("--end", help="analysis end / as-of date YYYY-MM-DD "
                    "(default: today)")
    ap.add_argument("--large", type=float, default=500,
                    help="flag one-off purchases at or above this many dollars "
                    "(default 500)")
    ap.add_argument("--no-send", action="store_true",
                    help="build summary.md and prompt.md but don't call the LLM")
    ap.add_argument("--list-accounts", action="store_true",
                    help="print every account name (open and closed) for "
                    "filling in names.md, then exit")
    ap.add_argument("--reuse", metavar="EXPORT_DIR",
                    help="skip the Actual export; re-send an earlier summary.md "
                    "with the current prompt and context files")
    ap.add_argument("--llm-url", default=os.environ.get("LLM_URL", DEFAULT_LLM_URL))
    ap.add_argument("--model", default=os.environ.get("LLM_MODEL", "qwen4"))
    ap.add_argument("--max-tokens", type=int, default=262144,
                    help="cap on generated tokens incl. reasoning (default 262144)")
    ap.add_argument("--reasoning", type=lambda v: "off" if v == "none" else v,
                    choices=REASONING_LEVELS,
                    default=os.environ.get("LLM_REASONING", "high"),
                    help="model reasoning effort: off (or none), low, high, "
                    "xhigh (default high)")
    ap.add_argument("--temperature", type=float, default=None,
                    help="default: whatever llama-server was started with")
    ap.add_argument("--timeout", type=int, default=900,
                    help="seconds to wait for each chunk from the server (default 900)")
    ap.add_argument("--situation", default=str(HERE / "my-situation.md"))
    ap.add_argument("--names", default=str(HERE / "names.md"))
    ap.add_argument("--prompt-dir", default=str(HERE))
    ap.add_argument("--out", default=str(HERE / "exports"),
                    help="parent folder for export folders")
    args = ap.parse_args()

    os.umask(0o077)  # everything written is private to you

    if args.list_accounts:
        with_actual(list_accounts)
        return

    for flag in ("start", "end"):
        v = getattr(args, flag)
        if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            die(f"--{flag} must look like 2022-08-19")

    situation, essential = load_situation(Path(args.situation))
    names_text, names_accounts, people = load_names(Path(args.names))
    prompt_dir = Path(args.prompt_dir)

    if args.reuse:
        out_dir = Path(args.reuse)
        summary = (out_dir / "summary.md").read_text(encoding="utf-8")
        m = re.search(r"Export / as-of date: (\d{4}-\d{2}-\d{2})", summary)
        as_of = m.group(1) if m else "unknown"
        info(f"Reusing {out_dir / 'summary.md'}")
    else:
        accounts, categories, txns = with_actual(export_from_actual)

        end = parse_date(args.end) if args.end else date.today()
        start = parse_date(args.start) if args.start else None
        info(f"Got {len(accounts)} accounts, {len(categories)} categories, "
             f"{len(txns):,} transactions. Computing summary...")
        D = Data(accounts, categories, txns, names_accounts, people, start, end,
                 round(args.large * 100), essential)
        summary = build_summary(D)
        as_of = end.isoformat()
        out_dir = Path(args.out) / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "summary.md").write_text(summary, encoding="utf-8")
        for x in D.warnings:
            warn(x)

    messages = build_messages(prompt_dir, situation, names_text, summary, as_of)
    prompt_md = "\n\n".join(f"<!-- {m['role'].upper()} -->\n\n{m['content']}"
                            for m in messages)
    (out_dir / "prompt.md").write_text(prompt_md, encoding="utf-8")
    approx = sum(len(m["content"]) for m in messages) // 3
    info(f"Prompt saved to {out_dir / 'prompt.md'} "
         f"(~{approx:,} tokens, rough estimate).")

    if args.no_send:
        info("--no-send given; not calling the model.")
        return

    info(f"Sending to {args.llm_url} (model '{args.model}', "
         f"reasoning {args.reasoning})...")
    try:
        report, reasoning, meta = call_llm(args.llm_url, args.model, messages,
                                           args.max_tokens, args.temperature,
                                           args.timeout, args.reasoning)
    except (RuntimeError, urllib.error.URLError, OSError) as e:
        die(f"LLM request failed: {e}\nThe prompt is saved in {out_dir}; retry "
            f"with --reuse {out_dir}")

    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    report_path = out_dir / "report.md"
    if report_path.exists():  # --reuse: keep earlier reports
        report_path = out_dir / f"report_{stamp}.md"
    header = (f"<!-- model: {args.model} | reasoning: {args.reasoning} | as of {as_of} | generated {stamp} "
              f"| finish: {meta['finish_reason']} -->\n\n")
    report_path.write_text(header + report, encoding="utf-8")
    if reasoning:
        (report_path.with_name(report_path.stem.replace("report", "reasoning")
                               + ".md")).write_text(reasoning, encoding="utf-8")
    (out_dir / "run.json").write_text(json.dumps(
        {"model": args.model, "llm_url": args.llm_url, "as_of": as_of,
         "reasoning": args.reasoning, "max_tokens": args.max_tokens,
         "temperature": args.temperature,
         **meta}, indent=2), encoding="utf-8")

    if meta["finish_reason"] == "length":
        warn(f"the model hit --max-tokens ({args.max_tokens}) before finishing. "
             f"Re-run with a higher --max-tokens using --reuse {out_dir}")
    elif meta["finish_reason"] == "interrupted":
        warn("interrupted; the partial report was saved.")
    if not report.strip():
        warn("the model returned no report text (only reasoning?). Check "
             "reasoning.md and consider a higher --max-tokens.")
    t = meta.get("timings") or {}
    if t:
        info(f"Prompt: {t.get('prompt_n', '?')} tokens; generated "
             f"{t.get('predicted_n', '?')} tokens at "
             f"{t.get('predicted_per_second', 0):.1f} tok/s.")
    info(f"Done. Report: {report_path}")


if __name__ == "__main__":
    main()
