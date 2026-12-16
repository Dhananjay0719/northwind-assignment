"""Reference data: group chart of accounts, local-to-group mappings, overrides."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .adapters import read_rows


class PipelineHalt(Exception):
    """A problem that makes consolidation impossible without a human decision.

    The run stops, issues.json is still written, and no statements are produced.
    """


@dataclass(frozen=True)
class GroupAccount:
    code: str
    name: str
    account_type: str      # Asset, Liability, Equity, Revenue, Expense
    statement: str         # BS or PL
    cash_flow_category: str
    normal_balance: str    # Debit or Credit
    source: str


@dataclass(frozen=True)
class MapRow:
    local_code: str
    local_name: str
    group_code: str
    source: str


def load_coa(path: Path) -> dict[str, GroupAccount]:
    cols = ["account_code", "account_name", "account_type", "statement",
            "cash_flow_category", "normal_balance"]
    coa = {}
    for line, r in read_rows(path, cols):
        if r["account_code"] in coa:
            raise PipelineHalt(f"{path.name}:L{line} duplicate group account {r['account_code']}")
        coa[r["account_code"]] = GroupAccount(r["account_code"], r["account_name"], r["account_type"],
                                              r["statement"], r["cash_flow_category"],
                                              r["normal_balance"], f"{path.name}:L{line}")
    return coa


def load_map(path: Path) -> dict[str, MapRow]:
    out = {}
    for line, r in read_rows(path, ["local_code", "local_name", "group_code"]):
        if r["local_code"] in out:
            raise PipelineHalt(f"{path.name}:L{line} local code {r['local_code']} mapped twice")
        out[r["local_code"]] = MapRow(r["local_code"], r["local_name"], r["group_code"],
                                      f"{path.name}:L{line}")
    return out


def load_overrides(path: Path) -> dict:
    if not path.exists():
        return {"mapping": [], "journal": []}
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    for kind in ("mapping", "journal"):
        for o in data.get(kind, []):
            for key in ("reason", "approved_by"):
                if not str(o.get(key, "")).strip():
                    raise PipelineHalt(f"overrides.toml: {kind} override {o} has no {key}")
    return {"mapping": data.get("mapping", []), "journal": data.get("journal", [])}
