# Northwind Group consolidation (FY2024)

Bundle ID: **NWG-D0BC**

Consolidates Northwind Inc. (US, USD), Northwind UK Ltd (GBP, 100%) and Northwind India
Pvt Ltd (INR, 80%, acquired 1 July 2024) into group statements in GBP for the year ended
31 December 2024. Every figure traces back to a row in `data/`.

## Run it

Requires **Python 3.11 or later**. No packages to install: standard library only.
`run.py` checks the version first and, on an older Python, stops with a plain message such
as "Needs Python 3.11 or later, you're on 3.9." (exit code 4). On macOS, `/usr/bin/python3`
is often 3.9; use a newer `python3` (e.g. from python.org or Homebrew). Check with
`python3 --version`.

```bash
python3 run.py
```

This writes everything to `output/`. Each run first removes the previous run's outputs, so
nothing stale can be mistaken for a current result. Exit codes:

| Code | Meaning |
|---|---|
| 0 | Outputs written; all integrity checks and independent recomputations passed |
| 1 | A validation check failed: **no statements are written** (fail closed). Only `issues.json`, `validation_report.json` and the control figures (all `null`, with the reason) |
| 2 | Halted on a problem that needs a human; `issues.json` says what, control figures are `null` with the reason |
| 3 | Unexpected error (a defect, or an input nobody anticipated). Fails closed the same way; the traceback is printed |
| 4 | Python older than 3.11: nothing is run or written |

Options: `--data DIR` (default `data/`), `--overrides FILE` (default `overrides.toml`),
`--out DIR` (default `output/`).

Run the tests:

```bash
python3 -m unittest discover -s tests -v
```

## Outputs

| File | Contents |
|---|---|
| `consolidated_tb.csv` | Consolidated trial balance in GBP; each balance lists its source rows |
| `consolidated_tb_detail.csv` | Every posting behind every balance: entity, step, amount in functional currency, rate and its source, GBP amount, source rows |
| `balance_sheet.json`, `profit_and_loss.json`, `changes_in_equity.json` | Group statements, including NCI and the translation reserve |
| `eliminations.csv` | Every elimination entry, line by line, with the source rows it eliminates |
| `issues.json` | Every problem found: file, line, amount, and what the system did (blocked, assumed, flagged) |
| `control_figures_db.json` | The 12 control figures |
| `journals.csv` | Every manual journal with its decision (posted, rejected, held) and the reason |
| `validation_report.json` | Integrity checks and the independent recomputation of the key figures |

## Changing a decision

Judgment calls live in `overrides.toml`, not in code: the UK deferred-income mapping and
the two India journals held for review. Each entry has a reason, an approver, and what the
input said when the decision was made. Edit it and rerun. If the input has changed since,
the override is reported as stale and not applied.

## Layout

```
run.py                 one command: consolidate, validate, write outputs
overrides.toml         human decisions, with reasons
consol/adapters.py     one reader per ERP export format (NetSuite, Sage 50, Tally)
consol/mapping.py      local -> group accounts, with checks for wrong mappings
consol/journals.py     manual journal validation
consol/fx.py           exchange rates (given, or derived as policy 2 allows; never substituted)
consol/intercompany.py intercompany document matching
consol/entities.py     entity data and the acquisition note
consol/pipeline.py     the consolidation, step by step
consol/statements.py   statements and rounding
consol/validation.py   integrity checks and independent recomputation
tests/                 unit and end-to-end tests on the real bundle
data/                  the input bundle, unchanged
```

See `ARCHITECTURE.md`, `DECISIONS.md`, `VALIDATION.md` and `REFLECTION.md` for the design,
the choices made, how the outputs were checked, and what I would do next.
AI session transcripts are in `transcripts/`.
