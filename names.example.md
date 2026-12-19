<!--
Copy this file to names.md (which is gitignored). The whole file is shown to
the model, and the script also reads the Accounts table itself. HTML comments
are stripped first, so the example rows in comments are ignored.
-->
# Names key

## People
Names that appear in payees, categories or notes, so spending is read correctly.

| Name as it appears | Who they are |
|---|---|
<!--
| Sam | spouse |
| Alex Doe | child, 10 |
| Jamie | child, 6 |
-->

## Accounts
Account names must match Actual exactly (case doesn't matter). Run
`./actual-health.py --list-accounts` to see them; it prompts for your server
and encryption passwords. See "Finding your account names" in README.md.

Roles: checking, savings, cash, credit card, loan, mortgage, brokerage,
retirement, education, hsa, property, other. Common aliases also work:
hysa, 401k, ira, roth, 529, i-bonds, taxable, heloc, auto loan.

The role decides liquidity tiers, what counts as a savings contribution, and
which transfers count as debt payments. Credit limit and APR are optional, but
without them utilization and interest can't be computed.

| Account | Role | Credit limit ($) | APR (%) | Note |
|---|---|---|---|---|
<!--
| Joint Checking | checking | | | |
| Ally HYSA | savings | | | house fund lives here |
| Chase Sapphire | credit card | 15000 | 24.99 | paid in full monthly |
| Fidelity 401k | retirement | | | |
| Vanguard Brokerage | brokerage | | | |
| Kids 529 | education | | | |
| Mortgage | mortgage | | 6.25 | 30-yr fixed, 2019 |
-->
