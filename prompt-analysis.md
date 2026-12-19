<!--
User message template. The script fills in:
  {{SITUATION}}  your my-situation.md
  {{NAMES}}      your names.md
  {{SUMMARY}}    the computed data summary
  {{AS_OF}}      the export / as-of date
The data comes first and the instructions last, which works better with long
prompts on local models. HTML comments are stripped before sending.
-->
# Household context

{{SITUATION}}

# Names key (people and accounts)

{{NAMES}}

{{SUMMARY}}

---

# Your task

Using the household context, the names key and the data summary above (as of {{AS_OF}}), assess this household's financial health and give a prioritized plan to improve it.

Work through these areas, citing the summary's tables:

**A. Net worth and liquidity** (summary section 1)
- Summarize assets, liabilities and net worth by liquidity tier. Describe the trend in the net worth history (year-ends and the last 12 month-ends): how much it grew per year, and whether growth came from saving or from market changes in off-budget accounts (compare with "Net transfers in" vs "Other activity" in section 3).
- Emergency fund: use the months-of-coverage figures. Compare them with the target in the household context. If money in a cash account is earmarked for a goal in the household context, subtract it and show the formula.

**B. Cash flow** (summary section 2)
- Describe income stability (variability %), the T12 savings rate and the contribution rate, and how they compare with earlier calendar years.
- Name the five largest spending categories and any category with a sharp H1→H2 change (more than about 25%, and meaningful in dollars). Use the "Top payees" column to explain what drove it.
- Seasonality: name the expensive months, if the table exists.
- Recurring charges: list the active ones worth reviewing (largest annualized cost, price increases visible in "First -> latest amount", overlapping services). Separately note inactive ones as already cancelled.
- Large one-off purchases: point out any patterns.

**C. Debt** (summary section 3, Liabilities)
- For each liability, give the balance, utilization, estimated interest cost, payments/charges ratio, and any interest or fees found. Flag any credit card carrying interest, any utilization above the threshold in the household context, and any payments/charges ratio below 1.0.

**D. Investing and retirement**
- Contribution rate (from B) and which accounts receive the contributions (section 3, "Net transfers in").
- Split of investable assets between tax-advantaged accounts (retirement, education, HSA) and taxable brokerage, as of the as-of date, with the formula. Comment on it given the tax bracket in the household context.
- Idle cash: use "Lowest month-end" in section 3 for cash accounts. Money that never dropped below a level all year beyond the emergency-fund target is a candidate to move. Quantify it.

**E. Scorecard.** Score 1–5 using these anchors, with a one-line rationale that cites a number:

| Area | 5 | 3 | 1 |
|---|---|---|---|
| Income stability | variability < 10%, stable employer income | 10–30% | > 50%, or income fell year over year |
| Savings rate (T12) | ≥ 20% | 10–15% (4 = 15–20%, 2 = 5–10%) | < 5% |
| Emergency fund | ≥ target months | ≥ 50% of target | < 25% of target |
| Debt load | no interest-bearing debt except a mortgage | revolving balances paid down steadily | card balances growing or interest/fees recurring |
| Retirement readiness | at or above the common rule-of-thumb retirement savings multiple of annual income for their age (about 1× by 30, 3× by 40, 6× by 50, 8× by 60) | about half of it | well under a quarter |
| Data hygiene | ≥ 98% of spending categorized by dollars (T12) | 90–95% | < 80% |

Use 2 and 4 for values in between. If an area can't be scored from the data, give "n/a" and say why.

# Output format

Write the report in exactly this structure, aiming for roughly 2,000–3,500 words:

1. **Executive summary**: no more than 150 words, covering the 3–4 most important takeaways.
2. **Net worth and liquidity**: a table, then commentary.
3. **Cash flow**: key tables and the flagged patterns from B.
4. **Debt review**
5. **Investing and retirement**
6. **Scorecard**: a table with Area | Score | Rationale.
7. **Action plan**: a table with columns Priority (1 = do first) | Action | Why (evidence from the data) | Expected impact (in dollars where possible) | Timeframe. Group the rows under (a) fixes for problems the data revealed, (b) optimizations, (c) moves toward the stated goals. At most 12 actions in total.
8. **Data-quality fixes**: specific clean-up steps in Actual Budget. For example, which payees to categorize, rules to create, and person-named categories to split by purpose.
9. **Open questions**: up to 5 questions whose answers would most change this analysis.
