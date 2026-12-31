"""Planned contributions by account: phases, IRS limits, year edits, leftovers."""

import copy
import unittest

from planner_app.api import compute, default_payload

BALANCES = {"tsp": 50000, "ira_pensions": 20000, "stocks_bonds": 15000, "checking_accounts": 1000, "savings_accounts": 3000}


def run(plan=None, edit=None, balances=None):
    payload = copy.deepcopy(default_payload())
    for section in payload["manualInputs"]["assets"]:
        for item in section["items"]:
            item["amount"] = (balances or BALANCES).get(item["id"], 0)
    payload["manualInputs"]["savingsPlan"].update(plan or {})
    if edit:
        edit(payload)
    result = compute(payload)
    assert result["ok"], result
    return {entry["scenarioId"]: entry["projection"] for entry in result["scenarios"]}


def year(rows, calendar_year):
    return next(r for r in rows if r["calendarYear"] == calendar_year)


def to(row, account):
    return row["investmentBreakdown"]["contributions"][account]


class SavingsPlanTest(unittest.TestCase):
    def test_first_year_contributions_by_account(self):
        row = run()["scenario_path_a"][0]
        self.assertAlmostEqual(to(row, "tspRoth"), 21600)
        self.assertAlmostEqual(to(row, "rothIra"), 7500)
        self.assertAlmostEqual(to(row, "brokerage"), 6000)
        self.assertAlmostEqual(to(row, "trad401k"), 0)
        self.assertAlmostEqual(row["retirementSavings"], 35100)

    def test_opening_balances_all_count(self):
        row = run()["scenario_path_a"][0]
        self.assertAlmostEqual(row["accountBalances"]["tspRoth"], 50000 * 1.07 + 21600, delta=1)
        self.assertAlmostEqual(row["accountBalances"]["rothIra"], 20000 * 1.07 + 7500, delta=1)
        self.assertAlmostEqual(row["accountBalances"]["brokerage"], 15000 * 1.07 + 6000, delta=1)

    def test_brokerage_runs_in_military_and_work_not_school(self):
        for rows in run().values():
            for row in rows:
                phases = {s["activityType"] for s in row["segments"]}
                if phases == {"active_duty"} or phases <= {"tech_career", "research_career"}:
                    self.assertGreater(to(row, "brokerage"), 0, row["calendarYear"])
                elif phases <= {"grad_school", "gap", "retire"}:
                    self.assertEqual(to(row, "brokerage"), 0, row["calendarYear"])

    def test_roth_needs_earned_income_and_respects_the_limit(self):
        for rows in run({"rothIra": {"military": 5000, "work": 5000, "school": 5000}}).values():
            for row in rows:
                b = row["incomeBreakdown"]
                earned = b["militaryBasePay"] + b["salaryBase"] + b["phdStipend"]
                self.assertLessEqual(to(row, "rothIra"), earned + 1)
        row = run({"rothIra": {"military": 5000}})["scenario_path_a"][0]
        self.assertAlmostEqual(to(row, "rothIra"), 7500)

    def test_tsp_held_to_deferral_limit(self):
        rows = run({"tsp": {"military": 4000}})["scenario_path_a"]
        self.assertAlmostEqual(to(rows[0], "tspRoth"), 25500)

    def test_single_year_edit(self):
        def edit(payload):
            payload["scenarios"][0]["lineOverrides"] = {"brokerageContribution": {"2028": 1000}}
        rows = run(edit=edit)["scenario_path_a"]
        self.assertAlmostEqual(to(year(rows, 2028), "brokerage"), 12000)

    def test_cash_fills_to_target_then_brokerage(self):
        rows = run({"cashTarget": 50000})["scenario_path_a"]
        prior = 4000.0
        reached = False
        for i, row in enumerate(rows):
            target = 50000 * 1.025 ** i
            cash = row["accountBalances"]["cash"]
            kept = row["savingsBreakdown"]["leftoverToCash"]
            self.assertLessEqual(cash, target + 0.1, row["calendarYear"])
            # Nothing is lost: every leftover dollar is kept in cash or invested.
            self.assertAlmostEqual(kept + row["positiveSurplusInvested"], max(row["netCashFlow"], 0), delta=0.1)
            if row["positiveSurplusInvested"] > 1:
                self.assertAlmostEqual(cash, target, delta=0.1)
                reached = True
            if row["netCashFlow"] >= 0:
                self.assertAlmostEqual(cash, prior + kept, delta=0.1)
            prior = cash
        self.assertTrue(reached)

    def test_opening_cash_above_target_is_invested(self):
        row = run({"cashTarget": 1000})["scenario_path_a"][0]
        self.assertAlmostEqual(row["accountBalances"]["cash"], 1000)
        self.assertAlmostEqual(sum(row["accountBalances"].values()), row["portfolio"], delta=0.1)

    def test_plan_starts_in_2027_with_todays_balances_and_age(self):
        for rows in run().values():
            self.assertEqual((rows[0]["calendarYear"], rows[0]["age"]), (2027, 38))
            self.assertEqual(rows[-1]["calendarYear"], 2076)
            self.assertEqual(rows[0]["realDollarFactor"], 1)
            self.assertAlmostEqual(to(rows[0], "tspRoth"), 21600)

    def test_start_year_keeps_timeline_and_social_security_history(self):
        def edit(payload):
            payload["plannerProfile"]["planStartYear"] = 2026
        early, late = run(edit=edit), run()
        for sid, rows in late.items():
            for row in rows:
                other = year(early[sid], row["calendarYear"])
                self.assertEqual(row["phaseLabel"], other["phaseLabel"])
                self.assertAlmostEqual(row["incomeBreakdown"]["militaryBasePay"], other["incomeBreakdown"]["militaryBasePay"], places=2)
                self.assertAlmostEqual(row["incomeBreakdown"]["socialSecurity"], other["incomeBreakdown"]["socialSecurity"], places=2)

    def test_old_assumption_rows_no_longer_drive_contributions(self):
        def edit(payload):
            payload["referenceOverrides"] = [{"domain": "investment_policies", "id": "military_retirement_contribution", "field": "annualContribution", "value": 0}]
        self.assertAlmostEqual(to(run(edit=edit)["scenario_path_a"][0], "tspRoth"), 21600)

    def test_plan_without_savings_plan_uses_defaults(self):
        def edit(payload):
            del payload["manualInputs"]["savingsPlan"]
        self.assertAlmostEqual(run(edit=edit)["scenario_path_a"][0]["retirementSavings"], 35100)


if __name__ == "__main__":
    unittest.main()
