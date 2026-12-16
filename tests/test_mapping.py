"""Mapping checks catch the wrong UK mapping; overrides apply only while still valid."""
import unittest
from decimal import Decimal
from pathlib import Path

from consol.adapters import load_in, load_uk
from consol.issues import IssueLog
from consol.mapping import Mapper, map_balances
from consol.reference import PipelineHalt, load_coa, load_map, load_overrides

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


class TestMapping(unittest.TestCase):
    def setUp(self):
        self.log = IssueLog()
        self.coa = load_coa(DATA / "group_coa.csv")
        self.uk_map = load_map(DATA / "map_uk.csv")

    def test_deferred_income_flagged_without_override(self):
        Mapper("UK", self.uk_map, self.coa, [], self.log, "map_uk.csv")
        self.assertEqual([i.code for i in self.log.items], ["MAPPING_SUSPECT"])
        self.assertEqual(self.log.items[0].line, 12)

    def test_override_applies_and_is_traced(self):
        ov = load_overrides(ROOT / "overrides.toml")["mapping"]
        m = Mapper("UK", self.uk_map, self.coa, ov, self.log, "map_uk.csv")
        lines = map_balances(load_uk(DATA / "tb_uk.csv", self.log), m, "tb_uk.csv", "GBP")
        deferred = [l for l in lines if l.note.startswith("2310")][0]
        self.assertEqual(deferred.account, "2300")
        self.assertIn("overrides.toml:mapping UK 2310", deferred.sources)
        self.assertEqual(self.log.items[0].code, "MAPPING_OVERRIDDEN")
        self.assertEqual(self.log.items[0].amount, Decimal("-180000.00"))

    def test_stale_override_is_not_applied(self):
        ov = [{"entity": "UK", "local_code": "2310", "expect_group_code": "9999",
               "group_code": "2300", "reason": "x", "approved_by": "x"}]
        m = Mapper("UK", self.uk_map, self.coa, ov, self.log, "map_uk.csv")
        self.assertEqual(m.resolve("2310")[0], "4100")
        self.assertIn("OVERRIDE_STALE", [i.code for i in self.log.items])

    def test_no_false_positives_on_india(self):
        Mapper("IN", load_map(DATA / "map_in.csv"), self.coa, [], self.log, "map_in.csv")
        self.assertEqual(self.log.items, [])

    def test_unmapped_trial_balance_row_halts(self):
        m = Mapper("IN", {}, self.coa, [], self.log, "map_in.csv")
        with self.assertRaises(PipelineHalt):
            map_balances(load_in(DATA / "tb_in.csv", self.log), m, "tb_in.csv", "INR")


if __name__ == "__main__":
    unittest.main()
