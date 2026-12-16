"""Entity master data and the India acquisition terms.

The acquisition note is Markdown written by people. We read exactly five facts
from it with fixed patterns and cross-check them against the other inputs. If a
pattern does not match, the run halts: we do not guess what the note meant.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .adapters import read_rows
from .reference import PipelineHalt


@dataclass(frozen=True)
class Entity:
    id: str
    name: str
    currency: str
    ownership: Decimal          # 1 for the parent
    acquired: date | None
    tb_file: str
    source: str


def load_entities(path: Path) -> dict[str, Entity]:
    cols = ["entity_id", "legal_name", "functional_currency", "ownership_pct", "acquisition_date", "tb_file"]
    out = {}
    for line, r in read_rows(path, cols):
        pct = Decimal(r["ownership_pct"]) / 100 if r["ownership_pct"] else Decimal(1)
        acq = date.fromisoformat(r["acquisition_date"]) if r["acquisition_date"] else None
        out[r["entity_id"]] = Entity(r["entity_id"], r["legal_name"], r["functional_currency"], pct, acq,
                                     r["tb_file"], f"{path.name}:L{line}")
    return out


@dataclass(frozen=True)
class Acquisition:
    completion: date
    interest: Decimal
    consideration: Decimal
    share_capital: Decimal
    reserves_opening: Decimal
    pre_acq_profit: Decimal
    net_assets: Decimal
    sources: dict[str, str]


_PATTERNS = {
    "completion": r"\*\*Completion date:\*\*\s*(.+)",
    "interest": r"\*\*Interest acquired:\*\*\s*([\d.]+)%",
    "consideration": r"\*\*Consideration:\*\*\s*INR\s*([\d,]+)",
    "share_capital": r"^\|\s*Equity share capital\s*\|\s*([\d,]+)\s*\|",
    "reserves_opening": r"^\|\s*Reserves and surplus at 1 April 2024\s*\|\s*([\d,]+)\s*\|",
    "pre_acq_profit": r"^\|\s*Profit for 1 April to 30 June 2024\s*\|\s*([\d,]+)\s*\|",
    "net_assets": r"^\|\s*\*\*Net assets at completion\*\*\s*\|\s*\*\*([\d,]+)\*\*\s*\|",
}


def load_acquisition(path: Path) -> Acquisition:
    lines = path.read_text(encoding="utf-8").splitlines()
    found, sources = {}, {}
    for key, pat in _PATTERNS.items():
        for n, text in enumerate(lines, start=1):
            m = re.search(pat, text.strip())
            if m:
                found[key], sources[key] = m.group(1).strip(), f"{path.name}:L{n}"
                break
        else:
            raise PipelineHalt(f"{path.name}: cannot find '{key}' in the acquisition note")
    num = {k: Decimal(v.replace(",", "")) for k, v in found.items() if k != "completion"}
    completion = datetime.strptime(found["completion"], "%d %B %Y").date()
    acq = Acquisition(completion, num["interest"] / 100, num["consideration"], num["share_capital"],
                      num["reserves_opening"], num["pre_acq_profit"], num["net_assets"], sources)
    if acq.share_capital + acq.reserves_opening + acq.pre_acq_profit != acq.net_assets:
        raise PipelineHalt(f"{path.name}: net assets do not add up "
                           f"({acq.share_capital} + {acq.reserves_opening} + {acq.pre_acq_profit} "
                           f"!= {acq.net_assets})")
    return acq
