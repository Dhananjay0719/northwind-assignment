"""Exchange rates.

Rules (group_policies.md, policy 2):
  * Use a rate given directly in fx_rates.csv.
  * Otherwise, the product of two given rates *of the same type* through a common
    currency (GBP/INR closing = GBP/USD closing x USD/INR closing).
  * Otherwise the rate is missing. We never fall back to another rate type
    (an average is not a closing rate) and never use a rate from outside the inputs.

A rate row reads "1 base = rate quote", e.g. GBP,USD,closing,1.2530 means
1 GBP = 1.2530 USD. The convention column is checked against that reading.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .adapters import read_rows
from .issues import IssueLog
from .reference import PipelineHalt


class MissingRate(PipelineHalt):
    """A rate the policies require is not in the inputs. Where a caller can carry on without it
    (one balance), it catches this and reports it; anywhere else the run halts."""


@dataclass(frozen=True)
class Rate:
    base: str
    quote: str
    rate_type: str
    value: Decimal            # quote units per 1 base unit
    sources: tuple[str, ...]
    derivation: str


class Rates:
    def __init__(self, path: Path, log: IssueLog):
        self.table: dict[tuple[str, str, str], Rate] = {}
        cols = ["base_currency", "quote_currency", "rate_type", "rate", "as_of", "convention"]
        for line, r in read_rows(path, cols):
            source = f"{path.name}:L{line}"
            base, quote, kind = r["base_currency"], r["quote_currency"], r["rate_type"]
            expected = f"{quote} per 1 {base}"
            if r["convention"] and r["convention"] != expected:
                raise PipelineHalt(f"{source}: convention {r['convention']!r} contradicts "
                                   f"columns ({expected!r}); cannot tell which way the rate runs")
            value = Decimal(r["rate"])
            if value <= 0:
                raise PipelineHalt(f"{source}: non-positive rate {value}")
            key = (base, quote, kind)
            if key in self.table and self.table[key].value != value:
                raise PipelineHalt(f"{source}: conflicting {kind} rate for {base}/{quote}")
            self.table[key] = Rate(base, quote, kind, value, (source,), "given")

    def _direct(self, base: str, quote: str, kind: str) -> Rate | None:
        """A given rate, or the inverse of a given rate. No derivation."""
        if (base, quote, kind) in self.table:
            return self.table[(base, quote, kind)]
        if (quote, base, kind) in self.table:
            r = self.table[(quote, base, kind)]
            return Rate(base, quote, kind, 1 / r.value, r.sources, f"inverse of {quote}/{base} {kind}")
        return None

    def get(self, base: str, quote: str, kind: str) -> Rate:
        """Quote units per 1 base unit, of the requested type only."""
        if base == quote:
            return Rate(base, quote, kind, Decimal(1), (), "same currency")
        if (r := self._direct(base, quote, kind)) is not None:
            return r
        # policy 2: product of two given rates of the same type through one common currency
        currencies = {c for (b, q, _k) in self.table for c in (b, q)} - {base, quote}
        for via in sorted(currencies):
            leg1, leg2 = self._direct(base, via, kind), self._direct(via, quote, kind)
            if leg1 and leg2:
                return Rate(base, quote, kind, leg1.value * leg2.value, leg1.sources + leg2.sources,
                            f"{base}/{via} {kind} x {via}/{quote} {kind}")
        raise MissingRate(f"no {kind} rate for {base}/{quote} in fx_rates.csv, "
                          f"and no two {kind} rates to build it from")

    def to_gbp(self, amount: Decimal, currency: str, kind: str) -> Decimal:
        return amount / self.get("GBP", currency, kind).value
