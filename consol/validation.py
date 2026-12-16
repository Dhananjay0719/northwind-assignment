"""Checks run before any output is written, and an independent recomputation.

Two kinds of check:

1. Integrity checks on the pipeline's own result (TB sums to zero, balance sheet
   balances, equity statement adds up, intercompany accounts are zero after
   elimination, every posting has a source).

2. Independent recomputation. The key figures are recomputed here directly from
   the raw input files with plain arithmetic and closed-form formulas. This code
   shares nothing with the pipeline's translation and elimination code; it only
   takes the list of journal ids the pipeline posted (a decision, not arithmetic).
   If a figure differs by more than half a penny, the run fails.

The translation reserve movement is recomputed from first principles: each
foreign net investment times the change in rate, never as a balancing figure.
"""
from __future__ import annotations

import csv
import json
import re
from decimal import Decimal
from pathlib import Path

HALF_PENNY = Decimal("0.005")


def fixed(x, places: int) -> str:
    """Decimal as fixed-point text; zero is printed without a minus sign."""
    q = Decimal(x).quantize(Decimal(1).scaleb(-places))
    return f"{abs(q) if q == 0 else q:f}"
D = Decimal


def _csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def _rates(data: Path) -> dict[tuple[str, str, str], Decimal]:
    return {(r["base_currency"], r["quote_currency"], r["rate_type"]): D(r["rate"])
            for r in _csv(data / "fx_rates.csv")}


def _acquisition_terms(path: Path) -> tuple[Decimal, Decimal, Decimal]:
    """Consideration (INR), interest acquired (fraction) and net assets at completion (INR).
    Read independently of consol/entities.py, so a parsing error there cannot hide here."""
    text = path.read_text(encoding="utf-8")
    num = lambda pattern: D(re.search(pattern, text, re.MULTILINE).group(1).replace(",", ""))
    return (num(r"Consideration:\*\*\s*INR\s*([\d,]+)"),
            num(r"Interest acquired:\*\*\s*([\d.]+)%") / 100,
            num(r"Net assets at completion\*\*\s*\|\s*\*\*([\d,]+)"))


def recompute(data: Path, posted_ids: set[str], maps: dict[str, dict[str, str]]) -> dict[str, Decimal]:
    """Key group figures from raw files.

    Takes two decisions from the pipeline as given: which journals were posted, and the final
    local -> group mapping for each entity (maps["UK"], maps["IN"]; US uses group codes).
    Everything else is recomputed here.
    """
    fx = _rates(data)
    o, a, c, s = (fx[("GBP", "USD", k)] for k in ("opening", "average", "closing", "spot"))
    C = fx[("GBP", "USD", "closing")] * fx[("USD", "INR", "closing")]
    S = fx[("GBP", "USD", "spot")] * fx[("USD", "INR", "spot")]
    H = fx[("GBP", "USD", "h2_average")] * fx[("USD", "INR", "h2_average")]

    journals = [j for j in json.loads((data / "adjustments.json").read_text())["entries"]
                if j["id"] in posted_ids]
    group = {"US": lambda code: code, "UK": maps["UK"].get, "IN": maps["IN"].get}
    is_pl = lambda g: g is not None and g[0] in "45678"
    is_liab = lambda g: g is not None and g[0] == "2" and g != "2150"   # 2150 is eliminated

    def jsum(entity, pred):     # debit-positive total of posted journal lines on matching group accounts
        return sum((D(l["debit"]) - D(l["credit"]) for j in journals if j["entity"] == entity
                    for l in j["lines"] if pred(group[entity](l["account"]))), D(0))

    def tsum(balances, entity, pred):
        return sum((v for k, v in balances.items() if pred(group[entity](k))), D(0))

    # ---- US (USD)
    us = {r["account_code"]: D(r["debit"]) - D(r["credit"]) for r in _csv(data / "tb_us.csv")}
    us_profit = -(tsum(us, "US", is_pl) + jsum("US", is_pl))
    us_rev = -(us["4100"] + jsum("US", lambda g: g == "4100"))
    us_ic_income = -us["4200"]
    us_na_open = -(us["3100"] + us["3200"])
    inv_uk, inv_in = us["1600"], us["1610"]
    us_liab = -(tsum(us, "US", is_liab) + jsum("US", is_liab))

    # ---- UK (GBP)
    uk_rows = _csv(data / "tb_uk.csv")
    uk = {}
    for r in uk_rows:
        uk[r["nominal_code"]] = uk.get(r["nominal_code"], D(0)) + D(r["balance"])
    pay_row = next(r for r in uk_rows if group["UK"](r["nominal_code"]) == "2150")
    ic = _csv(data / "intercompany.csv")
    uk_refs = {r["doc_ref"] for r in ic if r["reporting_entity"] == "UK"}
    in_transit_usd = sum(D(r["doc_amount"]) for r in ic
                         if r["reporting_entity"] == "US" and r["doc_ref"] not in uk_refs)
    payable_fx_loss = -D(pay_row["txn_amount"]) / c + D(pay_row["balance"])   # increase in the GBP payable
    in_transit_gbp = in_transit_usd / c
    # policy 3: every foreign-currency balance with a given GBP closing rate is retranslated;
    # one without a rate stays at its ledger amount (the pipeline reports it)
    fx_gain, fx_liab = D(0), D(0)
    for r in uk_rows:
        ccy = r["txn_currency"]
        if ccy and ccy != "GBP" and r["txn_amount"] and ("GBP", ccy, "closing") in fx:
            delta = D(r["txn_amount"]) / fx[("GBP", ccy, "closing")] - D(r["balance"])
            fx_gain += delta
            if is_liab(group["UK"](r["nominal_code"])):
                fx_liab -= delta
    uk_profit = -(tsum(uk, "UK", is_pl) + jsum("UK", is_pl)) + fx_gain - in_transit_gbp
    uk_rev = -(tsum(uk, "UK", lambda g: g == "4100") + jsum("UK", lambda g: g == "4100"))
    uk_ic_expense = tsum(uk, "UK", lambda g: g == "6300") + in_transit_gbp
    uk_liab = -(tsum(uk, "UK", is_liab) + jsum("UK", is_liab)) + fx_liab

    # ---- India (INR): post-acquisition P&L from the monthly file (Jul-Dec)
    sgn = lambda r: D(r["amount"]) * (1 if r["dr_cr"] == "Dr" else -1)
    h2 = [r for r in _csv(data / "in_pl_monthly.csv") if r["month"] >= "2024-07"]
    in_profit = -(sum(sgn(r) for r in h2) + jsum("IN", is_pl))
    in_rev = -(sum(sgn(r) for r in h2 if group["IN"](r["ledger_code"]) == "4100")
               + jsum("IN", lambda g: g == "4100"))
    tb_in = {r["ledger_code"]: sgn(r) for r in _csv(data / "tb_in.csv")}
    in_liab = -(tsum(tb_in, "IN", is_liab) + jsum("IN", is_liab))

    # ---- acquisition terms, read from acquisition_note.md here with its own patterns
    consideration, interest, net_assets = _acquisition_terms(data / "acquisition_note.md")
    goodwill_inr = consideration - interest * net_assets
    nci_share = 1 - interest

    # ---- group figures
    revenue = us_rev / a + uk_rev + in_rev / H
    ic_pl_fx = us_ic_income / a - uk_ic_expense             # credited to 7300 on elimination
    # Eliminating intercompany income and expense, with the difference to 7300, leaves profit
    # unchanged, so group profit is the sum of the entities' profits in GBP.
    profit = us_profit / a + uk_profit + in_profit / H
    profit_nci = nci_share * in_profit / H
    in_na_close = net_assets + in_profit
    nci_close = nci_share * in_na_close / C
    goodwill = goodwill_inr / C

    tr_us = (us_na_open * (1 / c - 1 / o) + us_profit * (1 / c - 1 / a)
             - inv_uk * (1 / c - 1 / o) - inv_in * (1 / c - 1 / s))
    # The parent's USD record of the INR consideration is rounded to cents. Eliminating that slightly
    # different amount is a debit to the reserve, so it reduces the movement.
    tr_rounding = -(inv_in / s - consideration / S)
    tr_in_owners = interest * (net_assets * (1 / C - 1 / S) + in_profit * (1 / C - 1 / H))
    tr_goodwill = goodwill_inr * (1 / C - 1 / S)
    tr_move = tr_us + tr_rounding + tr_in_owners + tr_goodwill

    # Opening owners' equity rebuilt from the entity trial balances: US net assets at the opening
    # rate, plus UK equity, less the UK investment at the opening rate. It must agree with
    # prior_year_group.csv, which is stated to the penny.
    uk_equity_open = -(tsum(uk, "UK", lambda g: g in ("3100", "3200")))
    opening_rebuilt = us_na_open / o + uk_equity_open - inv_uk / o
    opening = {r["group_account"]: D(r["amount_gbp"]) for r in _csv(data / "prior_year_group.csv")}
    opening_given = opening["3100"] + opening["3200"] + opening["3300"]
    owners_close = opening_rebuilt + (profit - profit_nci) + tr_move
    equity = owners_close + nci_close
    liabilities = us_liab / c + uk_liab + in_liab / C

    return {"group_revenue": revenue, "group_profit": profit, "profit_owners": profit - profit_nci,
            "profit_nci": profit_nci, "nci_closing": nci_close, "goodwill_closing": goodwill,
            "translation_reserve_movement": tr_move, "total_equity": equity,
            "total_assets": equity + liabilities, "ic_pl_fx_to_7300": ic_pl_fx,
            "opening_equity_vs_prior_year_file": opening_rebuilt - opening_given,
            "ic_in_transit_gbp": in_transit_gbp, "ic_payable_retranslation": payable_fx_loss}


def integrity_checks(res, s: dict, soce: dict) -> list[dict]:
    tb = s["tb"]
    checks = []

    def check(name, value, detail=""):
        checks.append({"check": name, "difference": fixed(value, 9), "passed": abs(value) <= HALF_PENNY,
                       "detail": detail})

    check("consolidated trial balance sums to zero", sum(tb.values(), Decimal(0)))
    check("balance sheet balances (assets - liabilities - equity)",
          s["total_assets"] - s["total_liabilities"] - s["equity"])
    for acct in ("1250", "2150", "4200", "6300", "1600", "1610"):
        check(f"account {acct} is zero after elimination", tb.get(acct, Decimal(0)))
    for col, v in soce["unexplained_movement"].items():
        check(f"changes in equity adds up: {col}", Decimal(str(v)))
    for e in res.eliminations:
        check(f"{e['ref']} balances", sum((l[2] for l in e["lines"]), Decimal(0)))
    unsourced = [p for p in res.postings if not p.sources]
    check("every posting has at least one source row", Decimal(len(unsourced)))
    return checks


def compare(ours: dict[str, Decimal], independent: dict[str, Decimal]) -> list[dict]:
    out = []
    for key, theirs in independent.items():
        mine = ours.get(key)
        if mine is None:
            continue
        diff = mine - theirs
        out.append({"figure": key, "pipeline": fixed(mine, 6), "independent": fixed(theirs, 6),
                    "difference": fixed(diff, 9), "passed": abs(diff) <= HALF_PENNY})
    return out
