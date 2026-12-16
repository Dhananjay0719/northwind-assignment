"""Issue register: every problem the pipeline finds, and what it did about it.

Actions follow the brief, and say what happened to the amount in the figures,
whoever made the decision (a rule or a person; the detail says which):
  blocked - kept out of the figures (e.g. every rejected or held journal)
  assumed - included on a stated assumption (e.g. a mapping override, an in-transit item)
  flagged - included as given, reported for a human to look at
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from decimal import ROUND_HALF_UP, Decimal

ACTIONS = {"blocked", "assumed", "flagged"}


@dataclass
class Issue:
    code: str            # stable machine id, e.g. JOURNAL_UNBALANCED
    file: str
    line: int | None
    amount: Decimal | None
    currency: str | None
    description: str
    action: str
    detail: str = ""

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"unknown action {self.action!r}")

    def to_json(self) -> dict:
        d = asdict(self)
        d["amount"] = None if self.amount is None else float(
            Decimal(self.amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) + 0.0
        return d


class IssueLog:
    def __init__(self) -> None:
        self.items: list[Issue] = []

    def add(self, code: str, file: str, line: int | None, amount: Decimal | None,
            currency: str | None, description: str, action: str, detail: str = "") -> Issue:
        issue = Issue(code, file, line, amount, currency, description, action, detail)
        self.items.append(issue)
        return issue

    def by_code(self, code: str) -> list[Issue]:
        return [i for i in self.items if i.code == code]

    def to_json(self) -> list[dict]:
        return [{"id": f"ISS-{n:03d}", **i.to_json()} for n, i in enumerate(self.items, 1)]
