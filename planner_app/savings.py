"""The savings plan: what goes into each account, by career phase.

Edited in Finances (``manualInputs.savingsPlan``) and turned into one
year-by-year line per account, so contributions can be changed for any year the
same way as rent or pay. Monthly amounts are in today's dollars and rise with
inflation; ``"max"`` means the IRS limit for that year.
"""

from __future__ import annotations

import copy
import math
from typing import Any

MAX = "max"

# Plan account -> (year-by-year line, ledger account).
SAVINGS_ACCOUNTS: dict[str, tuple[str, str]] = {
    "tsp": ("tspContribution", "tspRoth"),
    "k401": ("k401Contribution", "trad401k"),
    "rothIra": ("rothIraContribution", "rothIra"),
    "brokerage": ("brokerageContribution", "brokerage"),
}
LINE_TO_ACCOUNT = {line_id: account for line_id, account in SAVINGS_ACCOUNTS.values()}

DEFAULT_SAVINGS_PLAN: dict[str, Any] = {
    "tsp": {"military": 1800.0},
    "k401": {"work": 500.0},
    "rothIra": {"military": MAX, "work": MAX, "school": MAX},
    "brokerage": {"military": 500.0, "work": 500.0, "school": 0.0},
    # Leftover cash builds up to this balance (today's dollars, rising with
    # inflation); everything above it goes to the brokerage.
    "cashTarget": 50000.0,
}

_PHASE_BY_ACTIVITY = {
    "active_duty": "military",
    "tech_career": "work",
    "research_career": "work",
    "grad_school": "school",
}


def resolve_savings_plan(manual_inputs: dict[str, Any] | None) -> dict[str, Any]:
    """The user's plan over the defaults (missing accounts/phases use defaults)."""
    plan = copy.deepcopy(DEFAULT_SAVINGS_PLAN)
    raw = (manual_inputs or {}).get("savingsPlan")
    if not isinstance(raw, dict):
        return plan
    for account in SAVINGS_ACCOUNTS:
        for phase, value in (raw.get(account) or {}).items():
            if phase not in plan[account]:
                continue
            if value == MAX and account == "rothIra":
                plan[account][phase] = MAX
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                plan[account][phase] = max(float(value), 0.0)
    target = raw.get("cashTarget")
    if isinstance(target, (int, float)) and not isinstance(target, bool):
        plan["cashTarget"] = max(float(target), 0.0)
    return plan


def contribution_limits(domains: dict[str, list[dict[str, Any]]], calendar_year: int, age: int,
                        inflation: float) -> dict[str, float]:
    """IRS limits for a year: published figures, then the latest one grown with
    inflation and rounded down to the next $500 (the IRS's own rounding)."""
    records = sorted(domains.get("contribution_limits") or [], key=lambda r: int(r["year"]))
    if not records:
        return {"ira": 0.0, "deferral": math.inf}
    record = next((r for r in reversed(records) if int(r["year"]) <= calendar_year), records[0])
    growth = (1 + inflation) ** max(calendar_year - int(record["year"]), 0)

    def grown(field: str, step: float) -> float:
        base = float(record.get(field, 0) or 0)
        return base if growth == 1 else max(base, math.floor(base * growth / step) * step)

    ira = grown("iraLimit", 500)
    deferral = grown("deferralLimit", 500)
    if age >= 50:
        ira += grown("iraCatchUp", 100)
        deferral += grown("deferralCatchUp60to63" if 60 <= age <= 63 else "deferralCatchUp", 500)
    return {"ira": ira, "deferral": deferral}


def add_contribution_lines(year_lines: Any, segments: list[Any], plan: dict[str, Any],
                           limits: dict[str, float], growth: float) -> None:
    """Add the year's planned contributions to ``year_lines`` (one per account)."""
    planned: dict[str, float] = {account: 0.0 for account in SAVINGS_ACCOUNTS}
    months: dict[str, float] = {}
    uses_max = False
    for seg in segments:
        phase = _PHASE_BY_ACTIVITY.get(seg.activity_type)
        if phase is None:  # gap years and retirement: nothing planned
            continue
        for account in SAVINGS_ACCOUNTS:
            if phase not in plan[account]:
                continue
            setting = plan[account][phase]
            if setting == MAX:
                uses_max = True
                amount = limits["ira"] * seg.fraction
            else:
                amount = float(setting) * growth * float(seg.months)
            planned[account] += amount
            months[account] = months.get(account, 0.0) + float(seg.months)

    notes: dict[str, str] = {}
    # TSP and 401(k) share one yearly employee limit.
    deferrals = planned["tsp"] + planned["k401"]
    if deferrals > limits["deferral"] > 0:
        scale = limits["deferral"] / deferrals
        for account in ("tsp", "k401"):
            planned[account] *= scale
            notes[account] = f"Held to the IRS yearly limit (${limits['deferral']:,.0f})."
    # An IRA takes earned income only, up to the yearly limit.
    earned = sum(year_lines.lines[key].calc for key in ("basePay", "salary", "stipend") if key in year_lines.lines)
    cap = min(limits["ira"], earned)
    if uses_max:
        notes["rothIra"] = f"Maxed out: ${limits['ira']:,.0f} IRS limit for a full year."
    if planned["rothIra"] > cap:
        planned["rothIra"] = cap
        notes["rothIra"] = ("Limited to this year's earned income." if earned < limits["ira"]
                            else f"Held to the IRS yearly limit (${limits['ira']:,.0f}).")

    for account, active_months in months.items():
        line = year_lines.add(SAVINGS_ACCOUNTS[account][0], planned[account], active_months)
        line.note(notes.get(account, ""))
