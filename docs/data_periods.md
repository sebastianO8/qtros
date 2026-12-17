# Which price data may be used for what

AUD/JPY one-minute files from HistData.com. The files stay on the owner's computer and are never
committed. The 2010-2022 files were downloaded on 2026-12-17 with the owner's approval.

| Years | Use | Where |
|---|---|---|
| 2010, 2011, 2013-2017 | Building and testing new ideas | Loaded in the warehouse |
| 2012 | Not used: the vendor's file holds only October | `data_lake/downloads/` |
| **2018-2022** | **Sealed. One final test of a finished strategy** | `data_lake/sealed/`, still zipped |
| 2023-2025 | Already used to design the Asian-session strategy | Loaded in the warehouse |

## The sealed years

- Do not unzip, chart, load or summarise them. Only their file sizes, checksums and a zip integrity
  test have been looked at.
- They are opened once, when the owner decides that a strategy's rules are final. After anyone
  has seen a result on them, they cannot be a fair test again.
- The checksums below show whether a sealed file has been changed. They cannot show whether it
  has been read.

A result on 2010-2017 is a fair test only for a strategy that was not designed on those years.
Put the years you look at in the strategy's `development_period`.

Tests run on these years so far: `audjpy_asian_sweep` 1.0.0 on 2013-2017, once, on 2026-12-17. It
failed (-50.0%, 437 trades). A new version shaped by that result was designed on those years.

## What was checked

Checked on 2010-2017 only, year by year:

- **Clock:** New York time with daylight saving, the same as 2023-2025. US jobs reports (08:30 New York)
  show up at 08:30 in both summer and winter in all seven years. This contradicts the vendor's FAQ.
- **Prices:** no impossible bars, no repeated rows, nothing out of order. The exception is 2012, which is
  incomplete and out of order.
- **Volume:** zero on every row, meaning not provided.
- **2023-2025:** every stored bar is unchanged, and the 2023-2025 test gives the same result as before.

| Year | Five-minute prices missing |
|---|---|
| 2010 | 0.05% |
| 2011 | 0.03% |
| 2013 | 0.64% |
| 2014 | 0.45% |
| 2015 | 0.05% |
| 2016 | 0.26% |
| 2017 | 0.00% |
| 2023 | 12.61% |
| 2024 | 0.25% |
| 2025 | 0.12% |

The limit is 5% over a whole test. 2023 is far worse than any other loaded year. Christmas and New Year's
Day are listed as holidays only for 2023-2025, so in earlier years they count as missing prices. The
effect is small and is included above.

## Checksums of the downloaded zip files (SHA-256)

| Year | SHA-256 |
|---|---|
| 2010 | `033356c3944cac2e6fb6a137398f1b7cfdfd6965ee86e81e6732a15a8d03adb6` |
| 2011 | `16eb0e5b416d43c991c24fd2a7a187e25085128efde7050e3f5becb1f23a7a32` |
| 2012 | `035a3fcedcc0d5669d260e0ee2d3d94c08b96d6d7e942cd2859f83f5a1c50c57` |
| 2013 | `5074302bef5b7d7416dfc326261ac9faf986d0717b1ae24ca904d1c38a37dd6c` |
| 2014 | `7178a52166f90906e544d20041ed737dd480a72cd3145fac884bd0295a8774f9` |
| 2015 | `4514fd4e36f66e87b4d25f621ed26ce49995aa6b75d5e46b00b3ab493fe71cda` |
| 2016 | `da80d1a473f185bc252ddaca7f158e8af9d9d5b0559944b389473c1689921d22` |
| 2017 | `a3cadd3079c8edb85c1967fa160e591b8cb44d629a9b7ceb80af21f485babfcf` |
| 2018 | `6f16fdf2e93d20dd27c3f5340b66f8ae33c900a7c4fabbc562f2de884d267de0` |
| 2019 | `c2280e2491748b473b43bb6b3b72bf5881a925f063eae524dd1473f06437645b` |
| 2020 | `dd84ab792cd9007557bca3179101ea70d33ee4009593a90992924289f4c113fb` |
| 2021 | `5a1e8130faffd4b312ae556a247bb82b3d5a81aa6075fdc3c4fa93d1d94c062c` |
| 2022 | `0eae48faf6a87365e7ad54d5de299032be36ecc230c2596c4877da27b7fb4f8c` |
