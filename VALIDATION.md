# How I know the outputs are correct

Four kinds of evidence, from strongest to weakest: figures recomputed independently, coded
checks that run before any output is written, tests that change an input and check the
response, and hand checks I did before any code existed. Then the things my AI tool got
wrong, and the commits that fixed them.

## 1. Figures recomputed independently

### a. A second calculation path in the code

`consol/validation.py` recomputes the key figures straight from the raw files with plain
arithmetic and closed-form formulas. It shares no translation or elimination code with the
pipeline. It takes only two *decisions* from the pipeline: which journals posted, and the
final mapping. Results go to `output/validation_report.json`; any difference over half a
penny fails the run closed.

| Figure | Pipeline (GBP) | Independent formula | Difference |
|---|---|---|---|
| group_revenue | 28,301,607.81 | US 4100 ÷ FY avg + UK sales + India Jul–Dec ÷ H2 avg | < 10⁻⁹ |
| group_profit | 2,814,702.81 | Sum of entity profits in GBP; intercompany elimination is profit-neutral | < 10⁻⁹ |
| profit_owners / profit_nci | 2,744,660.38 / 70,042.43 | NCI = 20% × India H2 profit ÷ H2 avg | < 10⁻⁹ |
| nci_closing | 1,334,335.55 | 20% × (INR 678m + H2 profit) ÷ closing | < 10⁻⁹ |
| goodwill_closing | 1,375,815.07 | (690m − 80% × 678m) ÷ closing | < 10⁻⁹ |
| translation_reserve_movement | 43,881.36 | Σ net investment × (1/closing − 1/historical) + profit × (1/closing − 1/average) + goodwill retranslation − investment retranslation | < 10⁻⁹ |
| total_equity | 18,389,975.22 | Opening equity rebuilt from entity TBs + profit + translation + NCI | < 10⁻⁹ |
| total_assets | 28,596,245.74 | Total equity + liabilities recomputed per entity | < 10⁻⁹ |
| Intercompany: in transit / retranslation / P&L FX | 8,108.54 / 11,957.88 / 1,966.21 | 10,160 ÷ closing; 629,840 ÷ closing − 490,707.72; 640,000 ÷ avg − UK expense | < 10⁻⁹ |
| Opening equity vs `prior_year_group.csv` | — | Rebuilt 14,267,097.926 vs file 14,267,097.93 | 0.0038 (file rounding) |

### b. A third, separate calculation: my own sketch

Before this repository existed, I computed reference figures in a quick sketch of my own.
The sketch script is not part of this repository and was not recreated after the fact. The
figures are on record as I brought them into the session, before any pipeline code was written:
`transcripts/2026-12-16-claude-code-session.txt`, lines 238–306. Two judgment calls differ: the sketch posted JE-018 and JE-020, and the pipeline holds them
(`DECISIONS.md` 3). Every difference between the two is exactly the effect of those two
journals (INR 4.95m of expense: 2.7m interest + 2.25m depreciation):

| Figure | Sketch | Pipeline | Difference | Effect of holding INR 4.95m |
|---|---|---|---|---|
| group_revenue | 28,301,607.81 | 28,301,607.81 | 0.00 | none (expense journals) |
| goodwill_closing | 1,375,815.07 | 1,375,815.07 | 0.00 | none |
| group_profit | 2,768,780.95 | 2,814,702.81 | 45,921.86 | 4.95m ÷ H2 avg = 45,921.86 |
| profit_nci | 60,858.06 | 70,042.43 | 9,184.37 | 20% of that = 9,184.37 |
| nci_closing | 1,325,107.53 | 1,334,335.55 | 9,228.02 | 20% × 4.95m ÷ closing = 9,228.03 (rounding) |
| translation_reserve_movement | 43,706.74 | 43,881.36 | 174.62 | 80% × 4.95m × (1/closing − 1/H2 avg) = 174.62 |
| total_equity | 18,343,835.08 | 18,389,975.22 | 46,140.14 | 4.95m ÷ closing = 46,140.14 |
| total_assets | 28,575,272.95 | 28,596,245.74 | 20,972.79 | JE-020's 2.25m credit to accumulated depreciation ÷ closing = 20,972.79 |

### c. Hand checks before any code

Done before any pipeline code was written. They are recorded in
`transcripts/2026-12-16-claude-code-session.txt`: in the first analysis of the data, and in
the checks I brought into the session (from line 238).

- All three trial balances balance. India's monthly P&L adds up to its trial balance line by
  line.
- The US investment in India, USD 8,274,373.43, equals INR 690m at the 1 July spot (83.39).
- Opening group equity rebuilt from the entity trial balances: GBP 14,267,097.93, matching
  `prior_year_group.csv` to the penny.
- India April–June profit from the monthly file is INR 18,000,000, matching the acquisition
  note.
- The intercompany file agrees with both trial balances: US receivable and income USD 640,000;
  UK payable and expense GBP 490,707.72, which is the sum of the UK's four bookings.

## 2. Checks coded into every run

**Stage guards** (27 places that halt the run, exit 2): unknown export header; a trial balance that
does not balance; a group account not in the chart of accounts; an unmapped trial-balance
row; a rate convention that contradicts its columns; conflicting rates; an unknown
intercompany type or issuer; an intercompany file that disagrees with either trial balance;
acquisition facts that disagree between the note, `entities.csv` and the ledgers; the
parent's recorded investment differing from the consideration by more than a cent; a
"rounding" line over a penny; India's monthly file not adding up to its trial balance; opening equity not
tying to `prior_year_group.csv`; any elimination entry that does not balance; a rate the
statements need that is missing. Any other unexpected error (a corrupt file, a defect) also
fails closed, with exit 3. A Python older than 3.11 stops before anything runs, with a plain
message (exit 4).

**Integrity checks on the result** (17, in `validation_report.json`):
- the consolidated trial balance sums to zero;
- the balance sheet balances;
- accounts 1250, 2150, 4200, 6300, 1600 and 1610 are zero after elimination;
- every column of the changes in equity moves from opening to closing with nothing
  unexplained;
- each of the four elimination entries balances;
- every posting has at least one source row.

**Independent recomputation** (13 figures, section 1a).

**If any check fails**, no statements are written. The run writes only the issues, the
validation report, and control figures that are `null` with the reason, and exits 1. A test
confirms this by moving one independent figure by a penny.

## 3. Tests that change an input

36 tests (`python3 -m unittest discover -s tests`) run on the real bundle. Those that change
an input and assert what should happen:

| Change | Expected and observed |
|---|---|
| Remove the 2310 mapping override | Revenue rises by exactly GBP 180,000.00; issue `MAPPING_SUSPECT` raised |
| Remove the JE-018/JE-020 overrides | Both post |
| Strip every memo from the journals | No journal decision changes (the injected memo has no effect) |
| Add a GBP/SGD closing rate | `sgd_bank_gbp` becomes 40,000 ÷ rate; missing-rate issue disappears; the 1.7384 booked-rate flag stays; independent check still agrees |
| Consideration 700m in the note only | Halts (exit 2), naming `tb_us.csv:L10` and `acquisition_note.md:L5` and the USD difference |
| Consideration 700m in the note and the US books together | Passes; goodwill becomes INR 157.6m at closing, which proves the independent check reads the note |
| `intercompany.csv`: INV-US-2291 as USD 12,000 | Halts (exit 2), naming `tb_us.csv` accounts 1250 and 4200, both totals, the documents and the USD 1,840 difference; the UK is not blamed |
| Python 3.9 | Exit 4: "Needs Python 3.11 or later, you're on 3.9." Nothing written |
| Delete the GBP/USD closing rate | Run halts (exit 2); every control figure `null` with the reason |
| An override whose expected input no longer matches | Not applied; reported as stale |
| An India trial balance with no mapping | Halts |
| Rename a column in `tb_uk.csv` | Halts (exit 2): "missing columns"; control figures `null` |
| Truncate `adjustments.json` | Fails closed (exit 3); control figures `null` |
| A validation figure off by GBP 0.01 | Exit 1; statements from the previous run deleted |

### Testing pass with written predictions

Before the final commits I ran a full pass from a fresh clone: three runs (Python 3.13 twice,
3.15 once) byte-identical to the committed outputs, all tests on 3.13 and 3.15, and nine
changed-input scenarios. For each scenario I wrote down the predicted result before running it.

| Scenario | Prediction | Observed |
|---|---|---|
| S1 remove the 2310 override | Revenue, profit, owners' profit, equity +180,000.00 | Exactly so |
| S2 remove the JE-018/020 overrides | Reproduces the earlier sketch (section 1b) | To the penny |
| S3 add GBP/SGD closing 1.7000 | `sgd_bank_gbp` 23,529.41; profit, equity, assets +519.41 | As predicted; profit and equity show +519.42 from rounding each figure separately (exact 519.4118) |
| S4 delete GBP/USD closing | Halt, all 12 keys null | Exactly so |
| S5 India ownership 70% | Halt: entities.csv vs note | Exactly so |
| S6 consideration 700m (note only) | *First pass:* should halt; suspected silent "rounding" | *First pass:* INR 10m went into the reserve as rounding; failed closed only via a hard-coded check. Fixed; now halts as predicted |
| S7 add a UK accrual journal | Profit, equity −1,000.00; journals 14/2/5 | Exactly so |
| S8 rename a UK column | Halt: missing columns | Exactly so |
| S9 IC file vs US ledger | *First pass:* suspected failure on a downstream symptom | *First pass:* failed on "2150 not zero" and total assets. Fixed; now halts naming the real conflict |

Plus unit tests for each adapter's quirks (leading zeros, the two cost-centre rows for UK
7000, foreign-currency columns), the rate rules (product of same-type rates; no
substitution), the mapping checks (no false positives on India), and the journal decisions.

## 4. What my AI tool got wrong

Claude Code wrote most of the code under my direction. These are its mistakes, how each was
caught, and the commit that fixed it.

1. **Wrong sign in the independent translation reserve formula.** Caught because the two
   calculation paths disagreed by GBP 0.0062. The US recorded the INR consideration in USD
   rounded to cents, and the formula added that rounding where it should have subtracted it.
   The pipeline was right. A further 0.0038 came from comparing against the rounded
   `prior_year_group.csv` instead of the rebuilt opening equity. Fixed in **`b440964`**
   before the check was first committed; the commit message records it.
2. **A missing rate crashed the run instead of halting it.** Deleting the GBP/USD closing
   rate raised an unhandled exception in the in-transit booking, with a traceback and no
   output. Committed in `203ac06`. Caught by the end-to-end test that deletes the rate.
   Fixed in **`d463df3`**: a missing rate is now a clean halt with `null` figures.
3. **The independent check hard-coded one foreign-currency balance.** It retranslated only
   the UK's USD payable, so when a GBP/SGD closing rate was added it disagreed with the
   pipeline on four figures. Committed in `b440964`. Caught by the test that adds the rate.
   Fixed in **`d463df3`**: it now retranslates every foreign balance that has a closing rate.
4. **Statements written after a failed check.** The first `run.py` wrote every output even
   when validation failed, and only changed the exit code. That breaks the fail-closed
   design, and a failed run could also leave an older balance sheet in `output/`. Committed
   in `d463df3`. Caught when I compared the code with my architecture. Fixed in
   **`2269717`**.
5. **A changed export header crashed instead of halting.** `AdapterError` was not a halt,
   and `run.py` did not catch it, so renaming one column gave a traceback and no
   `issues.json`, although the architecture says a header mismatch halts. Committed in
   `9ed74ba`. Caught when checking the claims in `ARCHITECTURE.md` against the code. Fixed
   in **`1df0cb2`**, which also makes any other unexpected error fail closed (exit 3).
6. **A wrong figure in a written reason.** The JE-018 hold reason in `overrides.toml` said
   India's October–December finance costs were INR 3.264m; `in_pl_monthly.csv` gives 3.328m
   (1.088m + 1.088m + 1.152m). The decision is unaffected; the evidence quoted for it was
   wrong, and it flowed into `issues.json` and `journals.csv`. Committed in `b2faaee`.
   Caught in my review of the drafts. Fixed in **`3b192da`**.
7. **A consideration mismatch could reach the translation reserve as "rounding" (scenario
   S6).** The elimination's rounding line had no limit, so an INR 10m disagreement between the
   note and the US books was posted to the reserve. The run failed closed only because the
   independent check hard-coded 690m, 80% and 678m instead of reading the note, so it was
   not independent on those inputs. Committed in `203ac06` and `b440964`. Caught by the
   testing pass. Fixed in **`5eee5fc`**: the run halts on a mismatch over a cent, the rounding
   line may not exceed a penny, and the check reads the note.
8. **An intercompany file vs ledger conflict was only flagged (scenario S9).** The run then
   failed validation on symptoms (account 2150, total assets) instead of the cause.
   Committed in `203ac06`. Caught by the testing pass. Fixed in **`0f93570`**: halt, naming
   the conflict.
9. **An old Python gave an unhelpful error.** On Python 3.9 (the macOS default) the run
   died with `No module named 'tomllib'`. Committed in `b2faaee`. Caught by running the
   clone on every Python on the machine. Fixed in **`480e7a8`**.
10. **The booked-rate flag only ran when the closing rate was missing (scenario S3).**
    Adding a closing rate made the unexplained 1.7384 booking disappear from the issues.
    Committed in `203ac06`. Fixed in **`f863af7`**.
11. **Full-precision numbers in output text.** Three places printed amounts like
    `502665.6025538707…`: issue amounts (fixed in `d463df3`), the retranslation posting note
    (`68ee720`) and an issue description (**`19faa73`**). Separately, two sentences in the
    control figures hard-coded figures that would have gone stale if an input changed
    (fixed in `cfcbd6c`).
12. Caught in review before the first commit, so there is no separate fix commit:
   - the 7300 line of the intercompany income/expense elimination had the wrong sign, so the
     entry would not have balanced;
   - a sub-penny rounding difference was being absorbed silently into the translation
     reserve instead of shown as its own line;
   - the intercompany balance check flagged precision noise of 10⁻³⁴ as a difference.
13. **Analysis.** In its first review of the data it missed that JE-009 reverses more than
   the UK accrual balance holds, and that JE-016 would break India's agreement with its
   payables sub-ledger. I caught both.

## 5. Limits of this validation

- **Shared decisions.** Both calculation paths take the same journal decisions and the same
  mapping. The checks prove the arithmetic given those decisions. They do not prove the
  decisions; `DECISIONS.md` and `issues.json` set those out for review.
- **Same author.** I wrote, or directed, both paths, so a misreading of a policy could appear
  in both. My separate sketch and the hand checks reduce that risk; they do not remove it.
- **The SGD balance.** Totals include it at the UK ledger amount (`issues.json`, `FX_RATE_MISSING`),
  because the closing rate needed to correct it is not in the inputs.
