"""Group statements from the consolidated postings. Rounding happens here and only here."""
from __future__ import annotations

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from .model import CENT, ZERO
from .pipeline import Result


def r2(x: Decimal) -> float:
    """Policy 7: round each reported figure to 2 dp (half up), from full precision.
    A result of zero is always +0.0, never -0.0."""
    return float(Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)) + 0.0


def trial_balance(res: Result) -> dict[str, Decimal]:
    tb = defaultdict(Decimal)
    for p in res.postings:
        tb[p.account] += p.gbp
    return dict(tb)


def build(res: Result, opening: dict[str, Decimal]) -> dict:
    coa = res.coa
    tb = trial_balance(res)
    bal = lambda a: tb.get(a, ZERO)

    pl_accounts = [a for a in coa.values() if a.statement == "PL"]
    profit = -sum((bal(a.code) for a in pl_accounts), ZERO)
    profit_nci = res.facts["profit_nci"]
    profit_owners = profit - profit_nci

    nci_cta = sum((p.gbp for p in res.postings if p.step == "CTA" and p.account == "3400"), ZERO) * -1
    tr_close = -bal("3300")
    tr_move = tr_close - opening["3300"]
    nci_close = -bal("3400")
    sc = -bal("3100")
    re_close = -bal("3200") + profit          # P&L closes into retained earnings
    owners = sc + re_close + tr_close
    equity = owners + nci_close

    assets = {a.code: bal(a.code) for a in coa.values() if a.account_type == "Asset"}
    liabilities = {a.code: -bal(a.code) for a in coa.values() if a.account_type == "Liability"}
    total_assets = sum(assets.values(), ZERO)
    total_liabilities = sum(liabilities.values(), ZERO)

    return {
        "profit": profit, "profit_owners": profit_owners, "profit_nci": profit_nci,
        "revenue": -(bal("4100") + bal("4200")),
        "tr_close": tr_close, "tr_move": tr_move, "nci_cta": nci_cta, "nci_close": nci_close,
        "sc": sc, "re_close": re_close, "owners": owners, "equity": equity,
        "total_assets": total_assets, "total_liabilities": total_liabilities,
        "assets": assets, "liabilities": liabilities, "tb": tb,
        "nci_acq": res.facts["nci_at_acquisition"],
    }


def _nil_note(codes: list[str], coa: dict) -> list[str]:
    if not codes:
        return []
    names = ", ".join(f"{c} {coa[c].name}" for c in codes)
    return [f"Nil after consolidation and not shown: {names}. They remain in consolidated_tb.csv."]


def profit_and_loss(s: dict, coa: dict) -> dict:
    pl = [a for a in coa.values() if a.statement == "PL"]
    lines = [{"account": a.code, "name": a.name, "amount": r2(-s["tb"].get(a.code, ZERO))}
             for a in pl if r2(s["tb"].get(a.code, ZERO)) != 0]
    nil = [a.code for a in pl if r2(s["tb"].get(a.code, ZERO)) == 0]
    oci_owners = s["tr_move"]
    return {
        "entity": "Northwind Group", "period": "Year ended 31 December 2024", "currency": "GBP",
        "sign_convention": "income positive, expenses negative",
        "lines": lines,
        "profit_for_the_year": r2(s["profit"]),
        "profit_attributable_to": {"owners_of_the_parent": r2(s["profit_owners"]),
                                   "non_controlling_interest": r2(s["profit_nci"])},
        "other_comprehensive_income": {
            "exchange_differences_on_translation": r2(oci_owners + s["nci_cta"]),
            "attributable_to": {"owners_of_the_parent": r2(oci_owners),
                                "non_controlling_interest": r2(s["nci_cta"])}},
        "total_comprehensive_income": r2(s["profit"] + oci_owners + s["nci_cta"]),
        "notes": ["Intercompany management fees (4200, 6300) are eliminated in full (policy 5).",
                  "Northwind India is included from 1 July 2024 at the H2 average rate.",
                  "See consolidated_tb.csv for the source rows of every line."] + _nil_note(nil, coa),
    }


def balance_sheet(s: dict, coa: dict) -> dict:
    def lines(d):
        return [{"account": c, "name": coa[c].name, "amount": r2(v)} for c, v in d.items() if r2(v) != 0]
    nil = [c for d in (s["assets"], s["liabilities"]) for c, v in d.items() if r2(v) == 0]
    return {
        "entity": "Northwind Group", "as_at": "2024-12-31", "currency": "GBP",
        "assets": lines(s["assets"]), "total_assets": r2(s["total_assets"]),
        "liabilities": lines(s["liabilities"]), "total_liabilities": r2(s["total_liabilities"]),
        "net_assets": r2(s["total_assets"] - s["total_liabilities"]),
        "equity": {
            "share_capital": r2(s["sc"]), "retained_earnings": r2(s["re_close"]),
            "translation_reserve": r2(s["tr_close"]),
            "equity_attributable_to_owners_of_the_parent": r2(s["owners"]),
            "non_controlling_interest": r2(s["nci_close"]),
        },
        "total_equity": r2(s["equity"]),
        "check_net_assets_minus_equity": r2(s["total_assets"] - s["total_liabilities"] - s["equity"]),
        "notes": _nil_note(nil, coa),
    }


def changes_in_equity(s: dict, opening: dict[str, Decimal]) -> dict:
    cols = ["share_capital", "retained_earnings", "translation_reserve", "owners_total",
            "non_controlling_interest", "total_equity"]

    def row(label, sc, re_, tr, nci):
        vals = [sc, re_, tr, sc + re_ + tr, nci, sc + re_ + tr + nci]
        return {"line": label, **{c: r2(v) for c, v in zip(cols, vals)}}

    o = opening
    rows = [
        row("Balance at 1 January 2024", o["3100"], o["3200"], o["3300"], o["3400"]),
        row("Profit for the year", ZERO, s["profit_owners"], ZERO, s["profit_nci"]),
        row("Exchange differences on translation", ZERO, ZERO, s["tr_move"], s["nci_cta"]),
        row("Acquisition of Northwind India (NCI at proportionate share of net assets)",
            ZERO, ZERO, ZERO, s["nci_acq"]),
    ]
    close = row("Balance at 31 December 2024", s["sc"], s["re_close"], s["tr_close"], s["nci_close"])
    # The rows must add up to the closing balance before rounding.
    calc = {"sc": o["3100"], "re": o["3200"] + s["profit_owners"], "tr": o["3300"] + s["tr_move"],
            "nci": o["3400"] + s["profit_nci"] + s["nci_cta"] + s["nci_acq"]}
    diffs = {"share_capital": s["sc"] - calc["sc"], "retained_earnings": s["re_close"] - calc["re"],
             "translation_reserve": s["tr_close"] - calc["tr"], "non_controlling_interest": s["nci_close"] - calc["nci"]}
    return {"entity": "Northwind Group", "period": "Year ended 31 December 2024", "currency": "GBP",
            "columns": cols, "rows": rows + [close],
            "unexplained_movement": {k: r2(v) for k, v in diffs.items()},
            "notes": ["Opening balances from prior_year_group.csv.",
                      "Retained earnings include a sub-penny rounding line because prior_year_group.csv "
                      "is stated to 2 decimal places (see eliminations.csv ELIM-EQ-1)."]}
