"""Adapters read the real bundle as given. These tests pin down format quirks."""
import unittest
from decimal import Decimal
from pathlib import Path

from consol.adapters import load_in, load_in_monthly, load_uk, load_us
from consol.issues import IssueLog

DATA = Path(__file__).resolve().parent.parent / "data"


class TestAdapters(unittest.TestCase):
    def setUp(self):
        self.log = IssueLog()

    def test_each_trial_balance_sums_to_zero(self):
        for loader, name in ((load_us, "tb_us.csv"), (load_uk, "tb_uk.csv"), (load_in, "tb_in.csv")):
            rows = loader(DATA / name, self.log)
            self.assertEqual(sum(r.amount for r in rows), Decimal("0"), name)
        self.assertEqual(self.log.items, [])

    def test_uk_leading_zeros_and_cost_centre_rows_kept(self):
        rows = load_uk(DATA / "tb_uk.csv", self.log)
        codes = [r.local_code for r in rows]
        self.assertIn("0030", codes)
        self.assertIn("0031", codes)
        wages = [r for r in rows if r.local_code == "7000"]
        self.assertEqual(len(wages), 2)  # two cost centres, both real; summed later, never de-duplicated
        self.assertEqual({w.cost_centre for w in wages}, {"CC-OPS", "CC-SALES"})

    def test_uk_foreign_currency_rows_carry_txn_amount(self):
        rows = {r.local_code: r for r in load_uk(DATA / "tb_uk.csv", self.log)}
        self.assertEqual(rows["1210"].txn_currency, "SGD")
        self.assertEqual(rows["1210"].txn_amount, Decimal("40000.00"))
        self.assertEqual(rows["2150"].txn_currency, "USD")
        self.assertEqual(rows["2150"].txn_amount, Decimal("-629840.00"))

    def test_sources_point_at_real_lines(self):
        rows = load_us(DATA / "tb_us.csv", self.log)
        self.assertEqual(rows[0].source, "tb_us.csv:L2")

    def test_india_monthly_ties_to_trial_balance(self):
        tb = {r.local_code: r.amount for r in load_in(DATA / "tb_in.csv", self.log)}
        monthly = {}
        for code, _month, amt, _src in load_in_monthly(DATA / "in_pl_monthly.csv", self.log):
            monthly[code] = monthly.get(code, Decimal("0")) + amt
        for code, total in monthly.items():
            self.assertEqual(total, tb[code], code)


if __name__ == "__main__":
    unittest.main()
