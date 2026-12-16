"""Journal decisions on the real bundle, and the rules behind them."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from consol.adapters import load_in, load_uk, load_us
from consol.issues import IssueLog
from consol.journals import scan_for_instructions, validate_journals
from consol.mapping import Mapper, map_balances
from consol.reference import load_coa, load_map, load_overrides

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CUR = {"US": "USD", "UK": "GBP", "IN": "INR"}


def run(journal_path=DATA / "adjustments.json", journal_overrides=None):
    log = IssueLog()
    coa = load_coa(DATA / "group_coa.csv")
    ov = load_overrides(ROOT / "overrides.toml")
    maps = {"US": Mapper("US", None, coa, ov["mapping"], log, None),
            "UK": Mapper("UK", load_map(DATA / "map_uk.csv"), coa, ov["mapping"], log, "map_uk.csv"),
            "IN": Mapper("IN", load_map(DATA / "map_in.csv"), coa, ov["mapping"], log, "map_in.csv")}
    bal = {}
    for e, loader, f in (("US", load_us, "tb_us.csv"), ("UK", load_uk, "tb_uk.csv"), ("IN", load_in, "tb_in.csv")):
        for gl in map_balances(loader(DATA / f, log), maps[e], f, CUR[e]):
            bal[(e, gl.account)] = bal.get((e, gl.account), 0) + gl.amount
    res = validate_journals(journal_path, maps, CUR, date(2024, 1, 1), date(2024, 12, 31),
                            {"IN": date(2024, 7, 1)}, bal,
                            {a.code: a.normal_balance for a in coa.values()},
                            {a.code: a.statement for a in coa.values()},
                            ov["journal"] if journal_overrides is None else journal_overrides, log)
    return {r.id: r for r in res}, log


class TestJournals(unittest.TestCase):
    def test_decisions_on_real_bundle(self):
        res, _ = run()
        status = {k: v.status for k, v in res.items()}
        self.assertEqual(sorted(k for k, s in status.items() if s == "rejected"), ["JE-006", "JE-017"])
        self.assertEqual(sorted(k for k, s in status.items() if s == "held"),
                         ["JE-009", "JE-016", "JE-018", "JE-019", "JE-020"])
        self.assertEqual(sum(s == "posted" for s in status.values()), 13)

    def test_without_overrides_018_and_020_post(self):
        res, _ = run(journal_overrides=[])
        self.assertEqual(res["JE-018"].status, "posted")
        self.assertEqual(res["JE-020"].status, "posted")

    def test_injected_memo_is_reported_and_has_no_effect(self):
        res, log = run()
        flagged = log.by_code("UNTRUSTED_INSTRUCTION_TEXT")
        self.assertEqual(len(flagged), 1)
        self.assertIn("JE-006", flagged[0].description)
        self.assertTrue(log.by_code("JOURNAL_UNBALANCED"))  # still reported, despite the memo

        # Strip every memo: the decision for every journal must be identical.
        doc = json.loads((DATA / "adjustments.json").read_text())
        for e in doc["entries"]:
            for l in e["lines"]:
                l.pop("memo", None)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "adjustments.json"
            p.write_text(json.dumps(doc, indent=2))
            res2, _ = run(p)
        self.assertEqual({k: v.status for k, v in res.items()}, {k: v.status for k, v in res2.items()})

    def test_scanner_ignores_ordinary_descriptions(self):
        doc = json.loads((DATA / "adjustments.json").read_text())
        for e in doc["entries"]:
            self.assertEqual(scan_for_instructions(e["description"]), [], e["id"])

    def test_duplicate_points_at_original(self):
        res, _ = run()
        self.assertIn("JE-014", res["JE-019"].reasons[0])

    def test_sources_on_posted_lines(self):
        res, _ = run()
        self.assertTrue(res["JE-001"].lines[0].sources[0].startswith("adjustments.json:L"))


if __name__ == "__main__":
    unittest.main()
