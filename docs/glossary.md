# Glossary

Plain-language meanings for the words you will meet in QTROS. Numbers such as limits are the
current settings in [`config/`](../config/).

## The basics

| Word | What it means |
|---|---|
| **Backtest** | Replaying past prices and following a fixed set of rules, to see what would have happened. It is not a forecast. |
| **Strategy** | The fixed set of rules: when to buy or sell, and when to get out. |
| **Run** | One backtest of one strategy with one set of settings. Each saved run has its own folder in `results/`. |
| **Run ID** | The name of that folder, for example `20261214-AUDJPY_ASIAN_SWEEP-d489f900`: the date, the experiment, and eight characters of its fingerprint. |
| **Config** | A settings file in `config/`. A backtest config names the strategy, dates, costs and risk limits to use. |
| **AUD/JPY** | The price of one Australian dollar in Japanese yen. |
| **Bar** | A summary of prices over a short period (here, five minutes): first, highest, lowest and last price. |
| **Long / short** | Long makes money if the price rises. Short makes money if it falls. |
| **Lot** | The standard size of a currency trade: 100,000 units of the first currency. 0.05 lots is 5,000 Australian dollars. |
| **Stop** | A price set in advance where a losing trade is closed. |
| **Target** | A price set in advance where a winning trade is closed. |
| **Pip** | The usual unit for quoting currency prices. For yen pairs it is 0.01 yen. |
| **Tick** | The smallest price step QTROS uses for yen pairs: 0.001 yen, a tenth of a pip. |

## Costs

| Word | What it means |
|---|---|
| **Spread** | The gap between the buying and selling price. You pay it on every round trip. |
| **Slippage** | Getting a slightly worse price than expected. QTROS always counts it against you. |
| **Commission** | A fee the broker charges per trade. |
| **Friction** | All three added together. |

## Reading a result

| Word | What it means |
|---|---|
| **Net result** | Money made or lost after all costs. |
| **Drawdown** | How far the account fell from its highest point. A 28% drawdown means it was once 28% below its best. The limit is 10%. |
| **Win rate** | The share of trades that made money. A high win rate can still lose money if the losses are bigger than the wins. |
| **Profit factor** | Money won divided by money lost. Below 1 is a loss. The limit is at least 1.4. |
| **Sharpe ratio** | Return compared with how bumpy the ride was. Below 0 is a loss. The limit is at least 1.3. |
| **Concentration** | How much of the profit came from a few lucky trades. If a handful made most of it, the result is fragile. |
| **Gate** | One pass/fail rule a result is scored against. |
| **Sample size** | The number of completed trades. With few trades, luck explains almost anything. The default minimum is 400. |

## What the verdicts mean

| Verdict | What it means |
|---|---|
| `PASS` | Met the limit. |
| `FAIL` | Did not meet the limit. |
| `INSUFFICIENT_SAMPLE` | Too few trades to judge. Not a pass. |
| `NOT_EVALUATED` | That check was not done in this run. Not a pass. |
| **Trusted** | The bookkeeping adds up and the code was saved in git, so the run can be repeated. It says nothing about whether the strategy is good. |
| **Reconciled** | Every yen is accounted for: the trades add up exactly to the change in the account. |
| **Watermark** | A warning stamped on a result that stops it counting as proven. |
| **Publishable** | Passed every rule that was checked, with no warnings. See also `NOT_EVALUATED`. |

## Fair testing

| Word | What it means |
|---|---|
| **In-sample** | The dates used to design or adjust a strategy. Good results here are expected and prove little. |
| **Out-of-sample** | Later dates kept aside to test it. Only a fair test if nobody looked at them first. |
| **Walk-forward** | Testing on several periods in a row, to see whether results are steady or came from one lucky stretch. |
| **Development period** | The dates a strategy was designed on, declared in its config. Testing on them gets a warning. |
| **Overfitting** | Adjusting rules until they fit the past perfectly. They usually fail on new data. |
| **Look-ahead** | Accidentally using information that was not known yet. QTROS checks for this and refuses to run if it finds it. |

## Risk and data

| Word | What it means |
|---|---|
| **Exposure cap** | The largest position allowed, currently 10 times the account. Bigger orders are refused, not shrunk. |
| **Drawdown halt** | Once the account falls by the limit, no new trades open for the rest of the run. |
| **Rejected signal** | A trade the strategy wanted but the risk rules refused. |
| **Warehouse** | The local database file that holds loaded prices. |
| **Ingest** | Loading downloaded price files into the warehouse. |
| **Coverage** | How complete the price data is. Runs stop if too much is missing. |
| **Fingerprint (hash)** | A short code worked out from the settings or data. If anything changes, so does the code. |
