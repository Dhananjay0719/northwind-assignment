# Design decisions

The seven decisions that shape the submission. For each: the options, the choice, the
trade-off, and what my AI tool (Claude Code, in the session in `transcripts/`) suggested and
whether I took it. A list of the places where `group_policies.md` is silent, and what I chose,
follows at the end.

---

## 1. A deterministic pipeline owns every number; LLMs only advise

**Options.** (a) Send the trial balances and policies to a frontier model and ask for
statements. (b) One agent per concern (mapping, FX, eliminations, NCI) coordinating through
an orchestrator. (c) A deterministic pipeline, with narrow LLM advisors that can propose or
escalate but never post.

**Chose (c).** Three advisors in the product: mapping and format advisor, journal reviewer,
read-only explainer. Their output enters the system only as a signed entry in
`overrides.toml`. The prototype builds the pipeline and the override mechanism, but no
advisor: on this bundle, deterministic checks caught every mapping and journal problem.

**Trade-off.** Rules only catch what someone anticipated. An unfamiliar account or a reworded
duplicate needs a human until the advisors exist. In exchange, every number is exact,
reproducible and traceable, and an injected instruction has nothing to act on.

**AI tool.** This was my design going in. Claude agreed with it. It suggested making the
override file the advisors' single entry point and building that file first; I took that. It
also offered to build an optional mapping-suggestion helper behind a flag; I left it out of
the prototype, so the 12 hours went into the parts that produce numbers.

## 2. Human decisions live in a versioned override file that can go stale

**Options.** (a) Fix problems in code (e.g. an `if` for UK 2310). (b) Edit the input files.
(c) A separate file of decisions, each with a reason and an approver.

**Chose (c), with a guard.** Each entry in `overrides.toml` also states what the input said
when the decision was made (`expect_group_code`, `expect_amount`). If the input no longer
says that, the override is not applied and is reported as stale. Overrides can change a
mapping, and can hold, reject or post a journal that passes the hard rules. They **cannot**
post a journal that is unbalanced, outside FY2024 or malformed: hard rules run first.

**Trade-off.** Another file to maintain. But (a) hides judgment inside code, and (b) breaks
"process the data as given" and destroys the audit trail.

**AI tool.** Claude suggested an override file with reason and approver. When it built the
file it used TOML instead of YAML (Python reads TOML without an extra package), and it added
the stale-input guard on its own initiative: in the live session an input will be changed,
and an old decision must not silently apply to new data. I reviewed both and kept them.

## 3. Journal rules: hard rules first, then human decisions, then soft rules

**Options for ordering.** Rules only; LLM review of every journal; rules plus human
overrides in a fixed order.

**Chose.** Hard rules reject or hold: malformed, outside FY2024, dated before the group
gained control, unbalanced, account not mapped. Then human decisions. Then soft rules hold:
same entity, accounts and amounts as a journal already posted (the later one is held), or an
entry that would push a balance-sheet account to the wrong side. Journals are processed in
ID order, so "the later one" is well defined. Result: 13 posted; 2 rejected (JE-006
unbalanced, JE-017 dated 2025); 5 held (JE-009 over-reversal, JE-016 unmapped account,
JE-019 duplicate of JE-014, JE-018 and JE-020 by human decision).

**The two judgment calls.** JE-018 (Q3 interest, INR 2.7m) and JE-020 (December
depreciation, INR 2.25m). `tb_in.csv` already equals the monthly P&L, which already holds
October–December finance costs and December depreciation. Posting either would probably
count the cost twice. No rule can know that, so they are held by an override with the
reason written down. Like every journal that does not post, they appear in `issues.json` as
**blocked**; the issue's detail records that a person made the decision.

**Trade-off.** If India finance confirms the costs are not already booked, profit is
overstated by GBP 45,921.86. That is one line in `overrides.toml` to change, and
`VALIDATION.md` shows the exact effect.

**AI tool.** My first sketch posted JE-018 and JE-020 and only flagged them. Claude pointed
out that the trial balance already contains those months, and recommended holding them. I
took it. For JE-014/JE-019 it suggested a stated rule ("earliest ID posts, later one held")
rather than a judgment; I took that and made it general (matching entity, accounts and
amounts).

## 4. Translation: per-entity translation difference, proven by an independent formula

**Options for the translation reserve.** (a) The balancing figure of the whole balance sheet.
(b) Each foreign entity's translation difference: the amount by which its trial balance,
translated at the policy rates, fails to balance. (c) A closed-form formula: net investment
× change in rate, plus profit × (closing − average), plus goodwill retranslation.

**Chose (b) in the pipeline and (c) as an independent check that must agree within half a
penny.** US: assets and liabilities at closing, P&L at the FY average, opening equity at the
31 Dec 2023 rate. India: closing, H2 average, and the 1 July spot rate for pre-acquisition
equity. The India difference is split 80% owners, 20% NCI. Goodwill retranslation and the
reversal of translation on the eliminated investments are explicit elimination lines.

**Trade-off.** (b) is still derived from a translated trial balance, so on its own it could
absorb an error in that entity. It is per entity rather than whole-group, so an error
elsewhere cannot hide in it, and (c) catches anything it does absorb. Option (a) would make
"the balance sheet balances" true by construction, and that check would prove nothing.

**AI tool.** My sketch used (a). Claude pushed back: a plug makes the balancing check
meaningless. It recommended computing the reserve directly. I took the substance, the
independent formula. I did not drop (b) from the pipeline, because (b) is the standard
definition and is how an accountant would check it. When the two first disagreed, by GBP
0.0062, the fault was in the AI-written formula, not in (b) (`VALIDATION.md`, item 1).

## 5. Missing inputs: null with a reason, or halt. Never a substitute. Fail closed.

**Options for the UK SGD bank balance (SGD 40,000, no GBP/SGD closing rate).** (a) Use the
GBP/SGD average rate. (b) Leave the balance out. (c) Carry it at the GBP amount in the UK
ledger, report `sgd_bank_gbp` as `null`, and say in `issues.json` which totals include it and
on what basis.

**Chose (c).** The average rate is a rate, but not the one policy 3 requires. Leaving the
balance out would understate assets by GBP 23,010 for no reason the inputs support. The
ledger amount is an input. It is also flagged because its implied rate (1.7384) matches none
of the given rates.

**Generally.** A rate the statements themselves need (e.g. GBP/USD closing) is not optional:
its absence halts the run with every control figure `null` and the reason. If any validation
check fails, no statements are written (fail closed), and each run first deletes the
previous run's outputs.

**Trade-off.** A halt produces nothing, which is inconvenient. But a partial balance sheet
that looks complete is worse.

**AI tool.** Reporting `null` for the SGD balance was my decision before any code. It was one
of my clarifying questions, and I assumed `null` while waiting for the answer. Carrying the balance
at its ledger amount inside the totals, and halting when a rate the statements need is
missing, were Claude's choices when it implemented this; I reviewed and kept them. Its first
`run.py` wrote the statements even when a check failed and only changed the exit code. That
contradicted my fail-closed design, and I had it fixed (commit `2269717`).

## 6. India: split the year-to-date P&L at the acquisition date using the monthly file

**Options.** (a) Use the year-to-date India P&L (April–December). (b) Prorate it by months
(6/9). (c) Take July–December from `in_pl_monthly.csv`.

**Chose (c).** (a) includes three months before the group owned India. (b) invents a seasonal
pattern. (c) uses actual data. April–June becomes pre-acquisition equity. The run checks the
split against the acquisition note: April–June profit must equal INR 18,000,000, share
capital INR 250,000,000 and net assets INR 678,000,000. Otherwise it halts. Goodwill is INR
690m − 80% × 678m = INR 147.6m, held in INR and retranslated at closing (policy 4). NCI is
20% of net assets (policy 4), at the 1 July spot rate at acquisition, then 20% of India's
post-acquisition profit and translation difference.

**Trade-off.** It depends on the monthly file being complete. A test and a halt guard that.

**AI tool.** Both Claude and I reached (c) independently in the first analysis; no
disagreement.

## 7. Opening equity: take it from `prior_year_group.csv`, and prove it ties

**Options for eliminating the UK investment (USD 1.27m, acquired 2016).** (a) Eliminate
against UK share capital and pre-acquisition reserves at the historical rate. The inputs give
neither the 2016 rate nor the UK's reserves at acquisition. (b) Eliminate every entity's
opening equity, and the UK investment, against opening group equity from
`prior_year_group.csv`.

**Chose (b), with a check.** The run rebuilds opening group equity from the entity trial
balances: US net assets at the 31 Dec 2023 rate, plus UK equity, less the UK investment at
the same rate. That gives GBP 14,267,097.926. The file says 14,267,097.93. The run halts if
the gap exceeds half a penny. The 0.0038 is posted as a visible rounding line, not hidden.

**Trade-off.** It relies on last year's consolidation being right, and checks only that it
agrees with this year's opening balances. It cannot recompute pre-2024 history that is not
in the inputs.

**AI tool.** Claude suggested this approach, and I took it. My own rebuild of opening equity,
done before any code, is what showed it was sound.

---

## Where the policies are silent: choices made

| Topic | Choice |
|---|---|
| US opening equity rate | 31 Dec 2023 closing rate; opening group equity is built on it (decision 7) |
| India pre-acquisition equity rate | 1 July 2024 spot, GBP/USD spot × USD/INR spot (policy 2 product rule) |
| Accounts for an in-transit management fee | Receiver books Dr 6300 / Cr 2150 at closing |
| Intercompany balances that still differ after in-transit and retranslation | Eliminate the matched amount only; leave the rest visible and flag it |
| Duplicate journals | The later ID is held; the earlier posts |
| Journal over-reversing a balance | Held (not rejected): it may be right with another entry |
| Sub-ledger differences | Flagged, never adjusted: the ledger is the book of record |
| Issue action labels | The action says what happened to the amount in the figures, whoever decided: **blocked** = kept out (every rejected or held journal, by rule or by a person); **assumed** = included on a stated assumption (a mapping override, an in-transit item, a human decision to post); **flagged** = included as given and reported. Who decided, and why, is in the issue's detail |
| NCI share of translation difference | 20% of India's difference to NCI, 80% to the translation reserve |
| Rounding | Half up, to 2 dp, on reported figures only; totals are rounded from full precision, not summed from rounded lines |
| Sub-penny residues (opening equity file rounding; USD record of INR consideration) | Posted as explicit, labelled lines |
| `control_figures_db.json` shape | Exactly the brief's 12 keys, nothing else. A figure is a plain number; a figure that cannot be determined is `{"value": null, "reason": "..."}` under its own key. `intercompany_difference` and `journals` are objects, because the brief asks for causes and three counts. Every sentence in the file is built from the run's own values |
