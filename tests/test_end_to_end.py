"""The whole run on the real bundle, and how it responds to changed inputs."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import run

ROOT = Path(__file__).resolve().parent.parent


def consolidate(data=ROOT / "data", overrides=ROOT / "overrides.toml"):
    with tempfile.TemporaryDirectory() as out:
        code = run.main(["--data", str(data), "--overrides", str(overrides), "--out", out])
        cf = json.loads((Path(out) / "control_figures_db.json").read_text())
        issues = json.loads((Path(out) / "issues.json").read_text())
        report = (json.loads((Path(out) / "validation_report.json").read_text())
                  if (Path(out) / "validation_report.json").exists() else None)
    return code, cf, issues, report


class TestEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.cf, cls.issues, cls.report = consolidate()

    def test_all_checks_pass(self):
        self.assertEqual(self.code, 0)
        self.assertTrue(self.report["passed"])

    def test_control_figures(self):
        cf = self.cf
        self.assertEqual(cf["group_revenue"], 28301607.81)
        self.assertEqual(cf["goodwill_closing"], 1375815.07)
        self.assertEqual(cf["intercompany_difference"]["causes"],
                         {"invoice_in_transit": 8108.54, "uk_payable_not_retranslated_at_closing": 11957.88})
        self.assertEqual(cf["intercompany_difference"]["income_expense_fx_to_7300"], 1966.21)
        self.assertEqual(list(cf), run.CONTROL_KEYS)
        self.assertIsNone(cf["sgd_bank_gbp"]["value"])
        self.assertIn("no GBP/SGD closing rate", cf["sgd_bank_gbp"]["reason"])
        self.assertIn("GBP 23,010.00", cf["sgd_bank_gbp"]["reason"])
        self.assertEqual(cf["journals"], {"posted": 13, "rejected": 2, "held": 5})
        self.assertEqual(round(cf["profit_owners"] + cf["profit_nci"], 2), cf["group_profit"])

    def test_issues_for_period_split_repeated_rows_and_ic_difference(self):
        by_code = {i["code"]: i for i in self.issues["issues"]}
        self.assertEqual(by_code["TB_PERIOD_BEFORE_CONTROL"]["amount"], 18000000.00)
        self.assertEqual(by_code["TB_PERIOD_BEFORE_CONTROL"]["action"], "assumed")
        rows = by_code["TB_ACCOUNT_ON_SEVERAL_ROWS"]
        self.assertEqual((rows["file"], rows["line"], rows["amount"]), ("tb_uk.csv", 18, 1625000.00))
        ic = by_code["IC_DIFFERENCE_RESOLVED"]
        self.assertEqual((ic["file"], ic["line"], ic["amount"]), ("tb_us.csv", 4, 20066.42))
        self.assertIn("remaining 0.00", ic["detail"])

    def test_no_negative_zero_and_no_nil_lines_on_statements(self):
        import re
        with tempfile.TemporaryDirectory() as out:
            run.main(["--out", out])
            for f in Path(out).iterdir():
                text = f.read_text()
                self.assertIsNone(re.search(r"(?<![\d.])-0(\.0+)?(?![\d.])|-0E", text), f.name)
            pl = json.loads((Path(out) / "profit_and_loss.json").read_text())
            bs = json.loads((Path(out) / "balance_sheet.json").read_text())
            tb = (Path(out) / "consolidated_tb.csv").read_text()
        shown = {l["account"] for l in pl["lines"] + bs["assets"] + bs["liabilities"]}
        self.assertFalse(shown & {"4200", "6300", "1250", "2150", "1600", "1610"})
        self.assertIn("\n4200,", tb)                         # still in the trial balance
        self.assertIn("4200", " ".join(pl["notes"]))

    def test_booked_rate_checked_on_sgd_bank_but_not_on_intercompany_payable(self):
        flagged = [i for i in self.issues["issues"] if i["code"] == "FX_BOOKED_RATE_UNEXPLAINED"]
        self.assertEqual([(i["file"], i["line"]) for i in flagged], [("tb_uk.csv", 3)])

    def test_every_unposted_journal_is_blocked(self):
        journal_issues = [i for i in self.issues["issues"] if i["code"].startswith("JOURNAL_")]
        self.assertEqual(len(journal_issues), 7)       # 2 rejected + 5 held
        self.assertEqual({i["action"] for i in journal_issues}, {"blocked"})

    def test_without_mapping_override_revenue_rises_180k(self):
        with tempfile.TemporaryDirectory() as d:
            ov = Path(d) / "overrides.toml"
            text = (ROOT / "overrides.toml").read_text()
            ov.write_text(text.split("[[mapping]]")[0] + "[[journal]]" + text.split("[[journal]]", 1)[1])
            code, cf, issues, _ = consolidate(overrides=ov)
        self.assertEqual(code, 0)
        self.assertEqual(round(cf["group_revenue"] - self.cf["group_revenue"], 2), 180000.00)
        self.assertIn("MAPPING_SUSPECT", [i["code"] for i in issues["issues"]])

    def test_adding_a_closing_sgd_rate_fills_the_null(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            shutil.copytree(ROOT / "data", data)
            with (data / "fx_rates.csv").open("a", newline="") as fh:
                fh.write("GBP,SGD,closing,1.7000,2024-12-31,SGD per 1 GBP\r\n")
            code, cf, issues, _ = consolidate(data=data)
        self.assertEqual(code, 0)
        self.assertEqual(cf["sgd_bank_gbp"], round(40000 / 1.7, 2))
        codes = [i["code"] for i in issues["issues"]]
        self.assertNotIn("FX_RATE_MISSING", codes)
        self.assertIn("FX_BOOKED_RATE_UNEXPLAINED", codes)    # 1.7384 is still unexplained

    def test_removing_a_rate_the_statements_need_halts_with_nulls(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            shutil.copytree(ROOT / "data", data)
            lines = (data / "fx_rates.csv").read_text().splitlines(keepends=True)
            (data / "fx_rates.csv").write_text("".join(l for l in lines if "GBP,USD,closing" not in l))
            code, cf, issues, _ = consolidate(data=data)
        self.assertEqual(code, 2)
        self.assertEqual(list(cf), run.CONTROL_KEYS)
        self.assertIsNone(cf["group_revenue"]["value"])
        self.assertIn("halted", cf["group_revenue"]["reason"])
        self.assertEqual(issues["status"], "halted")


class TestBrokenInputs(unittest.TestCase):
    def _with_file(self, name, transform):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            shutil.copytree(ROOT / "data", data)
            path = data / name
            path.write_text(transform(path.read_text()))
            return consolidate(data=data)

    def test_renamed_column_halts(self):
        code, cf, issues, _ = self._with_file("tb_uk.csv", lambda t: t.replace("balance", "bal", 1))
        self.assertEqual(code, 2)
        self.assertIn("missing columns", issues["issues"][-1]["description"])
        self.assertIsNone(cf["total_assets"]["value"])

    def test_corrupt_journal_file_fails_closed(self):
        code, cf, issues, _ = self._with_file("adjustments.json", lambda t: t[:-20])
        self.assertEqual(code, 3)
        self.assertEqual(issues["status"], "halted")
        self.assertIsNone(cf["group_profit"]["value"])


class TestAcquisitionInputs(unittest.TestCase):
    """Scenario S6: the acquisition note and the parent's books must agree."""

    def _run(self, note_from, note_to, us_edit=None):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            shutil.copytree(ROOT / "data", data)
            note = data / "acquisition_note.md"
            note.write_text(note.read_text().replace(note_from, note_to))
            if us_edit:
                tb = data / "tb_us.csv"
                tb.write_text(us_edit(tb.read_text()), newline="")
            return consolidate(data=data)

    def test_consideration_disagreeing_with_recorded_investment_halts(self):
        code, cf, issues, _ = self._run("INR 690,000,000", "INR 700,000,000")
        self.assertEqual(code, 2)
        msg = issues["issues"][-1]["description"]
        self.assertIn("does not agree with the consideration", msg)
        self.assertIn("tb_us.csv:L10", msg)
        self.assertIn("acquisition_note.md:L5", msg)
        self.assertIsNone(cf["goodwill_closing"]["value"])

    def test_independent_check_reads_the_note(self):
        # Change the consideration in the note AND in the US books (investment up, cash down by the
        # same USD amount, so the TB still balances). The run must pass, with the new goodwill:
        # only possible if the independent check reads 700m from the note.
        from decimal import Decimal, ROUND_HALF_UP
        new_inv = (Decimal(700_000_000) / Decimal("83.39")).quantize(Decimal("0.01"), ROUND_HALF_UP)
        delta = new_inv - Decimal("8274373.43")
        new_cash = Decimal("4875000.00") - delta

        def us_edit(text):
            text = text.replace("8274373.43,0.00", f"{new_inv},0.00")
            return text.replace("4875000.00,0.00", f"{new_cash},0.00")
        code, cf, _issues, report = self._run("INR 690,000,000", "INR 700,000,000", us_edit)
        self.assertEqual(code, 0)
        self.assertTrue(report["passed"])
        closing = Decimal("1.2530") * Decimal("85.62")
        expected = (Decimal(700_000_000) - Decimal("0.8") * Decimal(678_000_000)) / closing
        self.assertEqual(cf["goodwill_closing"], float(expected.quantize(Decimal("0.01"), ROUND_HALF_UP)))


class TestIntercompanyVsLedgers(unittest.TestCase):
    """Scenario S9: the intercompany file must agree with both trial balances."""

    def test_file_disagreeing_with_us_ledger_halts_naming_the_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            shutil.copytree(ROOT / "data", data)
            ic = data / "intercompany.csv"
            ic.write_text(ic.read_text().replace("USD,10160.00,USD,10160.00", "USD,12000.00,USD,12000.00"),
                          newline="")
            code, cf, issues, report = consolidate(data=data)
        self.assertEqual(code, 2)
        self.assertIsNone(report)                         # stopped before validation: no symptom-level failure
        msg = issues["issues"][-1]["description"]
        self.assertIn("intercompany.csv disagrees with tb_us.csv", msg)
        self.assertIn("1250 Intercompany receivables is USD 640,000.00 in the ledger (tb_us.csv:L4)", msg)
        self.assertIn("total USD 641,840.00", msg)
        self.assertIn("INV-US-2291 USD 12,000.00", msg)
        self.assertNotIn("2150", msg)                     # the UK side agrees; it is not blamed
        self.assertIsNone(cf["total_assets"]["value"])


class TestPythonVersion(unittest.TestCase):
    def test_old_python_gets_a_plain_message(self):
        self.assertEqual(run.python_problem((3, 9, 6)),
                         "Needs Python 3.11 or later, you're on 3.9. Run it with a newer python3 (see README).")
        self.assertIsNone(run.python_problem((3, 11, 0)))
        self.assertIsNone(run.python_problem(sys.version_info))


class TestFailClosed(unittest.TestCase):
    def test_failed_check_writes_no_statements_and_removes_stale_ones(self):
        from decimal import Decimal
        from unittest import mock

        real = run.recompute

        def wrong_by_a_penny(*a, **k):
            figures = real(*a, **k)
            figures["group_revenue"] += Decimal("0.01")
            return figures

        with tempfile.TemporaryDirectory() as out:
            out = Path(out)
            self.assertEqual(run.main(["--out", str(out)]), 0)
            self.assertTrue((out / "balance_sheet.json").exists())
            with mock.patch.object(run, "recompute", wrong_by_a_penny):
                code = run.main(["--out", str(out)])
            self.assertEqual(code, 1)
            for name in ("balance_sheet.json", "profit_and_loss.json", "changes_in_equity.json",
                         "consolidated_tb.csv", "eliminations.csv"):
                self.assertFalse((out / name).exists(), name)
            cf = json.loads((out / "control_figures_db.json").read_text())
            self.assertIsNone(cf["group_revenue"]["value"])
            self.assertEqual(json.loads((out / "issues.json").read_text())["status"], "validation_failed")


if __name__ == "__main__":
    unittest.main()
