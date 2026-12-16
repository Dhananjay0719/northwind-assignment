"""Core record types shared by every pipeline stage.

Every amount in the pipeline is a Decimal (never a float) and carries the list of
source rows it came from, so any figure on the statements can be traced back to
a file and line number.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, getcontext

# Full precision for intermediate steps; rounding happens only at output (policy 7).
getcontext().prec = 40

ZERO = Decimal("0")
CENT = Decimal("0.01")


class PipelineHalt(Exception):
    """A problem that makes consolidation impossible without a human decision.

    The run stops, issues.json is still written, and no statements are produced.
    """


def src(file: str, line: int) -> str:
    """Canonical source reference, e.g. 'tb_uk.csv:L5' (line 1 is the header)."""
    return f"{file}:L{line}"


@dataclass(frozen=True)
class LocalBalance:
    """One trial-balance row as exported by an entity's ERP, normalised.

    amount is in the entity's functional currency, debit positive / credit negative.
    """
    entity: str
    local_code: str
    local_name: str
    amount: Decimal
    source: str
    txn_currency: str | None = None   # currency of the underlying item, if the ERP gives it
    txn_amount: Decimal | None = None  # amount in that currency, signed like `amount`
    cost_centre: str | None = None


@dataclass
class GroupLine:
    """A balance on a group account, in a stated currency, with its provenance."""
    entity: str
    account: str
    amount: Decimal
    currency: str
    sources: list[str] = field(default_factory=list)
    note: str = ""
