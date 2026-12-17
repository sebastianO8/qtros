# Getting started

This guide is for someone who has never used QTROS and doesn't trade. Do the steps in
[Use it](../README.md#use-it) in the README first. Words you don't know are in the
[glossary](glossary.md).

## What QTROS does

You give it a trading rule. It replays past prices one bar at a time, follows your rule exactly,
charges trading costs, and tells you what would have happened. No real money is ever involved:
QTROS cannot place real trades.

A result has to answer two separate questions:

1. **Did the rule make money on these past prices?**
2. **Is that a reason to believe it would work again?**

Most good-looking results fail the second question. QTROS is strict about it on purpose.

## Read a result

Every run prints a plain-language summary and saves it in the run's folder, as `summary.txt` and
at the top of `report.html`. Read it in this order.

| Section | What to look for |
|---|---|
| The first line | The verdict in one sentence (see the table below). |
| What was tested | The dates, the number of trades, and how many signals were refused. |
| Did it make money? | The result after costs, and the biggest fall along the way. |
| Can you trust it? 1 | Whether the numbers are correct. A "No" here means ignore everything else. |
| Can you trust it? 2 | Whether the result says anything about the strategy. A correct number can still prove nothing. |
| Why it passed or failed | Each check that did not pass, its value and its limit. |
| What to do next | The next step, with the command to type. |

### What the first line means

| It starts with | What it means | What to do |
|---|---|---|
| `PASSED` | Every check passed, including the fair tests. | Good evidence, not a promise. Keep testing it on new data. |
| `NOT PROVEN` | There isn't enough evidence to judge it. | Follow the next steps in the summary. |
| `FAILED` | It broke at least one rule, such as falling too far. | Treat the idea as not working. Don't adjust it until it passes. |
| `NO TRADES` | The rule never completed a trade. | Check that the data covers the times it trades. |
| `UNTRUSTED` | The numbers can't be relied on. | Fix the cause the summary names, then run it again. |

`UNTRUSTED` is usually harmless. It most often means a file changed since your last git commit, so
QTROS can't record exactly which version of the code made the result. See
[Save your work](#save-your-work).

### The mistake to avoid

It is tempting to change a number, run again, and repeat until the result looks good. That almost
always produces a rule that fits the past and fails afterwards. Decide the rule first, test it
once, and accept the answer. If you do change it, test the new version on dates you have not
looked at.

## Compare runs

```bash
qtros compare
```

This lists your saved runs and shows an example command. Runs are named by date, experiment and
eight characters of fingerprint. Type those last eight characters to compare them:

```bash
qtros compare 79a48a4b d489f900
```

Those two are examples. Use the ones from your own list. If two runs end in the same eight
characters, type the whole name.

Read the **Fairness check** under the table before the numbers. Two runs with different dates,
costs or risk limits can't be ranked against each other, and the check says so. QTROS never picks
a winner for you.

## Write your own strategy

### 1. Create the example

Pick a name in lowercase with underscores:

```bash
qtros new-strategy my_first_idea
```

It creates five files and registers the strategy in two others.

| File | What it holds |
|---|---|
| `src/qtros/alpha/strategies/my_first_idea.py` | The rule itself |
| `config/strategies/my_first_idea_v0_1.yaml` | The rule's numbers, and your reason for it |
| `config/features/my_first_idea_v1.yaml` | The indicators it reads |
| `config/backtest/my_first_idea.yaml` | Which dates, costs and risk limits to test with |
| `tests/test_my_first_idea.py` | Checks that the rule does what you meant |

The example buys after an unusually large fall and sells after an unusually large rise. It is a
working pattern to copy, **not a good strategy**. It loses most of the account on the 2023–2025
data.

### 2. Try it unchanged

First [save your work](#save-your-work), or the result will be marked untrusted. Then:

```bash
qtros validate my_first_idea
```

```bash
python -m pytest -q tests/test_my_first_idea.py
```

```bash
qtros run my_first_idea
```

This run shows 2025 results. That is fine for looking at the example, but if you plan to keep its
rule and only change the numbers, skip it and go straight to step 3.

### 3. Make it yours

Search the new files for `EDIT HERE`. In this order:

1. **Your reason.** In `config/strategies/my_first_idea_v0_1.yaml`, replace
   `mechanism_hypothesis` with why you think the idea should make money. Write it before you look
   at any result.
2. **Dates to keep unseen.** In the same file, `development_period` lists the dates you will look
   at while working. To keep 2025 for a fair test, set `end: 2025-01-01`. Then don't look at 2025
   results until you have finished. The normal run command also tests 2025, so until then, work on
   a copy of the backtest file that stops at the end of 2024:
   - Copy `config/backtest/my_first_idea.yaml` to `config/backtest/my_first_idea_dev.yaml`.
   - In the copy, set `date_range` to end on `2025-01-01` and delete the whole `validation:`
     section.
   - Run it with `qtros run my_first_idea_dev --allow-gaps`. The vendor's 2023–2024 files are
     missing 6.4% of their prices, and QTROS normally stops above 5%. `--allow-gaps` continues
     anyway. The summary will start with `UNTRUSTED` because of those gaps. That is acceptable
     while you are still working on the idea, but the result is not evidence.

   When the idea is finished, run `qtros run my_first_idea` once. The summary will still say the
   half-year windows from 2023 and 2024 are not a fresh test. What matters is that `out_of_sample`
   is not in that list.
3. **The numbers.** `entry_z`, `stop_atr` and `target_atr`, also in that file.
4. **The rule.** In the `.py` file. You need some Python for this, or ask an AI coding agent to do
   it. The agent should follow [`CLAUDE.md`](../CLAUDE.md).
5. **The tests.** When the rule or its numbers change, update the test file to match.

When you change a rule you have already tested, raise the version number in the `.py` file, the
strategy file and the backtest file, so old and new results don't get mixed up. QTROS won't save
the same test twice in one day, and it can't tell that only the `.py` file changed.

## Save your work

QTROS marks a result untrusted if files have changed since your last git commit. Before a run you
care about, save your work:

```bash
git add -A
```

```bash
git commit -m "Describe what you changed"
```

This saves on your computer only. Nothing goes on the internet until you run `git push`. Price
files and results are never included.

## If something goes wrong

1. Read the message. It should say what went wrong and what to do next.
2. Run `qtros check`. It finds most setup problems and gives the fix.
3. If you see `command not found: qtros`, run `source .venv/bin/activate` in the project folder.
