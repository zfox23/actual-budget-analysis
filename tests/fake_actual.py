#!/usr/bin/env python3
"""
A stand-in for the `actual` CLI that serves six years of synthetic household
data, so you can test actual-health.py without a real budget.

    ACTUAL_CLI="python3 tests/fake_actual.py" ACTUAL_SERVER_URL=x \
    ACTUAL_SYNC_ID=x ACTUAL_PASSWORD=x \
    ./actual-health.py --end 2026-12-15 --no-send \
        --situation tests/demo-situation.md --names tests/demo-names.md

It answers only the commands actual-health.py uses (accounts list, query run)
and mimics their JSON output: amounts in integer cents and rows keyed by the
selected field names, with split parents present unless filtered out.
"""
import json
import random
import sys
from datetime import date, timedelta

START, END = date(2021, 1, 1), date(2026, 12, 15)

ACCOUNTS = [
    ("acc-chk", "Joint Checking", False, False),
    ("acc-hysa", "Ally HYSA", False, False),
    ("acc-cc", "Chase Sapphire", False, False),
    ("acc-401k", "Fidelity 401k", True, False),
    ("acc-brk", "Vanguard Brokerage", True, False),
    ("acc-mort", "Mortgage", True, False),
    ("acc-old", "Old Discover", False, True),
    ("acc-myst", "PayPal Balance", False, False),
]
GROUPS = {"g-inc": "Income", "g-house": "Housing", "g-food": "Food",
          "g-trans": "Transportation", "g-subs": "Subscriptions",
          "g-fam": "Family", "g-shop": "Shopping", "g-inv": "Investing",
          "g-fin": "Financial"}
CATS = [  # id, name, group, is_income
    ("c-pay", "Paycheck", "g-inc", True),
    ("c-oinc", "Other Income", "g-inc", True),
    ("c-start", "Starting Balances", "g-inc", True),
    ("c-util", "Utilities", "g-house", False),
    ("c-mort", "Mortgage", "g-house", False),
    ("c-groc", "Groceries", "g-food", False),
    ("c-dine", "Dining Out", "g-food", False),
    ("c-gas", "Gas", "g-trans", False),
    ("c-car", "Car Maintenance", "g-trans", False),
    ("c-stream", "Streaming", "g-subs", False),
    ("c-gym", "Gym", "g-subs", False),
    ("c-sam", "Sam", "g-fam", False),
    ("c-home", "Home Goods", "g-shop", False),
    ("c-inv", "Investments", "g-inv", False),
    ("c-fees", "Bank Fees & Interest", "g-fin", False),
]
PAYEES = {}


def build():
    rnd = random.Random(42)
    rows = []
    n = [0]

    def add(d, acct, amt, payee=None, cat=None, notes="", start=False,
            transfer_id=None, rid=None, parent=False, child=False, parent_id=None,
            cleared=True):
        n[0] += 1
        r = {"id": rid or f"t{n[0]}", "date": d.isoformat(), "account": acct,
             "amount": int(round(amt)), "payee": payee, "category": cat,
             "notes": notes, "transfer_id": transfer_id,
             "starting_balance_flag": start, "cleared": cleared,
             "is_parent": parent, "is_child": child, "parent_id": parent_id,
             "imported_payee": payee or ""}
        rows.append(r)
        return r

    def transfer(d, a, b, amt, cat=None, notes=""):
        """Move amt cents from account a to account b."""
        n[0] += 1
        ida, idb = f"x{n[0]}a", f"x{n[0]}b"
        names = dict((x[0], x[1]) for x in ACCOUNTS)
        add(d, a, -amt, f"Transfer : {names[b]}", cat, notes, transfer_id=idb, rid=ida)
        add(d, b, amt, f"Transfer : {names[a]}", None, notes, transfer_id=ida, rid=idb)

    # starting balances
    s = START
    add(s, "acc-chk", 1_000_000, "Starting Balance", "c-start", start=True)
    add(s, "acc-hysa", 2_000_000, "Starting Balance", "c-start", start=True)
    add(s, "acc-cc", -150_000, "Starting Balance", "c-start", start=True)
    add(s, "acc-401k", 5_000_000, "Starting Balance", None, start=True)
    add(s, "acc-brk", 1_000_000, "Starting Balance", None, start=True)
    add(s, "acc-mort", -30_000_000, "Starting Balance", None, start=True)
    add(s, "acc-old", -50_000, "Starting Balance", "c-start", start=True)
    transfer(date(2021, 2, 1), "acc-chk", "acc-old", 50_000)

    d = START
    mort_bal = -30_000_000
    k401 = 5_000_000
    while d <= END:
        # biweekly paycheck (Fridays from Jan 8 2021), raise in 2024
        if d.weekday() == 4 and ((d - date(2021, 1, 8)).days % 14 == 0):
            add(d, "acc-chk", 330_000 if d.year >= 2024 else 300_000,
                "Acme Corp", "c-pay")
            k401 += 60_000  # payroll 401k contribution recorded off-budget
            add(d, "acc-401k", 60_000, "Payroll contribution", None)
        if d.day == 15:
            add(d, "acc-chk", 400_000, "Springfield Schools", "c-pay")
        if d.day == 1:
            # mortgage: $2,200 transfer, interest accrues on the loan account
            transfer(d, "acc-chk", "acc-mort", 220_000, "c-mort")
            interest = round(-mort_bal * 0.0325 / 12)
            add(d, "acc-mort", -interest, "Mortgage interest", None)
            mort_bal += 220_000 - interest
            # savings and investing
            transfer(d, "acc-chk", "acc-hysa", 100_000)
            transfer(d, "acc-chk", "acc-brk", 50_000, "c-inv")
            # market drift on 401k
            chg = round(k401 * rnd.uniform(-0.03, 0.04))
            k401 += chg
            add(d, "acc-401k", chg, "Market change", None)
            add(d, "acc-brk", round(50_000 * rnd.uniform(-1, 2)), "Market change", None)
        if d.day == 28:
            add(d, "acc-hysa", rnd.randint(4_000, 9_000), "Ally Bank", "c-oinc",
                notes="interest")
        if d.day == 3:
            add(d, "acc-cc", -(1799 if d >= date(2025, 3, 1) else 1549),
                "Netflix", "c-stream")
            add(d, "acc-cc", -1099, "Spotify", "c-stream")
            if d < date(2025, 6, 1):
                add(d, "acc-chk", -4000, "Planet Fitness", "c-gym")
        if d.day == 20:
            winter = d.month in (12, 1, 2)
            add(d, "acc-chk", -rnd.randint(25_000 if winter else 14_000,
                                           38_000 if winter else 22_000),
                "Duke Energy", "c-util")
        if d.month == 6 and d.day == 10:
            add(d, "acc-cc", -14_900, "Amazon Prime", "c-stream")
        if d.weekday() == 5:
            add(d, "acc-cc", -rnd.randint(14_000, 26_000), "Kroger", "c-groc")
        if d.weekday() == 0:
            add(d, "acc-cc", -rnd.randint(4_000, 6_500), "Shell", "c-gas")
        if rnd.random() < 0.12:
            add(d, "acc-cc", -rnd.randint(3_000, 12_000),
                rnd.choice(["Chipotle", "Olive Garden", "Local Pizza"]), "c-dine")
        if rnd.random() < 0.05:
            add(d, "acc-cc", -rnd.randint(2_000, 9_000), "Target", "c-sam",
                notes=rnd.choice(["kids shoes", "birthday gift", "school supplies"]))
        if rnd.random() < 0.04:
            # uncategorized Amazon orders, more of them recently
            if d.year >= 2025 or rnd.random() < 0.3:
                add(d, "acc-cc", -rnd.randint(1_500, 8_000), "Amazon", None)
        if d.day == 5 and d.month in (3, 9):
            add(d, "acc-chk", -rnd.randint(30_000, 70_000), "Firestone", "c-car")
        # credit card payment on the 25th: pays the month's charges, until 2026
        if d.day == 25:
            month_rows = [r for r in rows if r["account"] == "acc-cc"
                          and r["date"][:7] == d.isoformat()[:7] and r["amount"] < 0
                          and not r["transfer_id"] and not r["starting_balance_flag"]]
            charges = -sum(r["amount"] for r in month_rows)
            pay = charges if d.year < 2026 else round(charges * 0.7)
            if d == date(2021, 1, 25):
                pay += 150_000
            transfer(d, "acc-chk", "acc-cc", pay)
        if d.year == 2026 and d.day == 22 and d.month >= 3:
            add(d, "acc-cc", -rnd.randint(4_000, 12_000), "INTEREST CHARGE", "c-fees")
        d += timedelta(days=1)

    # A split transaction (parent + children)
    p = add(date(2026, 4, 12), "acc-cc", -30_000, "Costco", None, parent=True,
            rid="split-parent")
    add(date(2026, 4, 12), "acc-cc", -20_000, "Costco", "c-groc", child=True,
        parent_id=p["id"])
    add(date(2026, 4, 12), "acc-cc", -10_000, "Costco", "c-home", child=True,
        parent_id=p["id"])
    # large one-offs
    add(date(2026, 3, 8), "acc-cc", -240_000, "Ashley Furniture", "c-home",
        notes="living room sofa")
    add(date(2026, 7, 19), "acc-chk", -185_000, "Apple", None, notes="laptop")
    # uncategorized inflow and an account with no role
    add(date(2026, 5, 2), "acc-chk", 12_000, "Venmo", None, notes="split dinner")
    add(date(2026, 2, 2), "acc-myst", 45_000, "eBay", None, notes="sold old bike")
    add(date(2026, 12, 10), "acc-cc", -6_200, "Chipotle", "c-dine", cleared=False)
    return rows


def balance(rows, acct):
    return sum(r["amount"] for r in rows if r["account"] == acct and not r["is_parent"])


def main(argv):
    args = argv[1:]
    fmt_i = args.index("--format") if "--format" in args else -1
    if fmt_i >= 0:
        del args[fmt_i:fmt_i + 2]
    rows = build()
    if args[:2] == ["accounts", "list"]:
        out = [{"id": a, "name": nm, "offbudget": off, "closed": closed,
                "balance": balance(rows, a)}
               for a, nm, off, closed in ACCOUNTS
               if closed is False or "--include-closed" in args]
        print(json.dumps(out, indent=2))
        return
    if args[:2] == ["query", "run"]:
        opt = {args[i]: args[i + 1] for i in range(2, len(args) - 1, 2)}
        table = opt["--table"]
        fields = opt["--select"].split(",")
        if table == "categories":
            data = [{"id": c, "name": nm, "is_income": inc, "hidden": False,
                     "group.name": GROUPS[g]} for c, nm, g, inc in CATS]
        elif table == "transactions":
            data = rows
            flt = json.loads(opt.get("--filter", "{}"))
            if "is_parent" in flt:
                data = [r for r in data if r["is_parent"] == flt["is_parent"]]
            data = sorted(data, key=lambda r: r["date"],
                          reverse=opt.get("--order-by", "").endswith(":desc"))
            data = [dict(r, **{"payee.name": r["payee"]}) for r in data]
        else:
            print(f"fake_actual: unsupported table {table}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps([{f: r.get(f) for f in fields} for r in data], indent=2))
        return
    print(f"fake_actual: unsupported command {' '.join(args)}", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main(sys.argv)
