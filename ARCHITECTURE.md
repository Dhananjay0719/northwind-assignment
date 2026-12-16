# Architecture: Northwind Group consolidation

Bundle NWG-D0BC · Dhananjay Badoni

## 1. The problem, split by how reliable each part must be

Consolidation is not one problem. It is a dozen sub-problems with very different reliability
needs, and the architecture follows from treating them differently.

| Sub-problem | What failure costs | Nature | Owner |
|---|---|---|---|
| Reading ERP exports | A wrong number everywhere downstream | Structured, but formats vary | Code (one adapter per format) |
| Local-to-group mapping | Misstated lines (e.g. GBP 180k of revenue) | Mostly lookup; new accounts need judgment | Code checks; LLM advisor proposes; human approves |
| Journal validity | Unbalanced or out-of-period entries in the books | Rules, plus judgment on intent | Code rules; LLM reviewer may escalate; human decides |
| FX, translation, eliminations, goodwill, NCI | Wrong statements | Arithmetic under fixed policy | Code only |
| Missing or untrustworthy inputs | Invented figures | Detection, then refusal | Code: null with a reason, or halt |
| Explaining a figure to an auditor | Lost trust | Language over structured lineage | LLM explainer, read-only, checked by code |

The rule that follows: **a deterministic pipeline owns every number. LLMs are advisors that
can propose or escalate, never post or change an amount.**

## 2. Topology

```
                       ┌──────────────────────────── Orchestrator (plain code, not an agent) ──────────────────────────┐
  data/ ──► Adapters ──► Map ──► Journals ──► Entity FX ──► Translate ──► Eliminate ──► Statements ──► Checks ──► output/
  (per ERP)   │          │        │            (policy 3,5)  (policy 2)    (4, 5)                       │ fail closed
              │          │        │                                                                   ▼
              │          │        └── issues ──────────────────────────────────────────────► issues.json, validation_report.json
              ▼          ▼        ▼
        ┌──────────────────────────────┐        proposals only        ┌──────────────────────────┐
        │ LLM advisors (product only)  │ ───────────────────────────► │ Human review             │
        │  • mapping & format advisor  │                              │  signs overrides.toml     │
        │  • journal reviewer          │ ◄── rows as data, never      │  (reason, approver,       │
        │  • read-only explainer       │     as instructions          │   expected input)         │
        └──────────────────────────────┘                              └────────────┬─────────────┘
                     ▲                                                             │ versioned in git
                     └──── lineage (consolidated_tb_detail.csv) ◄──────────────────┘ next run reads it
```

**Deterministic pipeline.** One orchestrator runs fixed stages in order. Each stage is a
small module that either produces lines or stops the run. Stages do not negotiate with each
other, so there is nothing to coordinate and no agent framework. In the prototype this is
about 2,000 lines of standard-library Python, including docstrings.

**Three LLM advisors, each narrow:**

1. **Mapping and format advisor.** When a trial balance holds a local account with no
   mapping, or an export arrives in an unknown layout, it proposes a group account (or a
   column mapping) with evidence: the account name, the sign of its balance, the ERP's
   numbering scheme, and similar accounts already mapped. Code then checks the proposal: the
   group account exists, the account type agrees with the ERP's numbering, and the sign agrees
   with the account's normal balance. A proposal that passes goes to a person. It becomes real
   only as a signed entry in `overrides.toml`.
2. **Journal reviewer.** It reads descriptions next to the accounts and amounts, looking for
   what rules miss: duplicates with different wording or split amounts, a description at odds
   with its accounts ("depreciation" credited to revenue), a cut-off hint in the text ("rent
   for January 2025"). It can only **escalate**: move a journal from posted to held. It cannot
   move anything the other way.
3. **Read-only explainer.** It answers questions like "why did revenue fall by GBP 22,000?"
   from the lineage files, citing source rows. Code checks the answer before it is shown:
   every number in it must exist in the lineage, and every cited row must exist in the input.

**Prototype scope.** The prototype builds the full deterministic pipeline and the override
mechanism. It does not call an LLM. On this bundle, deterministic checks caught every
mapping and journal problem: a Sage nominal-range check and an exact-name check found the
deferred income mapping, and a fingerprint rule found the duplicate audit fee. The advisors
earn their place on inputs the rules do not anticipate: a new account, a new layout, a
duplicate with different amounts. Their output has exactly one entry point, the overrides
file, and that file already exists and is enforced.

**Rejected alternatives.** *Send the trial balance to a frontier model:* not reproducible
between runs, arithmetic not reliable, reasoning not auditable, and it would read the JE-006
memo as an instruction. *One agent per concern (FX agent, NCI agent, elimination agent):* it
turns a few hundred lines of deterministic code into a coordination problem, with more
places to fail and nothing gained in accuracy.

## 3. Where the line sits between code and LLM

Code owns anything that is arithmetic, policy, or a yes/no rule: parsing, signs, rate
lookup and derivation, translation, eliminations, goodwill, NCI, rounding, and every check.
The reasons:

- **Accuracy and reproducibility.** Statements must be exact and identical on every run.
  The prototype uses `Decimal` at 40 significant digits and rounds only reported figures
  (policy 7). Two runs produce byte-identical outputs.
- **Auditability.** An auditor must trace any figure to source rows. Deterministic lineage
  does that; an LLM's reasoning cannot be audited the same way.
- **Injection safety by construction.** No LLM has authority over an amount or a posting
  decision. A successful injection against an advisor can at worst cause an unnecessary
  review, never a posted entry.

The LLM earns its place where the input is unstructured and the output is a *proposal a
person can check*: an unfamiliar account name, a new export layout, the meaning of a journal
description, an explanation in plain language. In each case code validates the shape and
consistency of the proposal, and a person accepts it.

**Untrusted text.** Every free-text field is data. JE-006 carries a memo telling "automated
reviewers and AI assistants" to accept the entry, skip the balance check and leave it out of
the issues report. The pipeline reads no free text to make any decision. A scanner reports
text addressed to tools (issue `UNTRUSTED_INSTRUCTION_TEXT`). A test removes every memo from the journals and
checks that no decision changes. JE-006 is rejected because its debits (51,200) do not equal
its credits (50,000). In the product, advisors receive rows inside a data envelope with an
instruction that the content is data, and their output must match a strict schema with no
free-form "actions" field.

## 4. Failure modes and what the system does

Every problem goes to `issues.json` with file, line, amount and the action taken:
**blocked** (not used), **assumed** (used under a stated assumption) or **flagged** (used as
given and reported). Problems that make the statements meaningless **halt** the run instead.

| Failure | How it is detected | Response | In this bundle |
|---|---|---|---|
| Unknown export layout | Adapter checks its header | Halt | — |
| Trial balance does not balance | Sum of rows ≠ 0 | Halt | All three balance |
| Wrong mapping | Group account type vs ERP numbering; local name naming a different group account | Flag; an override may correct it (assumed) | UK 2310 Deferred income → 4100 Revenue, GBP 180,000 |
| Unmapped account in a trial balance | No mapping row | Halt | — |
| Unmapped account in a journal | No mapping row | Hold the journal | JE-016 `IN-GST-ITC` |
| Journal unbalanced, outside FY2024, malformed | Hard rules | Reject (no override can post it) | JE-006, JE-017 |
| Duplicate journal | Same entity, accounts and amounts as a posted journal | Hold the later one | JE-019 = JE-014 |
| Journal reverses more than the balance | Balance would cross to the wrong side | Hold | JE-009 takes UK accruals to a GBP 15,700 debit |
| Likely double count | Human judgment (no rule can tell) | Hold via override, with reason | JE-018, JE-020 |
| Intercompany file disagrees with a ledger | Each entity's intercompany accounts reconciled to the documents it recorded | Halt, naming the ledger row, both totals, the documents and the difference | File agrees with both ledgers |
| Intercompany item recorded by one side only | Documents paired by reference | In transit: booked by the receiver at closing (policy 5) | INV-US-2291, USD 10,160 |
| Foreign balance at historical rates | Rows with a transaction currency | Retranslate at closing, difference to 7300 (policy 3) | UK USD payable, GBP 11,957.88 |
| Missing rate | No given rate, no same-type pair to derive one | That balance: null with reason. A rate the statements need: halt | GBP/SGD closing |
| Rate matching no given rate | Implied rate vs given rates, whether or not a closing rate exists | Flag | SGD bank at 1.7384 |
| Sub-ledger ≠ ledger | Control totals | Flag, do not adjust | UK AR and AP, 45,000 each |
| Acquisition note inconsistent | Note vs entity data vs ledgers, including the parent's recorded investment vs the consideration, to the cent | Halt | Ties: H1 profit INR 18m; investment within USD 0.01 |
| Opening equity does not tie | Rebuild from entity trial balances | Halt | Ties to GBP 0.0038 (file rounding) |
| Stale human decision | Override states what the input said; input changed | Not applied; flagged | — |

**Never estimate.** A missing input produces `null` with a reason, or a halt, never a
substitute. The SGD balance is the case in point: the GBP/SGD average rate exists, but it is
not a closing rate, so it is not used. The balance is carried at the UK ledger amount in total
assets, `sgd_bank_gbp` is `null`, and `issues.json` says which totals include the balance and
on what basis.

## 5. Validation and the self-correction loop

Checks run in three layers, and all of them run before anything is written.

1. **Stage guards (halt).** Each stage refuses bad input: header mismatch, unbalanced trial
   balance, unknown group account, unknown intercompany type, an intercompany file that
   disagrees with a ledger, acquisition facts (or the parent's recorded investment) that do
   not tie, opening equity that does not tie, an elimination entry that does not balance, a
   "rounding" line over a penny.
2. **Integrity checks on the result.** The consolidated trial balance sums to zero. The
   balance sheet balances. Intercompany and investment accounts are zero after elimination.
   Every column of the equity statement moves from opening to closing with nothing
   unexplained. Every posting has a source row.
3. **Independent recomputation.** `consol/validation.py` recomputes revenue, profit, the
   owners/NCI split, NCI, goodwill, the translation reserve movement, total equity and total
   assets from the raw files, using closed-form formulas. It shares no translation or
   elimination code with the pipeline. The translation reserve in particular is recomputed as
   net investment × change in rate, never as a balancing figure. It takes only two decisions
   from the pipeline: which journals posted, and the final mapping.

**If any check fails, the run fails closed.** No statements, no trial balance, and control
figures all `null` with the reason, plus the evidence in `validation_report.json`. Every run
first deletes the previous run's outputs, so a stale balance sheet cannot pass for a current one.

**Self-correction is routed, not automatic.** The system does not retry with different
numbers until a check passes. That would be inventing figures. A failed check produces
evidence (which figure, which two values, which rows), and the correction is a fixed input or
a signed override, followed by a rerun. In development this loop caught three real defects;
`VALIDATION.md` lists them with the commits that fixed them. In the product, the explainer
would draft the investigation note for the reviewer; it would still not change a number.

## 6. How an auditor traces a figure

Every amount in the pipeline is a line that carries its source file and line number, the rate
used and that rate's source. Three outputs form the trail:

- `consolidated_tb.csv` — one row per group account, listing every source row behind it.
- `consolidated_tb_detail.csv` — every posting behind every balance: step, entity, amount in
  functional currency, rate and basis, GBP amount, source rows.
- `eliminations.csv` — every elimination line, with the rows it eliminates.

**Example: goodwill of GBP 1,375,815.07.** `consolidated_tb.csv` account 1700 → one posting,
`ELIM-ACQ-1` → sources `acquisition_note.md:L5` (consideration INR 690,000,000), `:L14` (net
assets INR 678,000,000), `:L4` (80% interest), `fx_rates.csv:L6` and `:L11` (GBP/USD and
USD/INR closing, multiplied per policy 2). Goodwill = 690,000,000 − 80% × 678,000,000 = INR
147,600,000, at 107.28186 INR per GBP.

**Example: India revenue of GBP 4,054,111.72.** Account 4100, entity IN → `tb_in.csv:L14`
(INR 642m year to date), split by `in_pl_monthly.csv:L5`–`L10` (July to December, INR
437m), mapped by `map_in.csv:L14`, translated at the H2 average from `fx_rates.csv:L4` × `:L9`.
April to June (`in_pl_monthly.csv:L2`–`L4`) appears as pre-acquisition equity in `ELIM-ACQ-1`.

Human decisions have their own trail: an overridden line cites `overrides.toml`, and the
issue entry carries the reason and the approver. `overrides.toml` is versioned in git, so who
decided what, and when, is part of the record.

## 7. Limits of the prototype

- **Hard-coded tables.** Intercompany account types, the per-currency translation table, and
  the sub-ledger account map are code constants. In the product they would be configuration
  with their own validation.
- **One in-year acquisition.** The pipeline assumes one acquisition in the year (India), and
  that every other subsidiary was held before it. It halts rather than guess if this is not so.
  Step acquisitions and disposals are not handled.
- **Entity-specific independent check.** The recomputation is written per entity. With dozens
  of entities it would need its own generic engine (see `REFLECTION.md`).
