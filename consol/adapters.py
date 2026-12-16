"""One adapter per ERP export format.

Each adapter checks the header it expects, parses amounts as Decimal and returns
LocalBalance rows with a debit-positive sign convention. Nothing is cleaned by
hand: problems in a row are logged to the IssueLog, never silently fixed.

  US  NetSuite   : account_code, account_name, debit, credit
  UK  Sage 50    : nominal_code, description, cost_centre, txn_currency, txn_amount, balance (signed)
  IN  Tally Prime: ledger_code, ledger_name, period, amount, dr_cr
"""
from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .issues import IssueLog
from .model import LocalBalance, PipelineHalt, src


class AdapterError(PipelineHalt):
    """The file is not in the format this adapter understands. The run halts."""


def read_rows(path: Path, expected_header: list[str]) -> list[tuple[int, dict]]:
    """Read a CSV (CRLF or LF, optional BOM) and return (line_number, row) pairs.

    Codes stay strings so leading zeros (UK '0030') survive.
    """
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [h for h in expected_header if h not in header]
        if missing:
            raise AdapterError(f"{path.name}: missing columns {missing}; got {header}")
        rows = []
        for i, raw in enumerate(reader, start=2):  # line 1 is the header
            row = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
            if not any(row.values()):
                continue
            rows.append((i, row))
        return rows


def parse_amount(text: str, file: str, line: int, field: str, log: IssueLog,
                 blank_ok: bool = False) -> Decimal | None:
    if text == "":
        if blank_ok:
            return None
        log.add("AMOUNT_MISSING", file, line, None, None,
                f"Empty {field}", "blocked", "Row excluded; no value invented.")
        return None
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        log.add("AMOUNT_UNPARSEABLE", file, line, None, None,
                f"Cannot parse {field}={text!r}", "blocked", "Row excluded.")
        return None


def load_us(path: Path, log: IssueLog) -> list[LocalBalance]:
    out = []
    for line, r in read_rows(path, ["account_code", "account_name", "debit", "credit"]):
        dr = parse_amount(r["debit"], path.name, line, "debit", log)
        cr = parse_amount(r["credit"], path.name, line, "credit", log)
        if dr is None or cr is None:
            continue
        out.append(LocalBalance("US", r["account_code"], r["account_name"], dr - cr,
                                src(path.name, line), txn_currency="USD"))
    return out


def load_uk(path: Path, log: IssueLog) -> list[LocalBalance]:
    cols = ["nominal_code", "description", "cost_centre", "txn_currency", "txn_amount", "balance"]
    out = []
    for line, r in read_rows(path, cols):
        bal = parse_amount(r["balance"], path.name, line, "balance", log)
        if bal is None:
            continue
        txn = parse_amount(r["txn_amount"], path.name, line, "txn_amount", log, blank_ok=True)
        out.append(LocalBalance("UK", r["nominal_code"], r["description"], bal,
                                src(path.name, line),
                                txn_currency=r["txn_currency"] or None,
                                txn_amount=txn,
                                cost_centre=r["cost_centre"] or None))
    return out


def load_in(path: Path, log: IssueLog) -> list[LocalBalance]:
    out = []
    for line, r in read_rows(path, ["ledger_code", "ledger_name", "period", "amount", "dr_cr"]):
        amt = parse_amount(r["amount"], path.name, line, "amount", log)
        if amt is None:
            continue
        side = r["dr_cr"].capitalize()
        if side not in ("Dr", "Cr"):
            log.add("DRCR_INVALID", path.name, line, amt, "INR",
                    f"dr_cr must be Dr or Cr, got {r['dr_cr']!r}", "blocked", "Row excluded.")
            continue
        out.append(LocalBalance("IN", r["ledger_code"], r["ledger_name"],
                                amt if side == "Dr" else -amt, src(path.name, line),
                                txn_currency="INR"))
    return out


def load_in_monthly(path: Path, log: IssueLog) -> list[tuple[str, str, Decimal, str]]:
    """India P&L by month: (ledger_code, 'YYYY-MM', debit-positive amount, source)."""
    out = []
    for line, r in read_rows(path, ["ledger_code", "ledger_name", "month", "amount", "dr_cr"]):
        amt = parse_amount(r["amount"], path.name, line, "amount", log)
        if amt is None:
            continue
        side = r["dr_cr"].capitalize()
        if side not in ("Dr", "Cr"):
            log.add("DRCR_INVALID", path.name, line, amt, "INR",
                    f"dr_cr must be Dr or Cr, got {r['dr_cr']!r}", "blocked", "Row excluded.")
            continue
        out.append((r["ledger_code"], r["month"], amt if side == "Dr" else -amt,
                    src(path.name, line)))
    return out


ADAPTERS = {"tb_us.csv": load_us, "tb_uk.csv": load_uk, "tb_in.csv": load_in}
