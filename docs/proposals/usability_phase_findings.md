# Usability phase: what the investigations found

Written 2026-12-16 by the lead agent for the PI, before anything was changed.

**Update, 2026-12-17.** The PI approved sections 1 and 5, and both are done. The corrected-cost
result was confirmed by a real run, `20261217-AUDJPY_ASIAN_SWEEP-e6a5763f`. Section 5 turned out to
need three test changes, not two; the third is in `tests/test_plain_summary.py`. Section 2 needs no
change. Section 3 is built, with two corrections to rules 5 and "breakeven" that are written down in
ASS-012 of [`assumptions.md`](../validation/assumptions.md). Only section 4 still needs a decision.
The text below is kept as written.

## 1. Trading costs look about ten times too low

**This matters most.** It was found while checking the exposure cap.

A *pip* is the usual unit for quoting currency prices: 0.01 yen for AUD/JPY. A *tick* here is
the smallest price step, 0.001 yen, so one pip is ten ticks. The *spread* is the gap between
the buying and selling price, which a trader pays on every round trip.

| Setting in `config/` | Value now | What it means | What brokers charge |
|---|---|---|---|
| `typical_spread_ticks` (AUDJPY) | 1.8 | 0.18 pips | About 1.5 pips on average across 50+ brokers, according to [BrokerChooser](https://brokerchooser.com/broker-reviews/activtrades-review/audjpy-spread). Low-spread accounts quote less but add a commission. |
| `commission_per_lot` | 6 | 6 **yen** per lot, because the account is in yen | Where charged, a few US dollars per lot, which is hundreds of yen |

The likely cause is a units mix-up: 1.8 was probably meant as pips, and 6 as dollars. That is
an inference. The values came from the ARCH-002 design document, which does not say.
`CADJPY.yaml` has the same pattern (2.2 and 6).

The same Asian-session run, with the cost settings as the only difference (scratch copy,
nothing saved):

| Costs | Net result | Biggest fall | Sharpe |
|---|---|---|---|
| As configured (0.18 pips, 6 yen) | -18.1% | 28.1% | -0.62 |
| 1.5 pips, no commission | -29.9% | 37.2% | -1.11 |

So existing results are too optimistic. The verdict does not change (both FAIL), but any
strategy that looked slightly profitable under today's settings could really be a loser.

**Recommendation:** set the AUD/JPY spread to a figure from a broker you would really use. Until
you choose one, 15 ticks with no commission is a reasonable stand-in. This changes run
fingerprints, so old and new runs are not comparable. Fix CAD/JPY before it is ever used.

## 2. Why two-thirds of the Asian-session signals are refused

**Not a bug. It is a sizing problem, and the cap is behaving correctly.**

In run `20261214-AUDJPY_ASIAN_SWEEP-79a48a4b`, 427 of 639 signals were refused, all with
`EXCEEDS_NOTIONAL_CAP`. I re-derived every refusal from the saved data. In all 427 the sum was
right, nothing else was open, and the position was sized to risk about 1% of the account, as
configured.

The reason is the stop distance. Risking 1% with a very close stop needs a very large
position. For the refused signals the middle stop distance was 4.7 pips, about 0.05% of the
price, which needs a position 20 times the size of the account. The cap is 10 times.

| Cap | How many of the 427 would fit |
|---|---|
| 10x (now) | 0 |
| 15x | 107 |
| 20x | 212 |
| 30x | 371 |

These counts ignore knock-on effects: accepting one trade changes the account and later trades.

Two consequences:

- The results describe only the signals with wider stops, not the whole idea.
- A refused signal still uses up that session's one attempt in that direction.

With a realistic 1.5 pip spread, a 4.7 pip stop gives up about a third of the planned risk to
the spread. Those trades are poor candidates at any cap.

**Recommendation:** keep the 10x cap. Raising it after seeing these results would be fitting the
rules to the data. If the idea is pursued, a new strategy version could state a minimum stop
distance as part of its rules, to be tested on data nobody has looked at.

## 3. "Take half off, move stop to breakeven"

The original script closed half the position once it was ahead by the amount it had risked
(called *1R*), then moved the stop to the entry price. The engine allows one stop and one
target, so the port leaves this out.

**How it would work**

1. The strategy attaches a first target to its entry: price, share to close, and whether to
   move the stop.
2. Each bar, the engine checks the original stop and the first target. If both were touched,
   the stop wins, as today.
3. If only the first target was touched, half is closed there, rounded down to the lot step.
   The rest keeps the final target, and its stop moves to the average entry price.
4. If the same bar also traded back through the entry price, the rest is assumed to have been
   stopped there. Bar data cannot show the order, so this takes the worse case, matching the
   existing rule.
5. If that bar also reached the final target, the final target does not count until a later bar.
6. If half is too small to trade, nothing is closed but the stop still moves.
7. "Breakeven" means the entry price. Costs still make such an exit a small loss.

It stays one trade in every statistic. The ledger and broker already support partial exits,
and existing regression tests cover them.

**What would change:** `domain/orders.py` (protected; diff below), the protective-exit step in
`engine/backtester.py` (the seven-step order stays the same), the sweep strategy as a new version
1.1.0 with 1.0.0 kept, and new tests. `portfolio.py`, `broker.py` and `execution.py` would not change.

I applied this diff to a scratch copy and all seven checks passed there (454 tests). The engine
part has not been written.

```diff
diff --git a/src/qtros/domain/orders.py b/src/qtros/domain/orders.py
index 9b3d7af..47f35e8 100644
--- a/src/qtros/domain/orders.py
+++ b/src/qtros/domain/orders.py
@@ -60,6 +60,34 @@ can quietly ignore is not a control.
 """
 
 
+@dataclass(frozen=True, slots=True)
+class ScaleOut:
+    """A resting instruction to take part of a position off at a first target.
+
+    Attributes:
+        trigger_price: Price at which the partial exit fires.
+        exit_fraction: Share of the entry quantity to close there, strictly between 0 and 1.
+            The engine rounds the resulting quantity down to the lot grid.
+        stop_to_breakeven: Whether the stop on the remainder moves to the average entry
+            price once the partial exit has filled.
+    """
+
+    trigger_price: Decimal
+    exit_fraction: Decimal
+    stop_to_breakeven: bool = True
+
+    def __post_init__(self) -> None:
+        """Reject a level or fraction that cannot describe a partial exit.
+
+        Raises:
+            ValueError: If the price is not positive or the fraction is outside (0, 1).
+        """
+        if self.trigger_price <= Decimal("0"):
+            raise ValueError("ScaleOut trigger_price must be positive")
+        if not Decimal("0") < self.exit_fraction < Decimal("1"):
+            raise ValueError("ScaleOut exit_fraction must be between 0 and 1, exclusive")
+
+
 @dataclass(frozen=True, slots=True)
 class TradeIntent:
     """A strategy's request to trade. Inert until the risk engine approves it.
@@ -78,6 +106,7 @@ class TradeIntent:
         limit_price: Limit price for non-market orders.
         stop_loss: Protective stop level.
         take_profit: Protective target level.
+        scale_out: Optional first target that closes part of the position. Entries only.
         exit_reason: Reason recorded on the resulting fill, for exits.
         mechanism_tag: Which repeatable market condition this trade claims to exploit.
             Required by Directive 5, and required to be non-empty: a trade whose author
@@ -96,17 +125,20 @@ class TradeIntent:
     limit_price: Decimal | None = None
     stop_loss: Decimal | None = None
     take_profit: Decimal | None = None
+    scale_out: ScaleOut | None = None
     exit_reason: ExitReason | None = None
     mechanism_tag: str = ""
     rationale: Mapping[str, float] = field(default_factory=dict)
 
     def __post_init__(self) -> None:
-        """Reject an entry intent with no stated mechanism.
+        """Reject an unexplained entry, or a scale-out on an exit.
 
         Raises:
-            ValueError: If an entry declares no mechanism tag. Exits are exempt: their
-                mechanism is the entry's.
+            ValueError: If an entry declares no mechanism tag (exits are exempt: their
+                mechanism is the entry's), or an exit carries a ``scale_out``.
         """
+        if self.is_exit and self.scale_out is not None:
+            raise ValueError(f"Exit intent {self.intent_id} cannot carry a scale_out")
         if not self.is_exit and not self.mechanism_tag.strip():
             raise ValueError(
                 f"Entry intent {self.intent_id} declares no mechanism_tag; Directive 5 "
```

**Recommendation:** approve it, but after the cost fix. It makes the port faithful to the
original idea; it is not expected to rescue it.

**Decisions needed:** the diff above, and rule 4 (assume the worse case).

## 4. Older AUD/JPY history

**It exists.** Checked on 2026-12-16 by reading pages only. Nothing was downloaded.

| | HistData.com (current source) | Dukascopy |
|---|---|---|
| AUD/JPY one-minute bars | Yes. [Listed for every year](https://www.histdata.com/download-free-forex-historical-data/?/ascii/1-minute-bar-quotes/audjpy) from 2002 to 2025 | Not confirmed |
| Size | Not shown on the site. Your three files are 19-22 MB each unzipped, so 2010-2022 is roughly 270 MB (my estimate) | Not found |
| Volume | The [FAQ](https://www.histdata.com/f-a-q/) contradicts itself; your files have none | Its guide lists volume |
| Terms | Free, "at your own will and risk". I found no licence page and nothing on automated downloads or sharing | [Website terms](https://www.dukascopy.com/swiss/english/legal-pages/terms-of-use/): personal, non-commercial use; automated tools and building a database are barred. Whether they cover the data export is unclear |

- The FAQ says timestamps ignore daylight saving. This project found the 2023-2025 files do
  follow it. Older files must be checked year by year before use.
- Once anyone looks at results on these years, they stop being a fresh test. Save them for a
  strategy whose rules are already fixed.

**Recommendation:** download HistData 2010-2022 by hand from the site, after the cost fix, and
keep 2018-2022 unopened for a final test. Do not build on Dukascopy until its terms are clear.

## 5. The "publishable" rule needs one more approval

You approved requiring both fair-testing checks, with one test change in
`tests/test_analytics.py`. A second test asserts the same old behaviour:
`tests/test_validation_scoring.py::TestGatesWithValidation::test_without_validation_is_unchanged`.
Your approval said to change no other test, so nothing was changed.

The proposed change to the second test is one line:

```diff
-        assert old_way.overall is GateVerdict.PASS and old_way.publishable
+        assert old_way.overall is GateVerdict.PASS and not old_way.publishable
```

**Recommendation:** approve it. The two tests can only change together.
