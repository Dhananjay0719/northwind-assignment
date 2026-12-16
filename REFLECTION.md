# Reflection

## With three months instead of twelve hours

- **Build the advisors, behind the override file.** The mapping and format advisor first:
  new accounts and new export layouts are where real customers will break the pipeline. Then
  the journal reviewer. Each would have an evaluation set built from cases like this
  bundle's traps, and a measured false-positive rate before it reaches a reviewer.
- **Configuration instead of constants.** Translation rate types per currency, intercompany
  account types, sub-ledger account maps and ERP numbering rules would live in validated
  configuration, so adding an entity is a data change, not a code change.
- **A review workflow, not a text file.** `overrides.toml` proves the idea. The product needs
  a queue where reviewers see the evidence, approve with their identity, and where approvals
  expire when the input changes.
- **Accounting coverage.** Step acquisitions, disposals, dividends, hyperinflation, deferred
  tax on fair-value adjustments, and a cash flow statement. `group_coa.csv` already carries
  cash-flow categories, which I did not use.
- **A generic second engine.** The independent recomputation is written per entity. I would
  replace it with a separate, simpler engine (or property-based tests) that holds for any
  group structure.

## Where it would break at scale

- **Quadratic lookups.** `_gbp` and `_balance` scan every posting for each account. That is
  fine for 134 postings and slow for millions. It needs indexed aggregation, or the work moved
  into a database.
- **Hand-written assumptions about structure.** Exactly one in-year acquisition; every other
  subsidiary held before the year; one ownership layer under the parent. Dozens of entities
  bring chains of ownership, part-year disposals and minority stakes of minority stakes.
- **The independent check.** Written per entity, so it grows by hand with every entity, and
  it is the part I trust most.
- **Intercompany matching by exact document reference.** Real data has partial payments,
  credit notes, references formatted differently on each side, and many-to-many matches.
- **Human review volume.** With thousands of accounts, a reviewer cannot read every flag.
  Ranking flags by amount and risk becomes necessary, and that ranking is a place an LLM
  could help.
- **Rate lookup.** One cross-currency hop, of the same rate type. Fine for three currencies;
  dozens need a proper rate graph with explicit rules on which paths are allowed.

## What I think is underestimated

**The decisions are harder to keep correct than the numbers.** Every figure here can be
recomputed and checked. The judgments cannot. Whether JE-018 double counts, whether 2310 is
deferred income, whether the opening equity on file is right: these are recorded once and
then silently assumed for as long as nobody revisits them. The danger is less a wrong
number today than a decision that was right in December and wrong in March after the input
changed underneath it. That is why every override here states what the input said when it
was made, and stops applying when the input stops saying it. In a product, managing the
lifecycle of human decisions (who made them, on what evidence, when they expire) is as much
the core problem as the consolidation arithmetic.
