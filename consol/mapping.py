"""Local account -> group account mapping, with checks that catch wrong mappings.

A mapping file is data, so it can be wrong. Before any balance is mapped we
check every mapping row:

  1. The group code exists in the group chart of accounts.            (else halt)
  2. The local account's type, where the ERP's numbering tells us it,
     agrees with the group account's type. (Sage 50 nominal ranges.)  (else flag)
  3. The local account's name, when it exactly names a group account,
     is mapped to that account.                                       (else flag)

A suspect mapping is used as given and flagged, unless overrides.toml holds a
human decision for it, which is applied and logged as "assumed". An override
whose expectation no longer matches the file is stale and is not applied.
"""
from __future__ import annotations

import re

from .issues import IssueLog
from .model import GroupLine
from .reference import GroupAccount, MapRow, PipelineHalt

OVERRIDES_FILE = "overrides.toml"


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower().replace("&", "and")).strip()


def sage_range_type(code: str) -> str | None:
    """Sage 50 UK default nominal ranges -> broad account class."""
    if not code.isdigit():
        return None
    n = int(code)
    if n < 1000:
        return "Asset"          # fixed assets 0010-0999
    if n < 2000:
        return "Asset"          # current assets
    if n < 3000:
        return "Liability"
    if n < 4000:
        return "Equity"
    return "PL"


ERP_TYPE_RULES = {"UK": sage_range_type}


def _type_agrees(local_class: str, acct: GroupAccount) -> bool:
    if local_class == "PL":
        return acct.statement == "PL"
    return acct.account_type == local_class


class Mapper:
    def __init__(self, entity: str, rows: dict[str, MapRow] | None,
                 coa: dict[str, GroupAccount], overrides: list[dict], log: IssueLog,
                 map_file: str | None):
        self.entity = entity
        self.coa = coa
        self.log = log
        self.map_file = map_file
        self.identity = rows is None            # US books use group codes directly
        self.table: dict[str, tuple[str, list[str]]] = {}
        self.issues_by_code: dict = {}          # local code -> Issue, so amounts can be filled in later
        if rows is not None:
            self._build(rows, [o for o in overrides if o.get("entity") == entity])

    def _build(self, rows: dict[str, MapRow], overrides: list[dict]) -> None:
        by_code = {o["local_code"]: o for o in overrides}
        names = {_norm(a.name): a for a in self.coa.values()}
        type_rule = ERP_TYPE_RULES.get(self.entity)

        for code, row in rows.items():
            line = int(row.source.rsplit(":L", 1)[1])
            if row.group_code not in self.coa:
                raise PipelineHalt(f"{row.source}: {self.entity} {code} maps to group account "
                                   f"{row.group_code}, which is not in the group chart of accounts")
            target = self.coa[row.group_code]
            problems = []
            if type_rule and (cls := type_rule(code)) and not _type_agrees(cls, target):
                problems.append(f"local code {code} is a {cls} account by the ERP's numbering, "
                                f"but is mapped to {target.code} {target.name} ({target.account_type}, {target.statement})")
            named = names.get(_norm(row.local_name))
            if named and named.code != row.group_code:
                problems.append(f"local name '{row.local_name}' is exactly group account "
                                f"{named.code} {named.name}, but is mapped to {target.code} {target.name}")

            chosen, sources = row.group_code, [row.source]
            ovr = by_code.pop(code, None)
            if ovr is not None:
                if ovr.get("expect_group_code") != row.group_code:
                    self.log.add("OVERRIDE_STALE", OVERRIDES_FILE, None, None, None,
                                 f"Mapping override for {self.entity} {code} expects group code "
                                 f"{ovr.get('expect_group_code')} but {row.source} now says {row.group_code}",
                                 "flagged", "Override not applied; mapping file used as given.")
                elif ovr["group_code"] not in self.coa:
                    raise PipelineHalt(f"overrides.toml: {self.entity} {code} -> {ovr['group_code']} "
                                       "is not in the group chart of accounts")
                else:
                    chosen = ovr["group_code"]
                    sources = [row.source, f"{OVERRIDES_FILE}:mapping {self.entity} {code}"]
                    self.issues_by_code[code] = self.log.add("MAPPING_OVERRIDDEN", self.map_file, line, None, None,
                                 f"{self.entity} {code} {row.local_name}: mapped to {chosen} "
                                 f"instead of {row.group_code}. " + "; ".join(problems),
                                 "assumed", f"Approved by {ovr['approved_by']}: {ovr['reason']}")
                    problems = []
            if problems:
                self.issues_by_code[code] = self.log.add("MAPPING_SUSPECT", self.map_file, line, None, None,
                             f"{self.entity} {code}: " + "; ".join(problems),
                             "flagged", "Mapping used as given; add an override to change it.")
            self.table[code] = (chosen, sources)

        for code, ovr in by_code.items():
            self.log.add("OVERRIDE_STALE", OVERRIDES_FILE, None, None, None,
                         f"Mapping override for {self.entity} {code}: code not in {self.map_file}",
                         "flagged", "Override not applied.")

    def resolve(self, local_code: str) -> tuple[str, list[str]] | None:
        """Group code and the mapping rows/overrides that justify it, or None if unmapped."""
        if self.identity:
            return (local_code, []) if local_code in self.coa else None
        return self.table.get(local_code)


def map_balances(balances: list, mapper: Mapper, tb_file: str, currency: str) -> list[GroupLine]:
    """Map an entity's trial balance to group accounts. An unmapped TB row halts the run:
    there is no defensible place to put the money without a human decision."""
    out = []
    for b in balances:
        hit = mapper.resolve(b.local_code)
        if hit is None:
            raise PipelineHalt(f"{b.source}: {b.entity} account {b.local_code} {b.local_name} "
                               f"has no mapping to a group account")
        group_code, map_sources = hit
        out.append(GroupLine(b.entity, group_code, b.amount, currency, [b.source, *map_sources],
                             f"{b.local_code} {b.local_name}" + (f" [{b.cost_centre}]" if b.cost_centre else "")))
        if (issue := mapper.issues_by_code.get(b.local_code)) is not None:
            issue.amount = (issue.amount or 0) + b.amount
            issue.currency = currency
    return out
