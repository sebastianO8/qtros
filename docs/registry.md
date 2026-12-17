# Strategy Registry

Derived index rebuilt from `results/*/manifest.json` and `performance.json` (ARCH-002 §6.2).
Do not edit by hand: decisions and mechanism notes live in `config/registry/decisions.yaml`.

| Run | Experiment | Strategy | Trades | Sharpe | PF | Max DD % | Net PnL | Result | Outlier Check | Trusted | Decision | OOS Decay % | WFO PF |
|---|---|---|---:|---:|---:|---:|---:|---|---|---|---|---:|---:|
| `20261217-AUDJPY_ASIAN_SWEEP-dcb94a94` | AUDJPY_ASIAN_SWEEP | audjpy_asian_sweep 1.0.0 | 437 | -1.095335 | 0.771135 | 51.238579 | -49989.00 | FAIL | ok | yes | - | n/a (FAIL) | 0.780295 (FAIL) |
| `20261217-AUDJPY_ASIAN_SWEEP-9aec1403` | AUDJPY_ASIAN_SWEEP | audjpy_asian_sweep 1.1.0 | 217 | -1.830213 | 0.597640 | 39.935163 | -37504.00 | FAIL | ok | yes ! | - | n/a (INSUFFICIENT_SAMPLE) | 0.598770 (INSUFFICIENT_SAMPLE) |
| `20261217-AUDJPY_ASIAN_SWEEP-4d4e2b76` | AUDJPY_ASIAN_SWEEP | audjpy_asian_sweep 1.0.0 | 21 | -0.604923 | 0.692084 | 10.380120 | -5080.00 | FAIL | CONCENTRATED (needs mechanism_note) | yes ! | - | n/a | n/a |
| `20261217-AUDJPY_ASIAN_SWEEP-e6a5763f` | AUDJPY_ASIAN_SWEEP | audjpy_asian_sweep 1.0.0 | 212 | -1.107763 | 0.745561 | 37.176388 | -29862.00 | FAIL | ok | yes ! | - | n/a (INSUFFICIENT_SAMPLE) | 0.755720 (INSUFFICIENT_SAMPLE) |
| `20261214-AUDJPY_ASIAN_SWEEP-d489f900` | AUDJPY_ASIAN_SWEEP | audjpy_asian_sweep 1.0.0 | 212 | -0.616957 | 0.847392 | 28.094712 | -18146.10 | FAIL | ok | yes ! | - | n/a (INSUFFICIENT_SAMPLE) | 0.866048 (INSUFFICIENT_SAMPLE) |
| `20261214-AUDJPY_ASIAN_SWEEP-79a48a4b` | AUDJPY_ASIAN_SWEEP | audjpy_asian_sweep 1.0.0 | 212 | -0.616957 | 0.847392 | 28.094712 | -18146.10 | FAIL | ok | yes | - | n/a | n/a |
| `20261214-AUDJPY_ASIAN_SWEEP-42af60d1` | AUDJPY_ASIAN_SWEEP | audjpy_asian_sweep 1.0.0 | 22 | -0.563306 | 0.713958 | 10.373225 | -4794.46 | FAIL | CONCENTRATED (needs mechanism_note) | yes ! | - | n/a | n/a |
| `20261012-AUDJPY_ASIAN_SWEEP-42af60d1` | AUDJPY_ASIAN_SWEEP | audjpy_asian_sweep 1.0.0 | 22 | -0.563306 | 0.713958 | 10.373225 | -4794.46 | FAIL | CONCENTRATED (needs mechanism_note) | yes ! | - | n/a | n/a |
| `20261012-AUDJPY_VWAP_PULLBACK-d06f887b` | AUDJPY_VWAP_PULLBACK | vwap_pullback 1.0.0 | 0 | n/a | n/a | 0.000000 | 0 | INSUFFICIENT_SAMPLE | n/a | yes ! | - | n/a | n/a |
