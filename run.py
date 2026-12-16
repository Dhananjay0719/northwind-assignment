"""Consolidate Northwind Group for FY2024 and write every output to ./output.

    python3 run.py [--data DIR] [--overrides FILE] [--out DIR]

Exit codes: 0 all checks passed, outputs written; 1 a validation check failed, so no
statements were written (fail closed); 2 the run halted on a problem that needs a human;
3 an unexpected error (a defect), also failing closed; 4 Python is older than 3.11
(nothing is run or written).
In cases 1 to 3 only issues.json, the control figures (all null, with the reason) and,
for 1, validation_report.json are written.
"""
from __future__ import annotations

import sys

MIN_PYTHON = (3, 11)   # tomllib (overrides.toml) is in the standard library from 3.11


def python_problem(version=sys.version_info):
    """A plain message if this Python is too old, else None. Checked before any project
    import, so an old Python gets this sentence instead of an ImportError."""
    if tuple(version[:2]) < MIN_PYTHON:
        return (f"Needs Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or later, you're on "
                f"{version[0]}.{version[1]}. Run it with a newer python3 (see README).")
    return None


if __name__ == "__main__" and python_problem():
    print(python_problem(), file=sys.stderr)
    sys.exit(4)

import argparse  # noqa: E402  (after the version check on purpose)
import csv  # noqa: E402
import json  # noqa: E402
import traceback  # noqa: E402
from collections import Counter, defaultdict  # noqa: E402
from decimal import Decimal  # noqa: E402
from pathlib import Path  # noqa: E402

from consol import statements as st  # noqa: E402
from consol.model import ZERO  # noqa: E402
from consol.pipeline import Consolidation, PipelineHalt  # noqa: E402
from consol.validation import compare, integrity_checks, recompute  # noqa: E402

ROOT = Path(__file__).resolve().parent
BUNDLE = "NWG-D0BC"
CONTROL_FILE = "control_figures_db.json"
CONTROL_KEYS = ["group_revenue", "group_profit", "profit_owners", "profit_nci", "nci_closing",
                "goodwill_closing", "translation_reserve_movement", "total_assets", "total_equity",
                "intercompany_difference", "sgd_bank_gbp", "journals"]


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, default=str) + "\n", encoding="utf-8")


def fmt(x) -> str:
    return "" if x is None else f"{st.r2(x):.2f}"


def write_consolidated_tb(out: Path, res, tb: dict) -> None:
    sources, counts = defaultdict(set), Counter()
    for p in res.postings:
        sources[p.account].update(p.sources)
        counts[p.account] += 1
    with (out / "consolidated_tb.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["account_code", "account_name", "account_type", "statement", "debit_gbp", "credit_gbp",
                    "balance_gbp", "postings", "source_rows"])
        for code, acct in res.coa.items():
            bal = tb.get(code, ZERO)
            w.writerow([code, acct.name, acct.account_type, acct.statement,
                        fmt(bal) if bal > 0 else "0.00", fmt(-bal) if bal < 0 else "0.00", fmt(bal),
                        counts[code], " | ".join(sorted(sources[code]))])
        total = sum(tb.values(), ZERO)
        w.writerow(["TOTAL", "", "", "", "", "", fmt(total), sum(counts.values()), ""])
    # Every posting behind every balance: the audit trail from statement line to source row.
    with (out / "consolidated_tb_detail.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["account_code", "step", "ref", "entity", "amount_functional", "currency", "rate",
                    "rate_basis", "amount_gbp", "amount_gbp_full_precision", "source_rows", "note"])
        for p in sorted(res.postings, key=lambda p: (p.account, p.entity, p.step, p.ref)):
            w.writerow([p.account, p.step, p.ref, p.entity, "" if p.amount_fc is None else str(p.amount_fc),
                        p.currency, "" if p.rate is None else str(p.rate), p.rate_note, fmt(p.gbp),
                        str(p.gbp), " | ".join(p.sources), p.note])


def write_eliminations(out: Path, res) -> None:
    with (out / "eliminations.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["elimination", "description", "line", "entity", "account_code", "account_name",
                    "debit_gbp", "credit_gbp", "source_rows_eliminated", "note"])
        for e in res.eliminations:
            for n, (entity, acct, gbp, srcs, note) in enumerate(e["lines"], 1):
                w.writerow([e["ref"], e["description"], n, entity, acct, res.coa[acct].name,
                            fmt(gbp) if gbp > 0 else "0.00", fmt(-gbp) if gbp < 0 else "0.00",
                            " | ".join(srcs), note])
        for p in res.postings:
            if p.step == "NCI":
                w.writerow([p.ref, "Profit attributable to non-controlling interest", "", p.entity, p.account,
                            res.coa[p.account].name, fmt(p.gbp) if p.gbp > 0 else "0.00",
                            fmt(-p.gbp) if p.gbp < 0 else "0.00", " | ".join(p.sources), p.note])


def write_journals(out: Path, res) -> None:
    with (out / "journals.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "entity", "date", "description", "total_debit", "total_credit", "status",
                    "reasons", "source"])
        for j in res.journals:
            w.writerow([j.id, j.entity, j.date, j.description, j.total_debit, j.total_credit, j.status,
                        " | ".join(j.reasons), f"adjustments.json:L{j.line}"])


def money(x) -> str:
    return f"{st.r2(x):,.2f}"


def control_figures(cons, res, s: dict) -> dict:
    """Exactly the 12 keys from the brief. A figure is a number; a figure that cannot be
    determined is {"value": null, "reason": ...}. All text is built from this run's values."""
    jc = Counter(j.status for j in res.journals)
    ic_transit = sum((t["amount_fc"] for t in cons.ic_in_transit), ZERO)
    payable_fx = -sum((i.get("diff", ZERO) for i in cons.fx_items if i["account"] == "2150"), ZERO)
    ic = res.facts.get("ic_difference")
    if ic:
        causes = "; ".join(f"{ref} GBP {money(amt)}: {note}" for ref, amt, note in ic["causes"])
        explanation = (f"{ic['seller']} receivable from {ic['buyer']} GBP {money(ic['receivable'])} at the closing "
                       f"rate vs {ic['buyer']} payable as booked GBP {money(ic['booked_payable'])}: difference GBP "
                       f"{money(ic['before'])}. Resolved by {causes}. Remaining: GBP {money(ic['remaining'])}.")
    else:
        explanation = "No intercompany balances."

    sgd = [i for i in cons.fx_items if i["balance"].txn_currency == "SGD"]
    if sgd and sgd[0]["closing_fc"] is not None:
        sgd_value = st.r2(sgd[0]["closing_fc"])
    elif sgd:
        b = sgd[0]["balance"]
        given = sorted({k for (base, quote, k) in cons.rates.table if {base, quote} == {"GBP", "SGD"}})
        sgd_value = {"value": None, "reason": (
            f"fx_rates.csv has no GBP/SGD closing rate (given for GBP/SGD: {', '.join(given) or 'none'}) and no "
            f"two closing rates to derive one (policy 2). Policy 3 requires the closing rate, so the balance "
            f"cannot be translated; no other rate type and no outside rate is used. The UK ledger carries GBP "
            f"{money(b.amount)} for SGD {money(b.txn_amount)} (implied {b.txn_amount / b.amount:.4f} SGD per GBP, "
            f"matching no given rate). total_assets and total_equity include the balance at that ledger amount; "
            f"see issues.json FX_RATE_MISSING.")}
    else:
        sgd_value = {"value": None, "reason": "The UK trial balance has no SGD balance."}

    return {
        "group_revenue": st.r2(s["revenue"]),
        "group_profit": st.r2(s["profit"]),
        "profit_owners": st.r2(s["profit_owners"]),
        "profit_nci": st.r2(s["profit_nci"]),
        "nci_closing": st.r2(s["nci_close"]),
        "goodwill_closing": st.r2(res.facts["goodwill_closing"]),
        "translation_reserve_movement": st.r2(s["tr_move"]),
        "total_assets": st.r2(s["total_assets"]),
        "total_equity": st.r2(s["equity"]),
        "intercompany_difference": {
            "total": st.r2(ic_transit + payable_fx),
            "causes": {
                "invoice_in_transit": st.r2(ic_transit),
                "uk_payable_not_retranslated_at_closing": st.r2(payable_fx),
            },
            "explanation": explanation,
            "income_expense_fx_to_7300": st.r2(res.facts["ic_pl_fx_to_7300"]),
            "income_expense_note": ("On eliminating management fees, the seller's income at its average rate "
                                    "and the buyer's expense at booked rates differ by this amount; credited "
                                    "to 7300 (policy 5). Not part of the balance difference above."),
        },
        "sgd_bank_gbp": sgd_value,
        "journals": {"posted": jc["posted"], "rejected": jc["rejected"], "held": jc["held"]},
    }


OUTPUT_FILES = ["consolidated_tb.csv", "consolidated_tb_detail.csv", "balance_sheet.json", "profit_and_loss.json",
                "changes_in_equity.json", "eliminations.csv", "journals.csv", "issues.json", CONTROL_FILE,
                "validation_report.json"]


def clear_outputs(out: Path) -> None:
    """Remove this program's outputs from a previous run, so a failed run can never leave
    old statements behind that look current. Other files in the folder are not touched."""
    for name in OUTPUT_FILES:
        (out / name).unlink(missing_ok=True)


def null_control_figures(reason: str) -> dict:
    return {k: {"value": None, "reason": reason} for k in CONTROL_KEYS}


def halt(out: Path, log, message: str) -> int:
    log.add("RUN_HALTED", "", None, None, None, message, "blocked",
            "No statements produced. Resolve the problem (input or overrides.toml) and rerun.")
    write_json(out / "issues.json", {"bundle_id": BUNDLE, "status": "halted", "issues": log.to_json()})
    write_json(out / CONTROL_FILE, null_control_figures(f"Run halted: {message}"))
    print(f"HALTED: {message}", file=sys.stderr)
    return 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    ap.add_argument("--overrides", type=Path, default=ROOT / "overrides.toml")
    ap.add_argument("--out", type=Path, default=ROOT / "output")
    args = ap.parse_args(argv)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    clear_outputs(out)

    cons = Consolidation(args.data, args.overrides)
    try:
        res = cons.run()
    except PipelineHalt as exc:
        return halt(out, cons.log, str(exc))
    except Exception as exc:   # a defect or an input we did not anticipate: still fail closed
        traceback.print_exc()
        halt(out, cons.log, f"unexpected error ({type(exc).__name__}: {exc}); this is a defect to fix")
        return 3

    opening = {k: v[0] for k, v in cons.opening_equity.items()}
    s = st.build(res, opening)
    pl, bs, soce = st.profit_and_loss(s, res.coa), st.balance_sheet(s, res.coa), st.changes_in_equity(s, opening)

    # ---- checks before output
    maps = {e: {code: m.resolve(code)[0] for code in m.table} for e, m in cons.mappers.items() if not m.identity}
    independent = recompute(args.data, {j.id for j in res.journals if j.status == "posted"}, maps)
    ours = {"group_revenue": s["revenue"], "group_profit": s["profit"], "profit_owners": s["profit_owners"],
            "profit_nci": s["profit_nci"], "nci_closing": s["nci_close"],
            "goodwill_closing": res.facts["goodwill_closing"], "translation_reserve_movement": s["tr_move"],
            "total_equity": s["equity"], "total_assets": s["total_assets"],
            "ic_pl_fx_to_7300": res.facts["ic_pl_fx_to_7300"],
            "ic_in_transit_gbp": sum((t["amount_fc"] for t in cons.ic_in_transit), ZERO),
            "ic_payable_retranslation": -sum((i.get("diff", ZERO) for i in cons.fx_items
                                              if i["account"] == "2150"), ZERO),
            "opening_equity_vs_prior_year_file": ZERO}
    report = {"integrity": integrity_checks(res, s, soce), "independent_recomputation": compare(ours, independent)}
    failed = [c for group in report.values() for c in group if not c["passed"]]
    report["passed"] = not failed

    actions = Counter(i.action for i in res.log.items)
    if failed:
        # Fail closed: no statements, no trial balance, no figures. Only the evidence.
        names = ", ".join(c.get("check") or c.get("figure") for c in failed)
        res.log.add("VALIDATION_FAILED", "", None, None, None, f"Checks failed: {names}", "blocked",
                    "No statements written. See validation_report.json.")
        write_json(out / "issues.json", {"bundle_id": BUNDLE, "status": "validation_failed",
                                         "summary": dict(Counter(i.action for i in res.log.items)),
                                         "issues": res.log.to_json()})
        write_json(out / "validation_report.json", report)
        write_json(out / CONTROL_FILE, null_control_figures(f"Validation failed ({names}); figures withheld."))
        for c in failed:
            print(f"FAILED: {c.get('check') or c.get('figure')}: {c['difference']}", file=sys.stderr)
        print("No statements written (fail closed). See validation_report.json.", file=sys.stderr)
        return 1

    # ---- outputs (only reached when every check passed)
    write_consolidated_tb(out, res, s["tb"])
    write_json(out / "balance_sheet.json", bs)
    write_json(out / "profit_and_loss.json", pl)
    write_json(out / "changes_in_equity.json", soce)
    write_eliminations(out, res)
    write_journals(out, res)
    write_json(out / "issues.json", {"bundle_id": BUNDLE, "status": "completed",
                                     "summary": dict(actions), "issues": res.log.to_json()})
    cf = control_figures(cons, res, s)
    assert list(cf) == CONTROL_KEYS, "control figures must use exactly the brief's 12 keys"
    write_json(out / CONTROL_FILE, cf)
    write_json(out / "validation_report.json", report)

    print(f"Outputs written to {out}")
    print(f"  issues: {dict(actions)}; journals: {dict(Counter(j.status for j in res.journals))}")
    print(f"  checks: {sum(c['passed'] for g in ('integrity', 'independent_recomputation') for c in report[g])} passed, "
          f"0 failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
