"""Intercompany matching (policy 5).

intercompany.csv lists each invoice as each entity recorded it. We pair the two
sides by document reference:

  * both sides present       -> check they agree on currency and amount
  * only the issuer recorded -> in transit at year end; the receiving entity
                                books it at the closing rate (policy 5)
  * only the receiver        -> cannot be explained by transit; flagged, not adjusted

The issuer is read from the document reference (INV-<entity>-nnnn). Which group
accounts an intercompany item uses depends on its type; an unknown type halts
the run rather than guessing the accounts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .adapters import read_rows
from .issues import IssueLog
from .reference import PipelineHalt


@dataclass(frozen=True)
class ICType:
    seller_bs: str   # receivable
    seller_pl: str   # income
    buyer_bs: str    # payable
    buyer_pl: str    # expense


IC_TYPES = {"Management fee": ICType("1250", "4200", "2150", "6300")}


@dataclass
class ICDoc:
    doc_ref: str
    issuer: str
    receiver: str
    doc_date: str
    doc_currency: str
    doc_amount: Decimal
    ic_type: ICType
    recorded_by: dict[str, tuple[Decimal, str, str]]   # entity -> (booked_amount, booked_ccy, source)


def load_intercompany(path: Path, entities: set[str], log: IssueLog) -> list[ICDoc]:
    cols = ["reporting_entity", "counterparty", "doc_ref", "doc_date", "doc_currency", "doc_amount",
            "booked_currency", "booked_amount", "description"]
    docs: dict[str, ICDoc] = {}
    for line, r in read_rows(path, cols):
        source = f"{path.name}:L{line}"
        m = re.match(r"^INV-([A-Z]+)-", r["doc_ref"])
        if not m or m.group(1) not in entities:
            raise PipelineHalt(f"{source}: cannot tell which entity issued {r['doc_ref']}")
        issuer = m.group(1)
        if r["description"] not in IC_TYPES:
            raise PipelineHalt(f"{source}: unknown intercompany type {r['description']!r}; "
                               "group accounts for it are not defined")
        rep, cpty = r["reporting_entity"], r["counterparty"]
        receiver = cpty if rep == issuer else rep
        amount = Decimal(r["doc_amount"])
        doc = docs.get(r["doc_ref"])
        if doc is None:
            doc = docs[r["doc_ref"]] = ICDoc(r["doc_ref"], issuer, receiver, r["doc_date"],
                                             r["doc_currency"], amount, IC_TYPES[r["description"]], {})
        elif (doc.doc_currency, doc.doc_amount, doc.doc_date) != (r["doc_currency"], amount, r["doc_date"]):
            log.add("IC_DOC_DISAGREES", path.name, line, amount - doc.doc_amount, r["doc_currency"],
                    f"{r['doc_ref']}: {rep} recorded {r['doc_currency']} {amount} dated {r['doc_date']}, "
                    f"the other side {doc.doc_currency} {doc.doc_amount} dated {doc.doc_date}",
                    "flagged", "Not adjusted; the difference remains visible in the elimination.")
        if rep in doc.recorded_by:
            raise PipelineHalt(f"{source}: {rep} recorded {r['doc_ref']} twice")
        doc.recorded_by[rep] = (Decimal(r["booked_amount"]), r["booked_currency"], source)
    return list(docs.values())
