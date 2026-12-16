"""Rates: given, derived by policy 2, or missing. Never substituted."""
import unittest
from decimal import Decimal
from pathlib import Path

from consol.fx import MissingRate, Rates
from consol.issues import IssueLog

DATA = Path(__file__).resolve().parent.parent / "data"


class TestRates(unittest.TestCase):
    def setUp(self):
        self.rates = Rates(DATA / "fx_rates.csv", IssueLog())

    def test_given_rate(self):
        self.assertEqual(self.rates.get("GBP", "USD", "closing").value, Decimal("1.2530"))

    def test_gbp_inr_is_product_of_same_type(self):
        r = self.rates.get("GBP", "INR", "closing")
        self.assertEqual(r.value, Decimal("1.2530") * Decimal("85.62"))
        self.assertEqual(len(r.sources), 2)
        self.assertEqual(self.rates.get("GBP", "INR", "h2_average").value, Decimal("1.2840") * Decimal("83.95"))
        self.assertEqual(self.rates.get("GBP", "INR", "spot").value, Decimal("1.2645") * Decimal("83.39"))

    def test_sgd_closing_is_missing_not_substituted(self):
        with self.assertRaises(MissingRate):
            self.rates.get("GBP", "SGD", "closing")
        self.assertEqual(self.rates.get("GBP", "SGD", "average").value, Decimal("1.7120"))

    def test_conversion(self):
        self.assertEqual(round(self.rates.to_gbp(Decimal("10160"), "USD", "closing"), 2), Decimal("8108.54"))


if __name__ == "__main__":
    unittest.main()
