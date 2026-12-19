# actual-health

A financial-health review of your [Actual Budget](https://actualbudget.org) data, written by a local LLM.

The script exports your budget with the official `actual` CLI and does all the arithmetic itself: net worth over time, cash flow, savings rate, category trends, recurring charges, debt costs and data-quality checks. It then hands a compact summary to a llama.cpp `llama-server` (or any OpenAI-compatible endpoint), which interprets it.

The model never sees raw transactions. Local models are unreliable at summing thousands of rows, and six years of history fits in roughly 10–20k tokens once it's summarized.

## Requirements

- Python 3.9+ (standard library only, no `pip install` needed)
- Node.js 22+ and the Actual CLI: `npm install -g @actual-app/cli`. Without it, the script falls back to `npx`, which is slower.
- A running `llama-server` or other OpenAI-compatible chat endpoint.

## Setup

```bash
cp my-situation.example.md my-situation.md   # household, goals, constraints
cp names.example.md names.md                 # people + account roles
cp .env.example .env                         # LLM_URL etc. (optional)
```

These three files and `exports/` are gitignored. Fill them in once.

The **Accounts** table in `names.md` matters most. Each account's role (checking, savings, credit card, mortgage, retirement…) decides:

- the liquidity tiers,
- which transfers count as savings contributions,
- which transfers count as debt payments.

Credit limits and APRs let the script compute utilization and interest cost.

## Usage

```bash
./actual-health.py                          # full history, as of today
./actual-health.py --start 2021-01-01 --end 2026-11-30
./actual-health.py --no-send                # build summary/prompt, skip the model
./actual-health.py --reuse exports/2026-12-19_15-30-00
                                            # re-ask the model after editing the
                                            # prompt or my-situation.md, no re-export
./actual-health.py --help
```

Each run creates `exports/<timestamp>/` containing:

| File | Contents |
|---|---|
| `summary.md` | The computed figures. Worth reading on its own. |
| `prompt.md` | The exact system and user messages that were sent. |
| `report.md` | The model's analysis. With `--reuse`, later runs add `report_<timestamp>.md` instead of overwriting. |
| `reasoning.md` | The model's thinking, if the server returns it. |
| `run.json` | Model, finish reason, token counts and speed. |

## Credentials

Credentials are never passed as command-line arguments. Set them as environment variables, or leave them unset and the script asks for them with hidden input:

| Variable | Notes |
|---|---|
| `ACTUAL_SERVER_URL` | |
| `ACTUAL_SYNC_ID` | Settings → Advanced settings |
| `ACTUAL_PASSWORD` or `ACTUAL_SESSION_TOKEN` | |
| `ACTUAL_ENCRYPTION_PASSWORD` | Only for end-to-end encrypted budgets |

Each secret also has a `*_FILE` variant (for example `ACTUAL_PASSWORD_FILE=/path/to/file`), which the CLI reads directly.

The budget is downloaded into a private temporary directory, in RAM under `$XDG_RUNTIME_DIR` when that exists, and deleted when the script exits. Nothing stays in `~/.actual-cli/data`. Every file the script writes is readable only by you (umask 077).

## LLM settings

| Variable / flag | Default |
|---|---|
| `LLM_URL` / `--llm-url` | `http://localhost:8080/v1` |
| `LLM_MODEL` / `--model` | `qwen4` (llama-server uses whatever model it loaded) |
| `LLM_API_KEY` | Set this if llama-server runs with `--api-key` |
| `LLM_CA_BUNDLE` | Path to a CA certificate, if your reverse proxy uses a private CA |
| `--max-tokens` | 32768, which includes reasoning tokens |
| `--temperature` | Unset, so the server's own sampling settings apply |

The response is streamed, so a reverse proxy with an idle timeout won't cut off a long thinking phase. If the run ends with `finish: length`, raise `--max-tokens` and re-run with `--reuse`.

## How the numbers are defined

These definitions also appear at the top of every `summary.md`.

- **Income**: transactions in Actual's income categories, in on-budget accounts.
- **Spending**: on-budget expense-category outflows (refunds net against their category), plus uncategorized outflows, plus transfers to off-budget loan or mortgage accounts.
- **Transfers**: never counted as income or spending. They're identified from Actual's `transfer_id` links, not guessed.
- **Split transactions**: counted once, by their parts.
- **Starting balances**: excluded from everything except balances.
- **Contributions**: net transfers into savings, brokerage, retirement, education or HSA accounts. Payroll 401k deductions are only visible if you record them in Actual. If you don't, say so in `my-situation.md`.
- **Recurring charges**: the same payee at a regular interval (weekly through annual). Variable weekly spending such as groceries is excluded.

## Customizing

- `prompt-system.md` sets the model's ground rules.
- `prompt-analysis.md` is the task, scoring rubric and report structure. The `{{SITUATION}}`, `{{NAMES}}`, `{{SUMMARY}}` and `{{AS_OF}}` placeholders are filled in by the script.

HTML comments in any of the markdown files are stripped before sending, so you can leave notes to yourself.

## Try it without real data

`tests/fake_actual.py` stands in for the CLI and serves six years of synthetic household data:

```bash
ACTUAL_CLI="python3 tests/fake_actual.py" ACTUAL_SERVER_URL=x ACTUAL_SYNC_ID=x \
ACTUAL_PASSWORD=x ./actual-health.py --end 2026-12-15 \
  --situation tests/demo-situation.md --names tests/demo-names.md
```

## Privacy

`summary.md`, `prompt.md` and `report.md` hold your real financial details. They stay on your machine and your LLM server, and `exports/` is gitignored. Delete old export folders when you no longer need them.
