"""The consolidation, step by step. Deterministic: same inputs, same outputs.

  1  Load and check reference data (entities, chart of accounts, mappings, rates,
     acquisition note, opening group equity, overrides)
  2  Load each trial balance through its ERP adapter and map it to group accounts
  3  Controls on the raw ledgers (sub-ledgers, intercompany vs TB)
  4  Validate and post manual journals
  5  India: split the year-to-date P&L into pre- and post-acquisition
  6  Entity-level adjustments in functional currency
       - intercompany items in transit, booked by the receiver at closing (policy 5)
       - foreign-currency monetary items retranslated at closing (policy 3)
  7  Translate each entity to GBP (policy 2); translation difference to 3300
  8  Eliminations: intercompany balances, intercompany income/expense,
     investments against equity, goodwill and NCI (policies 4, 5)
  9  NCI share of profit
 10  Consolidated trial balance, statements, control figures

Every posting keeps the source rows it came from.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from .adapters import ADAPTERS, load_in_monthly, read_rows
from .entities import load_acquisition, load_entities
from .fx import MissingRate, Rates
from .intercompany import IC_TYPES, load_intercompany
from .issues import IssueLog
from .journals import scan_for_instructions, validate_journals
from .mapping import Mapper, map_balances
from .model import ZERO, GroupLine, LocalBalance
from .reference import PipelineHalt, load_coa, load_map, load_overrides

FY_START, FY_END = date(2024, 1, 1), date(2024, 12, 31)
PRESENTATION = "GBP"

# Policy 2: which rate type translates which kind of balance, per foreign entity.
# "opening" for US equity: opening group equity (prior_year_group.csv) is the US's
# net assets at the 31 Dec 2023 rate; we verify that tie-out in step 8.
TRANSLATION = {
    "USD": {"bs": "closing", "pl": "average", "equity": "opening"},
    "INR": {"bs": "closing", "pl": "h2_average", "equity": "spot"},
}
MAP_FILES = {"UK": "map_uk.csv", "IN": "map_in.csv"}   # US books use group codes
SUBLEDGER_ACCOUNTS = {"Accounts receivable (trade)": "1200", "Accounts payable (trade)": "2100"}
# Intercompany balance-sheet accounts: reconciled document by document, not by booked rate.
IC_ACCOUNTS = {a for t in IC_TYPES.values() for a in (t.seller_bs, t.buyer_bs)}
TOL = Decimal("0.000001")
PENNY = Decimal("0.01")


@dataclass
class Posting:
    """One line of the consolidation, in GBP, with how it got there."""
    step: str            # TB, JOURNAL, ADJ, CTA, ELIM, NCI
    ref: str             # e.g. JE-001, ELIM-03
    entity: str
    account: str
    amount_fc: Decimal | None
    currency: str
    rate: Decimal | None
    rate_note: str
    gbp: Decimal
    sources: list[str]
    note: str


@dataclass
class Result:
    log: IssueLog
    postings: list[Posting]
    coa: dict
    journals: list
    eliminations: list[dict]
    facts: dict = field(default_factory=dict)


class Consolidation:
    def __init__(self, data: Path, overrides: Path):
        self.data, self.overrides_path = data, overrides
        self.log = IssueLog()
        self.postings: list[Posting] = []
        self.eliminations: list[dict] = []
        self.facts: dict = {}

    # ------------------------------------------------------------------ helpers
    def _rate(self, currency: str, kind: str):
        return self.rates.get(PRESENTATION, currency, kind)

    def _post(self, step, ref, entity, account, gbp, sources, note,
              amount_fc=None, currency=PRESENTATION, rate=None, rate_note=""):
        p = Posting(step, ref, entity, account, amount_fc, currency, rate, rate_note, gbp, list(sources), note)
        self.postings.append(p)
        return p

    def _elim(self, ref: str, description: str, lines: list[tuple[str, str, Decimal, list[str], str]]):
        """lines: (entity, account, gbp, sources, note). Must balance."""
        total = sum((l[2] for l in lines), ZERO)
        if abs(total) > TOL:
            raise PipelineHalt(f"{ref} does not balance by {total}")
        for entity, account, gbp, sources, note in lines:
            self._post("ELIM", ref, entity, account, gbp, sources, note)
        self.eliminations.append({"ref": ref, "description": description, "lines": lines})

    # --------------------------------------------------------------------- run
    def run(self) -> Result:
        self.load_reference()
        self.scan_text_files()
        self.load_ledgers()
        self.raw_controls()
        self.post_journals()
        self.split_india()
        self.entity_adjustments()
        self.translate()
        self.eliminate()
        self.allocate_nci()
        return Result(self.log, self.postings, self.coa, self.journal_results, self.eliminations, self.facts)

    # ------------------------------------------------------------- 1 reference
    def load_reference(self):
        d = self.data
        self.entities = load_entities(d / "entities.csv")
        self.coa = load_coa(d / "group_coa.csv")
        self.overrides = load_overrides(self.overrides_path)
        self.rates = Rates(d / "fx_rates.csv", self.log)
        self.acq = load_acquisition(d / "acquisition_note.md")
        self.parent = next(e for e in self.entities.values() if e.acquired is None)
        acquired = [e for e in self.entities.values() if e.acquired and FY_START <= e.acquired <= FY_END]
        if len(acquired) != 1:
            raise PipelineHalt("expected exactly one in-year acquisition (India)")
        self.sub = acquired[0]
        if self.sub.acquired != self.acq.completion or self.sub.ownership != self.acq.interest:
            raise PipelineHalt(f"entities.csv ({self.sub.acquired}, {self.sub.ownership}) disagrees with "
                               f"acquisition_note.md ({self.acq.completion}, {self.acq.interest})")
        self.opening_equity = {}
        for line, r in read_rows(d / "prior_year_group.csv", ["group_account", "amount_gbp", "as_of"]):
            self.opening_equity[r["group_account"]] = (Decimal(r["amount_gbp"]), f"prior_year_group.csv:L{line}")
        spot = self._rate(self.sub.currency, "spot")
        self.facts["acquisition_rate"] = spot

    def scan_text_files(self):
        """Report text addressed to automated tools anywhere in the inputs (journals scan their own)."""
        for path in sorted(self.data.iterdir()):
            if path.suffix not in (".csv", ".md"):
                continue
            for n, text in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
                if scan_for_instructions(text):
                    self.log.add("UNTRUSTED_INSTRUCTION_TEXT", path.name, n, None, None,
                                 f"Text addressed to automated tools: {text.strip()!r}", "flagged",
                                 "Treated as data; not followed.")

    # --------------------------------------------------------------- 2 ledgers
    def load_ledgers(self):
        self.mappers, self.raw, self.lines = {}, {}, {}
        for e in self.entities.values():
            rows = load_map(self.data / MAP_FILES[e.id]) if e.id in MAP_FILES else None
            self.mappers[e.id] = Mapper(e.id, rows, self.coa, self.overrides["mapping"], self.log,
                                        MAP_FILES.get(e.id))
            loader = ADAPTERS.get(e.tb_file)
            if loader is None:
                raise PipelineHalt(f"{e.source}: no adapter for {e.tb_file}")
            self.raw[e.id] = loader(self.data / e.tb_file, self.log)
            total = sum((b.amount for b in self.raw[e.id]), ZERO)
            if total != 0:
                raise PipelineHalt(f"{e.tb_file} does not balance: debits exceed credits by {total}")
            self._check_repeated_accounts(e)
            self.lines[e.id] = map_balances(self.raw[e.id], self.mappers[e.id], e.tb_file, e.currency)

    def _check_repeated_accounts(self, e) -> None:
        """An account on several TB rows is summed. Different cost centres make that expected;
        the same cost centre twice may be a duplicated row, so it is flagged."""
        rows_by_code = defaultdict(list)
        for b in self.raw[e.id]:
            rows_by_code[b.local_code].append(b)
        for code, rows in rows_by_code.items():
            if len(rows) < 2:
                continue
            centres = [b.cost_centre or "(none)" for b in rows]
            distinct = len(set(centres)) == len(centres)
            total = sum((b.amount for b in rows), ZERO)
            parts = ", ".join(f"{b.source} {b.cost_centre or '(no cost centre)'} {b.amount}" for b in rows)
            self.log.add("TB_ACCOUNT_ON_SEVERAL_ROWS", e.tb_file, int(rows[0].source.rsplit(":L", 1)[1]),
                         total, e.currency,
                         f"{e.id} {code} {rows[0].local_name} appears on {len(rows)} rows: {parts}",
                         "assumed" if distinct else "flagged",
                         (f"Rows summed to {e.currency} {total}: each row is a different cost centre, so they "
                          "are treated as separate balances, not duplicates.") if distinct else
                         (f"Rows summed to {e.currency} {total} as given, but two rows share a cost centre; "
                          "they may be duplicates."))

    def _balance(self, entity: str, account: str) -> Decimal:
        return sum((l.amount for l in self.lines[entity] if l.account == account), ZERO)

    # ------------------------------------------------------- 3 raw controls
    def raw_controls(self):
        for line, r in read_rows(self.data / "subledger_controls.csv",
                                 ["entity_id", "ledger", "currency", "control_total"]):
            account = SUBLEDGER_ACCOUNTS.get(r["ledger"])
            if account is None or r["entity_id"] not in self.lines:
                self.log.add("SUBLEDGER_UNKNOWN", "subledger_controls.csv", line, None, None,
                             f"Unknown ledger {r['ledger']!r} for {r['entity_id']!r}", "flagged", "Not checked.")
                continue
            ledger = abs(self._balance(r["entity_id"], account))
            control = Decimal(r["control_total"])
            if ledger != control:
                self.log.add("SUBLEDGER_MISMATCH", "subledger_controls.csv", line, ledger - control,
                             r["currency"],
                             f"{r['entity_id']} {r['ledger']}: general ledger {ledger} vs sub-ledger {control} "
                             f"(difference {ledger - control})", "flagged",
                             "Ledger balance used as given; difference reported for the entity to investigate.")
        # intercompany file vs trial balances
        self.ic_docs = load_intercompany(self.data / "intercompany.csv", set(self.entities), self.log)
        # Each entity's intercompany accounts must equal the documents it recorded. If not, the
        # file and the ledger disagree about what happened, and every intercompany step after this
        # (in-transit items, retranslation, elimination) would rest on one of them being wrong.
        expected, docs_for = defaultdict(Decimal), defaultdict(list)
        for doc in self.ic_docs:
            for ent, (booked, ccy, src_row) in doc.recorded_by.items():
                t = doc.ic_type
                sign_bs, sign_pl = (1, -1) if ent == doc.issuer else (-1, 1)
                bs, pl = (t.seller_bs, t.seller_pl) if ent == doc.issuer else (t.buyer_bs, t.buyer_pl)
                for account, sign in ((bs, sign_bs), (pl, sign_pl)):
                    expected[(ent, account)] += sign * booked
                    docs_for[(ent, account)].append(f"{doc.doc_ref} {ccy} {booked:,.2f} ({src_row})")
        conflicts = []
        for (ent, account), exp in sorted(expected.items()):
            tb = self._balance(ent, account)
            if tb == exp:
                continue
            e = self.entities[ent]
            rows = ", ".join(l.sources[0] for l in self.lines[ent] if l.account == account) or "no row"
            msg = (f"intercompany.csv disagrees with {e.tb_file}: {ent} account {account} "
                   f"{self.coa[account].name} is {e.currency} {abs(tb):,.2f} in the ledger ({rows}), but the "
                   f"documents {ent} recorded total {e.currency} {abs(exp):,.2f}: "
                   f"{'; '.join(docs_for[(ent, account)])}. Difference {e.currency} {abs(tb - exp):,.2f}.")
            conflicts.append(msg)
            self.log.add("IC_FILE_VS_TB", "intercompany.csv", None, tb - exp, e.currency, msg, "blocked",
                         "Run halted: intercompany items cannot be resolved while the file and the ledger "
                         "disagree. Correct whichever is wrong and rerun.")
        if conflicts:
            raise PipelineHalt(" | ".join(conflicts))

    # --------------------------------------------------------------- 4 journals
    def post_journals(self):
        balances = defaultdict(Decimal)
        for ent, lines in self.lines.items():
            for l in lines:
                balances[(ent, l.account)] += l.amount
        self.journal_results = validate_journals(
            self.data / "adjustments.json", self.mappers,
            {e.id: e.currency for e in self.entities.values()}, FY_START, FY_END,
            {self.sub.id: self.sub.acquired}, balances,
            {a.code: a.normal_balance for a in self.coa.values()},
            {a.code: a.statement for a in self.coa.values()},
            self.overrides["journal"], self.log)
        for j in self.journal_results:
            if j.status == "posted":
                for gl in j.lines:
                    self.lines[gl.entity].append(gl)

    # ---------------------------------------------------------- 5 India split
    def split_india(self):
        """tb_in.csv is year-to-date from 1 April. Only P&L after the acquisition date belongs
        to the group; P&L before it is part of the net assets acquired (pre-acquisition equity)."""
        sub, acq = self.sub, self.acq
        cutoff = sub.acquired.strftime("%Y-%m")
        monthly = load_in_monthly(self.data / "in_pl_monthly.csv", self.log)
        mapper = self.mappers[sub.id]
        by_code = defaultdict(list)
        for code, month, amount, source in monthly:
            by_code[code].append((month, amount, source))

        kept, pre_acq_profit = [], ZERO
        for gl in self.lines[sub.id]:
            if self.coa[gl.account].statement != "PL" or gl.sources[0].startswith("adjustments.json"):
                kept.append(gl)        # balance sheet lines, and journals (all dated after acquisition)
                continue
            code = gl.note.split(" ", 1)[0]
            rows = by_code.get(code)
            if not rows or sum((r[1] for r in rows), ZERO) != gl.amount:
                raise PipelineHalt(f"{gl.sources[0]}: India {code} cannot be split by month; "
                                   "in_pl_monthly.csv does not add up to the trial balance")
            pre = [r for r in rows if r[0] < cutoff]
            post = [r for r in rows if r[0] >= cutoff]
            pre_amt = sum((r[1] for r in pre), ZERO)
            post_amt = sum((r[1] for r in post), ZERO)
            pre_acq_profit -= pre_amt
            kept.append(GroupLine(sub.id, gl.account, post_amt, sub.currency,
                                  gl.sources + [r[2] for r in post], gl.note + f" (from {cutoff})"))
            kept.append(GroupLine(sub.id, "3200", pre_amt, sub.currency,
                                  gl.sources + [r[2] for r in pre],
                                  f"pre-acquisition {gl.note} (before {cutoff})"))
        self.lines[sub.id] = kept

        # cross-check against the completion accounts in the acquisition note
        sc = -self._balance(sub.id, "3100")
        eq = -sum((l.amount for l in kept if l.account in ("3100", "3200")), ZERO)
        checks = [("share capital", sc, acq.share_capital, "share_capital"),
                  ("pre-acquisition profit", pre_acq_profit, acq.pre_acq_profit, "pre_acq_profit"),
                  ("net assets at completion", eq, acq.net_assets, "net_assets")]
        for label, ours, note, key in checks:
            if ours != note:
                raise PipelineHalt(f"India {label} from the ledgers is {ours}, but acquisition_note.md "
                                   f"({acq.sources[key]}) says {note}")
        self.facts["india_pre_acq_profit_inr"] = pre_acq_profit
        periods = sorted({r["period"] for _, r in read_rows(self.data / sub.tb_file, ["period"])})
        months = sorted({m for _c, m, _a, _s in monthly})
        pre_rows = sorted({s for _c, m, _a, s in monthly if m < cutoff},
                          key=lambda x: int(x.rsplit(":L", 1)[1]))
        first_pl = next(l for l in self.lines[sub.id] if l.sources[0].startswith(sub.tb_file)
                        and self.coa[l.account].statement == "PL")
        self.log.add("TB_PERIOD_BEFORE_CONTROL", sub.tb_file, int(first_pl.sources[0].rsplit(":L", 1)[1]),
                     pre_acq_profit, sub.currency,
                     f"{sub.tb_file} P&L is period {', '.join(periods)}: months {months[0]} to {months[-1]} per "
                     f"in_pl_monthly.csv. The group has controlled {sub.name} only since {sub.acquired}.",
                     "assumed",
                     f"P&L split by month. {months[0]} to before {cutoff}: profit {sub.currency} {pre_acq_profit} "
                     f"({len(pre_rows)} rows of in_pl_monthly.csv, one per account per month) treated as "
                     f"pre-acquisition, part of the net assets "
                     f"acquired; it agrees with {acq.sources['pre_acq_profit']}. Only {cutoff} onwards is in the "
                     "group P&L.")

    # ------------------------------------------------- 6 entity adjustments
    def entity_adjustments(self):
        self.ic_in_transit = []
        n = 0
        for doc in self.ic_docs:
            if doc.issuer in doc.recorded_by and doc.receiver not in doc.recorded_by:
                recv = self.entities[doc.receiver]
                rate = self.rates.get(recv.currency, doc.doc_currency, "closing")
                amount = doc.doc_amount / rate.value
                src = [doc.recorded_by[doc.issuer][2], *rate.sources]
                n += 1
                ref = f"ADJ-IC-{n:02d}"
                note = (f"{doc.doc_ref} ({doc.doc_date}, {doc.doc_currency} {doc.doc_amount}) recorded by "
                        f"{doc.issuer}, not by {doc.receiver}: in transit, booked at closing rate {rate.value}")
                self.lines[recv.id] += [
                    GroupLine(recv.id, doc.ic_type.buyer_pl, amount, recv.currency, src, f"{ref} {note}"),
                    GroupLine(recv.id, doc.ic_type.buyer_bs, -amount, recv.currency, src, f"{ref} {note}")]
                self.ic_in_transit.append({"doc": doc, "amount_fc": amount, "currency": recv.currency,
                                           "ref": ref})
                self.log.add("IC_IN_TRANSIT", "intercompany.csv",
                             int(doc.recorded_by[doc.issuer][2].rsplit(":L", 1)[1]), doc.doc_amount,
                             doc.doc_currency, note, "assumed",
                             f"Booked by {doc.receiver} as {ref} (policy 5).")
            elif doc.issuer not in doc.recorded_by:
                self.log.add("IC_UNMATCHED", "intercompany.csv", None, doc.doc_amount, doc.doc_currency,
                             f"{doc.doc_ref} recorded only by the receiver {doc.receiver}", "flagged",
                             "Not adjusted; difference remains in the elimination.")

        # policy 3: foreign-currency monetary items in an entity's own books, at closing
        self.fx_items = []
        for ent, raws in self.raw.items():
            func = self.entities[ent].currency
            for b in raws:
                if not b.txn_currency or b.txn_currency == func or b.txn_amount is None:
                    continue
                group_acct = self.mappers[ent].resolve(b.local_code)[0]
                line_no = int(b.source.rsplit(":L", 1)[1])
                item = {"entity": ent, "balance": b, "account": group_acct, "closing_fc": None}
                self.fx_items.append(item)
                try:
                    rate = self.rates.get(func, b.txn_currency, "closing")
                except MissingRate as exc:
                    rate = None
                    self.log.add("FX_RATE_MISSING", b.source.split(":")[0], line_no, b.txn_amount,
                                 b.txn_currency,
                                 f"{ent} {b.local_code} {b.local_name}: {b.txn_currency} {b.txn_amount} cannot be "
                                 f"retranslated at the closing rate (policy 3): {exc}",
                                 "assumed",
                                 f"Carried at the ledger amount {func} {b.amount}. No rate from outside the inputs "
                                 f"and no other rate type was used. Totals that include this balance (total assets, "
                                 f"total equity) carry it at the ledger amount, and group profit excludes the "
                                 f"unknown exchange difference on it. The figure for this balance alone is reported "
                                 f"as null.")
                # The rate the entity booked at is checked whether or not a closing rate exists: an
                # unexplained booking stays unexplained after retranslation. Intercompany accounts are
                # exempt: they sum invoices booked at different spot rates, and are reconciled to
                # intercompany.csv invoice by invoice instead.
                if group_acct not in IC_ACCOUNTS:
                    implied = b.txn_amount / b.amount
                    given = [r.value for (base, quote, _), r in self.rates.table.items()
                             if {base, quote} == {func, b.txn_currency}]
                    if not any(abs(implied - g) < Decimal("0.00005") for g in given):
                        self.log.add("FX_BOOKED_RATE_UNEXPLAINED", b.source.split(":")[0], line_no, b.amount,
                                     func,
                                     f"{ent} {b.local_code}: ledger amount {func} {b.amount} for "
                                     f"{b.txn_currency} {b.txn_amount} implies {implied:.4f} "
                                     f"{b.txn_currency} per {func}, which is none of the given rates {given}",
                                     "flagged", "Reported; the entity should explain the rate used.")
                if rate is None:
                    continue
                closing = b.txn_amount / rate.value
                item["closing_fc"] = closing
                diff = closing - b.amount
                if diff:
                    n += 1
                    ref = f"ADJ-FX-{n:02d}"
                    src = [b.source, *rate.sources]
                    note = (f"{ref} retranslate {b.local_code} {b.local_name} {b.txn_currency} {b.txn_amount} "
                            f"at closing {rate.value}: {b.amount} -> {closing:.2f}")
                    self.lines[ent] += [GroupLine(ent, group_acct, diff, func, src, note),
                                        GroupLine(ent, "7300", -diff, func, src, note)]
                    item["diff"] = diff
                    self.log.add("FX_NOT_RETRANSLATED", b.source.split(":")[0], line_no, diff, func,
                                 f"{ent} {b.local_code} {b.local_name} is carried at historical rates "
                                 f"({func} {b.amount}); at the closing rate it is {func} {closing:.2f}",
                                 "assumed", f"Retranslated as {ref}; difference to 7300 (policy 3).")

    # -------------------------------------------------------------- 7 translate
    def translate(self):
        self.cta = {}
        for ent, lines in self.lines.items():
            e = self.entities[ent]
            for gl in lines:
                if e.currency == PRESENTATION:
                    self._post(self._step(gl), self._ref(gl), ent, gl.account, gl.amount, gl.sources, gl.note,
                               gl.amount, e.currency, Decimal(1), "GBP")
                    continue
                acct = self.coa[gl.account]
                kind = ("pl" if acct.statement == "PL" else "equity" if acct.account_type == "Equity" else "bs")
                rate = self._rate(e.currency, TRANSLATION[e.currency][kind])
                self._post(self._step(gl), self._ref(gl), ent, gl.account, gl.amount / rate.value,
                           gl.sources + list(rate.sources), gl.note, gl.amount, e.currency, rate.value,
                           f"{rate.rate_type} ({rate.derivation})")
            if e.currency == PRESENTATION:
                continue
            cta = -sum((p.gbp for p in self.postings if p.entity == ent), ZERO)
            self.cta[ent] = cta
            nci_share = 1 - e.ownership
            note = (f"translation difference on {ent} ({e.currency}): net assets at closing rate, P&L at "
                    f"{TRANSLATION[e.currency]['pl']}, equity at {TRANSLATION[e.currency]['equity']}")
            self._post("CTA", f"CTA-{ent}", ent, "3300", cta * e.ownership, [e.source], note + " (owners)")
            if nci_share:
                self._post("CTA", f"CTA-{ent}", ent, "3400", cta * nci_share, [e.source],
                           note + f" (NCI {nci_share:%})")

    @staticmethod
    def _step(gl: GroupLine) -> str:
        if gl.sources and gl.sources[0].startswith("adjustments.json"):
            return "JOURNAL"
        return "ADJ" if gl.note.startswith("ADJ-") else "TB"

    @staticmethod
    def _ref(gl: GroupLine) -> str:
        if gl.sources and gl.sources[0].startswith("adjustments.json"):
            return gl.note.split(" ", 1)[0]
        return gl.note.split(" ", 1)[0] if gl.note.startswith("ADJ-") else "TB"

    def _gbp(self, entity: str, account: str) -> tuple[Decimal, list[str]]:
        ps = [p for p in self.postings if p.entity == entity and p.account == account]
        return sum((p.gbp for p in ps), ZERO), sorted({s for p in ps for s in p.sources})

    # -------------------------------------------------------------- 8 eliminate
    def eliminate(self):
        self._eliminate_intercompany()
        self._eliminate_parent_investment_in_existing_sub()
        self._eliminate_acquisition()

    def _eliminate_intercompany(self):
        pairs = sorted({(d.issuer, d.receiver, d.ic_type) for d in self.ic_docs}, key=lambda x: x[:2])
        for i, (seller, buyer, t) in enumerate(pairs, 1):
            recv, recv_src = self._gbp(seller, t.seller_bs)
            pay, pay_src = self._gbp(buyer, t.buyer_bs)
            matched = min(recv, -pay)
            lines = [(seller, t.seller_bs, -matched, recv_src, f"eliminate {seller} receivable from {buyer}"),
                     (buyer, t.buyer_bs, matched, pay_src, f"eliminate {buyer} payable to {seller}")]
            self._elim(f"ELIM-IC-BAL-{i}", f"Intercompany balances {seller}/{buyer}", lines)
            if abs(recv + pay) > TOL:
                self.log.add("IC_BALANCE_UNRECONCILED", "intercompany.csv", None, recv + pay, PRESENTATION,
                             f"{seller} receivable {recv} and {buyer} payable {-pay} differ after in-transit "
                             f"items and retranslation", "flagged",
                             "Only the matched amount eliminated; the rest stays on the balance sheet.")
            self.facts["ic_balance"] = {"receivable_gbp": recv, "payable_gbp_after": -pay}
            booked = -sum((p.gbp for p in self.postings
                           if p.entity == buyer and p.account == t.buyer_bs and p.step == "TB"), ZERO)
            causes = [p for p in self.postings
                      if p.entity == buyer and p.account == t.buyer_bs and p.step == "ADJ"]
            before = recv - booked
            explained = -sum((p.gbp for p in causes), ZERO)
            self.facts["ic_difference"] = {
                "seller": seller, "buyer": buyer, "receivable": recv, "booked_payable": booked,
                "before": before, "remaining": before - explained,
                "causes": [(p.ref, -p.gbp, p.note.split(" ", 1)[1]) for p in causes]}
            if abs(before) > TOL:
                # Point at the seller's receivable row in its trial balance: the balance the difference is measured against.
                recv_row = next(l.sources[0] for l in self.lines[seller]
                                if l.account == t.seller_bs and ":L" in l.sources[0])
                recv_file, recv_line = recv_row.rsplit(":L", 1)
                cause_text = "; ".join(f"{p.ref} {-p.gbp:.2f}: {p.note.split(' ', 1)[1]}" for p in causes)
                self.log.add("IC_DIFFERENCE_RESOLVED", recv_file, int(recv_line), before, PRESENTATION,
                             f"{seller} receivable from {buyer} GBP {recv:.2f} at closing vs {buyer} payable as "
                             f"booked GBP {booked:.2f}: difference GBP {before:.2f}",
                             "assumed",
                             f"Resolved by {cause_text}. Explained {explained:.2f}; remaining "
                             f"{before - explained:.2f}. Balances then eliminated in ELIM-IC-BAL-{i}. "
                             f"Sources: {', '.join(sorted(set(recv_src) | set(pay_src)))}.")

            income, inc_src = self._gbp(seller, t.seller_pl)
            expense, exp_src = self._gbp(buyer, t.buyer_pl)
            fx = income + expense      # income is a credit (negative): a negative fx is a gain to 7300
            lines = [(seller, t.seller_pl, -income, inc_src, f"eliminate {seller} income from {buyer}"),
                     (buyer, t.buyer_pl, -expense, exp_src, f"eliminate {buyer} expense to {seller}")]
            if fx:
                lines.append((buyer, "7300", fx, ["group_policies.md (policy 5)"],
                              "exchange difference on eliminating intercompany income and expense "
                              "(income at seller's average rate, expense at buyer's booked rates)"))
            self._elim(f"ELIM-IC-PL-{i}", f"Intercompany income and expense {seller}/{buyer}", lines)
            self.facts["ic_pl_fx_to_7300"] = -fx   # positive = credit (gain) to 7300

    def _eliminate_parent_investment_in_existing_sub(self):
        """Investments held since before FY2024 (the UK) are eliminated together with every entity's
        opening equity, replacing them with opening group equity from prior_year_group.csv."""
        parent = self.parent
        lines = []
        for ent in self.entities.values():
            if ent.id == self.sub.id:
                continue
            for acct in ("3100", "3200"):
                amt, srcs = self._gbp(ent.id, acct)
                lines.append((ent.id, acct, -amt, srcs, f"remove {ent.id} opening {self.coa[acct].name.lower()}"))
        inv_acct = "1600"
        inv_gbp, inv_src = self._gbp(parent.id, inv_acct)
        inv_fc = sum((l.amount for l in self.lines[parent.id] if l.account == inv_acct), ZERO)
        lines.append((parent.id, inv_acct, -inv_gbp, inv_src, "eliminate investment in Northwind UK Ltd"))
        for acct, (amt, src) in sorted(self.opening_equity.items()):
            if amt:
                lines.append(("GROUP", acct, -amt, [src], f"opening group {self.coa[acct].name.lower()}"))
        o = self._rate(parent.currency, "opening")
        c = self._rate(parent.currency, "closing")
        inv_fx = inv_fc / c.value - inv_fc / o.value
        lines.append((parent.id, "3300", inv_fx, list(o.sources + c.sources),
                      "reverse the translation difference on the eliminated investment in the UK"))
        residual = sum((l[2] for l in lines), ZERO)
        if abs(residual) > Decimal("0.005"):
            raise PipelineHalt(f"Opening group equity in prior_year_group.csv does not agree with the "
                               f"entities' opening equity less the UK investment: difference GBP {residual:.2f}")
        # prior_year_group.csv is stated to the penny; anything under half a penny is that rounding.
        lines.append(("GROUP", "3200", -residual, [self.opening_equity["3200"][1]],
                      "rounding: prior_year_group.csv is stated to 2 decimal places"))
        self.facts["opening_equity_rounding"] = -residual
        self._elim("ELIM-EQ-1", "Investment in UK and entity opening equity against opening group equity", lines)

    def _eliminate_acquisition(self):
        sub, acq, parent = self.sub, self.acq, self.parent
        spot = self._rate(sub.currency, "spot")
        closing = self._rate(sub.currency, "closing")
        eq_gbp, eq_src = ZERO, []
        lines = []
        for acct in ("3100", "3200"):
            amt, srcs = self._gbp(sub.id, acct)
            eq_gbp += amt
            lines.append((sub.id, acct, -amt, srcs, f"remove India pre-acquisition {self.coa[acct].name.lower()}"))
        net_assets = acq.net_assets
        nci = (1 - acq.interest) * net_assets / spot.value
        goodwill_fc = acq.consideration - acq.interest * net_assets
        gw_close = goodwill_fc / closing.value
        gw_spot = goodwill_fc / spot.value
        inv_acct = "1610"
        inv_gbp, inv_src = self._gbp(parent.id, inv_acct)
        inv_fc = sum((l.amount for l in self.lines[parent.id] if l.account == inv_acct), ZERO)
        p_spot = self._rate(parent.currency, "spot")
        p_close = self._rate(parent.currency, "closing")
        acq_src = [acq.sources["consideration"], acq.sources["net_assets"], acq.sources["interest"]]
        lines += [
            (parent.id, inv_acct, -inv_gbp, inv_src, "eliminate investment in Northwind India Pvt Ltd"),
            ("GROUP", "3400", -nci, acq_src + list(spot.sources),
             f"NCI at acquisition: {1 - acq.interest:%} of INR {net_assets} at spot {spot.value}"),
            ("GROUP", "1700", gw_close, acq_src + list(closing.sources),
             f"goodwill INR {goodwill_fc} (consideration {acq.consideration} - {acq.interest:%} of "
             f"{net_assets}) at closing {closing.value} (policy 4)"),
            ("GROUP", "3300", gw_spot - gw_close, list(spot.sources + closing.sources),
             "retranslation of goodwill from acquisition rate to closing rate"),
            (parent.id, "3300", inv_fc / p_close.value - inv_fc / p_spot.value,
             list(p_spot.sources + p_close.sources),
             "reverse the translation difference on the eliminated investment in India"),
        ]
        # The parent booked the INR consideration in USD at the spot rate. Its record must agree with
        # the note to the cent; anything more is a conflict between two inputs, not rounding.
        usd_inr_spot = self.rates.get(parent.currency, sub.currency, "spot")
        consideration_usd = acq.consideration / usd_inr_spot.value
        if abs(inv_fc - consideration_usd) > PENNY:
            inv_rows = [l.sources[0] for l in self.lines[parent.id] if l.account == inv_acct]
            raise PipelineHalt(
                f"The investment in {sub.name} recorded by {parent.id} ({', '.join(inv_rows)}: "
                f"{parent.currency} {inv_fc:,.2f}) does not agree with the consideration in "
                f"{acq.sources['consideration']} ({sub.currency} {acq.consideration:,.0f} at the "
                f"{usd_inr_spot.rate_type} rate {usd_inr_spot.value} = {parent.currency} {consideration_usd:,.2f}; "
                f"difference {parent.currency} {inv_fc - consideration_usd:,.2f}). Goodwill cannot be measured "
                f"until one of them is corrected.")
        # What is left is the cent rounding of that USD record. It is shown, not hidden, and may never
        # be more than a penny: nothing else can reach the translation reserve through this line.
        rounding = inv_fc / p_spot.value - acq.consideration / spot.value
        if abs(rounding) > PENNY:
            raise PipelineHalt(f"ELIM-ACQ-1 rounding line would be GBP {rounding:,.4f}; more than a penny "
                               "cannot be rounding")
        lines.append((parent.id, "3300", rounding, inv_src + [acq.sources["consideration"]],
                      "rounding in the parent's USD record of the INR consideration"))
        self._elim("ELIM-ACQ-1", "Acquisition of Northwind India: investment, pre-acquisition equity, "
                                 "goodwill and non-controlling interest", lines)
        self.facts.update(goodwill_inr=goodwill_fc, goodwill_closing=gw_close, nci_at_acquisition=nci,
                          goodwill_fx=gw_close - gw_spot, acq_rounding=rounding)

    # ------------------------------------------------------------- 9 NCI profit
    def allocate_nci(self):
        sub = self.sub
        profit = -sum((p.gbp for p in self.postings
                       if p.entity == sub.id and self.coa[p.account].statement == "PL"), ZERO)
        share = (1 - sub.ownership) * profit
        self._post("NCI", "NCI-PROFIT", "GROUP", "3200", share, [sub.source],
                   f"profit attributable to NCI: {1 - sub.ownership:%} of India post-acquisition profit {profit}")
        self._post("NCI", "NCI-PROFIT", "GROUP", "3400", -share, [sub.source],
                   "NCI share of India post-acquisition profit")
        self.facts.update(india_profit_gbp=profit, profit_nci=share)
