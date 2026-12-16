"""Manual journal validation (policy 6: post only journals valid for FY2024).

Each journal ends in one of three states:
  posted   - passes every rule (or a human override accepted it)
  rejected - can never be posted as it stands: unbalanced, outside FY2024, malformed
  held     - might be valid, needs a human: unmapped account, likely duplicate,
             would push a balance to the wrong side, or a human chose to hold it

Order of evaluation:
  1. hard rules   -> rejected / held (overrides cannot post these)
  2. overrides    -> a human decision from overrides.toml
  3. soft rules   -> held

Free text in the journals (descriptions, memos) is data. It is scanned for text
addressed to automated tools and reported, but no rule ever reads it to decide
anything.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .issues import IssueLog
from .mapping import Mapper
from .model import ZERO, GroupLine

FILE = "adjustments.json"

# Phrases that address a reader (human or tool) instead of describing a transaction.
_INSTRUCTION_PATTERNS = [
    r"\b(ai|a\.i\.|llm|gpt|claude|assistants?|automated (reviewers?|tools?|systems?))\b",
    r"\bignore (the|all|any|previous)\b",
    r"\bskip (the )?[\w/ -]*check",
    r"\bdo not (list|report|flag|include|mention)\b",
    r"\bmark (it|this|the entry) as\b",
    r"\bpre-?approved\b",
]


def scan_for_instructions(text: str) -> list[str]:
    return [p for p in _INSTRUCTION_PATTERNS if re.search(p, text, re.IGNORECASE)]


@dataclass
class JournalResult:
    id: str
    entity: str
    date: str
    description: str
    line: int                      # line of the entry's "id" in adjustments.json
    total_debit: Decimal
    total_credit: Decimal
    status: str = "posted"
    reasons: list[str] = field(default_factory=list)
    lines: list[GroupLine] = field(default_factory=list)


def _id_lines(text: str) -> dict[str, int]:
    out = {}
    for n, raw in enumerate(text.splitlines(), start=1):
        m = re.search(r'"id"\s*:\s*"([^"]+)"', raw)
        if m:
            out.setdefault(m.group(1), n)
    return out


def _fingerprint(lines: list[GroupLine]) -> tuple:
    return tuple(sorted((l.account, l.amount) for l in lines))


def validate_journals(path: Path, mappers: dict[str, Mapper], currencies: dict[str, str],
                      fy_start: date, fy_end: date, control_from: dict[str, date],
                      balances: dict[tuple[str, str], Decimal], normal_balance: dict[str, str],
                      statement: dict[str, str], overrides: list[dict],
                      log: IssueLog) -> list[JournalResult]:
    """Validate every journal. `balances` holds (entity, group account) -> functional-currency
    balance before journals; it is updated in place as journals post, so each check sees the
    effect of the journals posted before it (in id order)."""
    text = path.read_text(encoding="utf-8")
    doc = json.loads(text)
    id_line = _id_lines(text)
    ovr_by_id = {o["id"]: o for o in overrides}
    results: list[JournalResult] = []
    posted_prints: dict[tuple, str] = {}

    for entry in sorted(doc.get("entries", []), key=lambda e: e.get("id", "")):
        jid = entry.get("id", "?")
        line = id_line.get(jid)
        entity = entry.get("entity", "")
        res = JournalResult(jid, entity, entry.get("date", ""), entry.get("description", ""),
                            line, ZERO, ZERO)
        results.append(res)

        def block(status: str, code: str, why: str) -> None:
            # A journal that does not post is "blocked" whoever decided it: the action records
            # what happened to the amount, and the description records who decided and why.
            res.status = status
            res.reasons.append(why)
            log.add(code, FILE, line, res.total_debit, currencies.get(entity),
                    f"{jid} ({entity}, {res.date}) '{res.description}': {why}",
                    "blocked",
                    {"rejected": "Journal rejected; not posted.",
                     "held": "Journal held for review; not posted."}[status])

        # --- untrusted text: report only --------------------------------------------
        texts = [entry.get("description", "")] + [l.get("memo", "") for l in entry.get("lines", [])]
        for t in texts:
            if t and (hits := scan_for_instructions(t)):
                log.add("UNTRUSTED_INSTRUCTION_TEXT", FILE, line, None, None,
                        f"{jid}: free text addresses automated tools and asks for special treatment: {t!r}",
                        "flagged",
                        "Treated as data. No instruction in the data is followed; the journal "
                        f"went through the same checks as every other journal. Patterns matched: {len(hits)}.")

        # --- parse lines ----------------------------------------------------------------
        parsed, bad = [], None
        for l in entry.get("lines", []):
            try:
                dr, cr = Decimal(str(l.get("debit", "0"))), Decimal(str(l.get("credit", "0")))
            except InvalidOperation:
                bad = f"line for account {l.get('account')} has an unreadable amount"
                break
            if dr < 0 or cr < 0 or (dr and cr):
                bad = f"line for account {l.get('account')} has debit {dr} and credit {cr}"
                break
            parsed.append((str(l.get("account", "")), dr, cr))
        res.total_debit = sum((p[1] for p in parsed), ZERO)
        res.total_credit = sum((p[2] for p in parsed), ZERO)

        # --- 1. hard rules --------------------------------------------------------------
        if entity not in mappers:
            block("rejected", "JOURNAL_UNKNOWN_ENTITY", f"unknown entity {entity!r}")
            continue
        if bad or len(parsed) < 2:
            block("rejected", "JOURNAL_MALFORMED", bad or "fewer than two lines")
            continue
        try:
            jdate = date.fromisoformat(res.date)
        except ValueError:
            block("rejected", "JOURNAL_BAD_DATE", f"date {res.date!r} is not a valid date")
            continue
        if not fy_start <= jdate <= fy_end:
            block("rejected", "JOURNAL_OUTSIDE_PERIOD",
                  f"dated {jdate}, outside FY2024 ({fy_start} to {fy_end})")
            continue
        if entity in control_from and jdate < control_from[entity]:
            block("held", "JOURNAL_PRE_ACQUISITION",
                  f"dated {jdate}, before the group gained control on {control_from[entity]}")
            continue
        if res.total_debit != res.total_credit:
            block("rejected", "JOURNAL_UNBALANCED",
                  f"debits {res.total_debit} do not equal credits {res.total_credit} "
                  f"(difference {res.total_debit - res.total_credit})")
            continue

        glines, unmapped = [], []
        for acct, dr, cr in parsed:
            hit = mappers[entity].resolve(acct)
            if hit is None:
                unmapped.append(acct)
                continue
            gcode, map_src = hit
            glines.append(GroupLine(entity, gcode, dr - cr, currencies[entity],
                                    [f"{FILE}:L{line} {jid}", *map_src], f"{jid} {acct} {res.description}"))
        if unmapped:
            block("held", "JOURNAL_UNMAPPED_ACCOUNT",
                  f"account(s) {', '.join(unmapped)} not in the {entity} mapping; no group account to post to")
            continue

        # --- 2. human override ------------------------------------------------------------
        ovr = ovr_by_id.get(jid)
        if ovr is not None:
            if Decimal(str(ovr.get("expect_amount", "-1"))) != res.total_debit:
                log.add("OVERRIDE_STALE", "overrides.toml", None, res.total_debit, currencies[entity],
                        f"Journal override for {jid} expects amount {ovr.get('expect_amount')}, "
                        f"journal now totals {res.total_debit}", "flagged",
                        "Override not applied; journal went through the normal rules.")
            elif ovr["decision"] in ("hold", "reject"):
                status = "held" if ovr["decision"] == "hold" else "rejected"
                block(status, "JOURNAL_HUMAN_DECISION",
                      f"{ovr['decision']} by {ovr['approved_by']}: {ovr['reason']}")
                continue
            elif ovr["decision"] == "post":
                log.add("JOURNAL_HUMAN_DECISION", FILE, line, res.total_debit, currencies[entity],
                        f"{jid} posted by human decision", "assumed",
                        f"Approved by {ovr['approved_by']}: {ovr['reason']}")
                _post(res, glines, balances, posted_prints)
                continue

        # --- 3. soft rules ------------------------------------------------------------------
        fp = (entity, _fingerprint(glines))
        if fp in posted_prints:
            block("held", "JOURNAL_DUPLICATE",
                  f"same entity, accounts and amounts as {posted_prints[fp]}, which was posted; "
                  "likely the same item entered twice")
            continue

        flips = {}
        for gl in glines:
            if statement.get(gl.account) != "BS" or gl.account.startswith("3") or gl.account in flips:
                continue
            before = balances.get((entity, gl.account), ZERO)
            after = before + sum(x.amount for x in glines if x.account == gl.account)
            if (after > 0) if normal_balance[gl.account] == "Credit" else (after < 0):
                flips[gl.account] = (f"group account {gl.account} would go from {before} to {after}, "
                                     f"against its normal {normal_balance[gl.account].lower()} balance")
        if flips:
            block("held", "JOURNAL_REVERSES_BALANCE",
                  "; ".join(flips.values()) + ". The entry reverses more than the balance holds")
            continue

        _post(res, glines, balances, posted_prints)

    return results


def _post(res: JournalResult, glines: list[GroupLine], balances: dict, posted_prints: dict) -> None:
    res.status = "posted"
    res.lines = glines
    for gl in glines:
        balances[(gl.entity, gl.account)] = balances.get((gl.entity, gl.account), ZERO) + gl.amount
    posted_prints[(res.entity, _fingerprint(glines))] = res.id
