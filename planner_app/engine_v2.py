"""Composable V2 projection engine — timeline resolution layer.

Stage 3 keystone: turn a resolved V2 timeline into the per-year, month-prorated
segments the money layer consumes. Each projection year is split into one or more
segments (a year that straddles a block boundary yields two), and every segment
carries the activity/service vocabulary the income logic already understands
(active_duty, grad_school, tech_career, research_career, gap, retire), plus the
"years in activity" and "years since service exit" counters that drive
compensation growth and benefit COLAs.

The money layer (income, benefits, taxes, retirement ledger) is wired on top of
this in the subsequent steps; this module is pure timeline math and is fully
unit-tested on its own.
"""

from __future__ import annotations

from dataclasses import dataclass

from .schema_v2 import (
    ScenarioV2,
    abs_month,
    active_months_in_year,
    resolve_timeline,
)

ACTIVE_DUTY_TYPES = ("active_duty_separate", "active_duty_retire")


@dataclass
class YearSegment:
    block_id: str
    block_type: str
    months: int  # months of this projection year covered by the block (1..12)
    activity_type: str
    service_status: str
    phase_id: str
    phase_label: str
    years_in_activity: int
    years_since_exit: int
    career_profile_id: str | None = None
    program_id: str | None = None
    location_id: str | None = None
    housing: str | None = None  # active-duty station housing mode
    station_index: int | None = None  # 0 = current duty station
    benefit: str | None = None  # grad school education benefit
    funding_source_id: str | None = None
    block_start_month_index: int = 0
    block_overrides: dict | None = None

    @property
    def fraction(self) -> float:
        return self.months / 12.0


def _block_state(block_type: str, exit_type: str) -> tuple[str, str, str, str]:
    """Map a resolved block type to (activity_type, service_status, phase_id, phase_label)."""
    if block_type in ACTIVE_DUTY_TYPES:
        return "active_duty", "active_duty", "active_duty", "Active Duty"

    retired = exit_type == "military_retirement"
    service_status = "military_retired" if retired else "separated"
    prefix = "Retired + " if retired else ""

    if block_type == "grad_school":
        return "grad_school", service_status, "retired_phd" if retired else "phd_only", f"{prefix}Grad School"
    if block_type == "tech_career":
        return "tech_career", service_status, "tech_career", f"{prefix}Tech Career"
    if block_type == "research_career":
        return "research_career", service_status, "retired_research" if retired else "research_only", f"{prefix}Research Career"
    if block_type == "retire":
        return "retire", service_status, "retired_drawdown", f"{prefix}Retirement".strip()
    return "gap", service_status, "gap_year", f"{prefix}Gap".strip() or "Gap Year"


def resolve_year_segments(
    scenario: ScenarioV2,
    profile: dict,
    year_index: int,
) -> list[YearSegment]:
    """Split one projection year into month-prorated segments across active blocks."""
    resolved = resolve_timeline(profile, scenario)
    base_year = int(profile["baseYear"])
    exit = scenario.service_exit
    exit_year_index = abs_month(exit.year, exit.month, base_year) // 12
    exit_type = exit.type

    segments: list[YearSegment] = []
    for block in resolved:
        months = active_months_in_year(block, year_index)
        if months <= 0:
            continue
        activity_type, service_status, phase_id, phase_label = _block_state(block.type, exit_type)
        block_start_year_index = block.start_month_index // 12
        years_in_activity = max(year_index - block_start_year_index, 0)
        years_since_exit = max(year_index - exit_year_index, 0) if service_status == "military_retired" else 0
        segments.append(
            YearSegment(
                block_id=block.id,
                block_type=block.type,
                months=months,
                activity_type=activity_type,
                service_status=service_status,
                phase_id=phase_id,
                phase_label=phase_label,
                years_in_activity=years_in_activity,
                years_since_exit=years_since_exit,
                career_profile_id=block.career_profile_id,
                program_id=block.program_id,
                location_id=block.location_id,
                housing=block.housing,
                station_index=block.station_index,
                benefit=block.benefit,
                funding_source_id=block.funding_source_id,
                block_start_month_index=block.start_month_index,
                block_overrides=block.overrides,
            )
        )
    return segments


def dominant_segment(segments: list[YearSegment]) -> YearSegment:
    """The segment covering the most months of the year (the year's headline phase)."""
    return max(segments, key=lambda seg: seg.months)


# ---------------------------------------------------------------------------
# Money layer — V2 projection with month proration and a real retirement
# lifecycle (account ledger, drawdown, Social Security, RMDs, Medicare-at-65,
# real-dollars deflator). Consumes the segment resolver above.
# ---------------------------------------------------------------------------

from .engine import (  # reuse legacy building blocks that remain correct
    _category_field_map,
    _domain_lookup,
    _empty_expense_breakdown,
    _manual_asset_amount_any,
    _military_schedule_row,
    _ref_lookup,
    _round,
    _value,
)
from .manual_finance import flatten_manual_finance_group
from .savings import LINE_TO_ACCOUNT, add_contribution_lines, contribution_limits, resolve_savings_plan
from .models import YearProjection
from .reference_data import REFERENCE_DOMAINS, hydrate_military_reference_domains
from .reference_v2 import merge_v2_reference_domains
from .schema_v2 import completed_service_years
from .allowances import station_allowances
from .education import apply_education as _apply_education, load_education_rules, stipend_for as _stipend_for
from .lines import (
    LINE_BY_ID,
    LIVING_LINE_IDS,
    YearLines,
    household_has_dependents,
    household_lines,
    resolve_year_lines,
)
from .reference_v2 import load_military_pay_2026
from typing import Any

INVESTED_ACCOUNTS = ("brokerage", "rothIra", "tspRoth", "trad401k")


def _rule(domains: dict, rule_id: str, field: str = "valuePercent", default: float = 0.0) -> float:
    for domain in ("benefit_rules", "v2_benefit_rules"):
        record = _domain_lookup(domains, domain, rule_id)
        if record is not None and record.get(field) is not None:
            return float(record[field])
    return default


def _military_pay_for_year(domains: dict, calendar_year: int) -> dict[str, float]:
    """Base pay / BAH / BAS for a calendar year, extrapolating beyond the schedule."""
    row = _military_schedule_row(domains, calendar_year)
    if row:
        return {
            "basePay": float(row.get("basePayAnnual", 0) or 0),
            "bah": float(row.get("bahAnnual", 0) or 0),
            "bas": float(row.get("basAnnual", 0) or 0),
            "grade": row.get("projectedPayGradeNumeric"),
            "payGrade": row.get("payGrade") or f"E-{int(row.get('projectedPayGradeNumeric') or 7)}",
            "yos": int(row.get("yearsOfService", 0) or 0),
        }
    schedule = domains.get("military_compensation_projection_view", [])
    if not schedule:
        return {"basePay": 0.0, "bah": 0.0, "bas": 0.0, "grade": None, "payGrade": "E-7", "yos": 0}
    last = max(schedule, key=lambda item: int(item.get("calendarYear", 0) or 0))
    last_year = int(last.get("calendarYear", calendar_year))
    growth = _rule(domains, "military_raise_default", default=0.025)
    factor = (1 + growth) ** max(calendar_year - last_year, 0)
    return {
        "basePay": float(last.get("basePayAnnual", 0) or 0) * factor,
        "bah": float(last.get("bahAnnual", 0) or 0) * factor,
        "bas": float(last.get("basAnnual", 0) or 0) * factor,
        "grade": last.get("projectedPayGradeNumeric"),
        "payGrade": last.get("payGrade") or f"E-{int(last.get('projectedPayGradeNumeric') or 7)}",
        "yos": int(last.get("yearsOfService", 0) or 0) + max(calendar_year - last_year, 0),
    }


def derive_high3_pension(domains: dict, profile: dict, exit_year: int, exit_month: int) -> dict[str, float]:
    """High-3 pension at retirement: avg of final 36 months' base pay x 2.5% x years served."""
    years_served = completed_service_years(profile, exit_year, exit_month)
    multiplier_per_year = _rule(domains, "retirement_multiplier_per_year", default=0.025)
    high3_avg = sum(_military_pay_for_year(domains, year)["basePay"] for year in range(exit_year - 2, exit_year + 1)) / 3.0
    annual = high3_avg * multiplier_per_year * years_served
    return {"annualAtRetirement": annual, "high3Average": high3_avg, "yearsServed": years_served,
            "multiplier": multiplier_per_year * years_served}


def _career_profile(reference_tables: dict, profile_id: str | None) -> dict | None:
    return (
        _ref_lookup(reference_tables, "tech_companies", profile_id)
        or _ref_lookup(reference_tables, "research_employers", profile_id)
    )


def salary_for_year(career_profile: dict, years_in_role: int) -> float:
    """Piecewise year-in-role compensation; falls back to the single growth rate."""
    base = float(career_profile.get("baseSalary", 0) or 0)
    segments = career_profile.get("compSegments") or []
    if not segments:
        growth = float(career_profile.get("growthRate", 0) or 0)
        return base * ((1 + growth) ** years_in_role)
    salary = base
    for year in range(years_in_role):
        rate = None
        for seg in segments:
            if float(seg.get("fromYearInRole", 0)) <= year <= float(seg.get("toYearInRole", 10_000)):
                rate = float(seg.get("annualGrowthRate", 0))
                break
        if rate is None:
            rate = float(career_profile.get("growthRate", 0) or 0)
        salary *= 1 + rate
    return salary


def _segment_location_id(segment: YearSegment, domains: dict, default_location: str) -> str | None:
    if segment.location_id:
        return segment.location_id
    if segment.activity_type == "grad_school" and segment.program_id:
        program = _domain_lookup(domains, "programs", segment.program_id)
        if program:
            return program.get("locationId")
    if segment.activity_type in ("tech_career", "research_career") and segment.career_profile_id:
        mapping = _domain_lookup(domains, "career_locations", segment.career_profile_id)
        if mapping:
            return mapping.get("locationId")
    return default_location


EXPENSE_GROWTH_DEFAULTS = {
    "housing": 0.035, "utilities": 0.0325, "food": 0.03, "transportation": 0.026, "insurance": 0.045,
    "healthcareOutOfPocket": 0.03, "personal": 0.024, "entertainment": 0.015, "gifts": 0.025, "miscellaneous": 0.025,
}


def expense_growth_rates(domains: dict) -> dict[str, float]:
    """Long-run growth per living-expense category (BLS CPI component history),
    editable in Assumptions → Lifecycle rules (expense_growth_<category>)."""
    return {key: _rule(domains, f"expense_growth_{key}", default=default) for key, default in EXPENSE_GROWTH_DEFAULTS.items()}


def _blended_expense_breakdown(
    expense_items: list[dict],
    cost_profile: dict | None,
    growth: dict[str, float],
    year_index: int,
    plan_index: int,
    override_total_monthly: float | None,
    post_service: bool,
) -> dict[str, float]:
    """Living expenses for one segment.

    Active duty: your Manual Finance numbers ARE your life (on-base housing,
    BAH situation) — the location layer is ignored. Post-service with researched
    location data: the location's market costs REPLACE the overlapping manual
    categories (no double counting); manual-only categories (gifts, anything
    the location doesn't cover) still apply.
    """
    category_map = _category_field_map()
    manual = _empty_expense_breakdown()
    for item in expense_items:
        key = category_map.get(item.get("category") or item.get("sectionId"), "miscellaneous")
        manual[key] += float(item.get("amountMonthly", 0))

    location = _empty_expense_breakdown()
    if cost_profile:
        for key in location:
            location[key] = float(cost_profile.get(f"{key}Monthly", 0) or 0)
        location["healthcareOutOfPocket"] = float(cost_profile.get("healthcareOutOfPocketMonthly", 0) or 0)

    has_location_data = post_service and any(v > 0 for v in location.values())
    monthly = (
        {key: (location[key] if location[key] > 0 else manual[key]) for key in manual}
        if has_location_data
        else manual
    )

    total_monthly = sum(monthly.values()) or 1.0
    scale = (override_total_monthly / total_monthly) if override_total_monthly is not None else 1.0
    # Researched location costs are 2026 prices; typed amounts are current at the plan's start.
    return {
        key: _value(amount * scale * 12, growth.get(key, 0.025),
                    year_index if has_location_data and location[key] > 0 else plan_index)
        for key, amount in monthly.items()
    }


def _segment_tax_profile(segment: YearSegment, domains: dict, salary_annualized: float) -> dict:
    if segment.activity_type == "active_duty":
        return _domain_lookup(domains, "tax_profiles", "active_duty_default") or {}
    if segment.activity_type == "grad_school":
        program = _domain_lookup(domains, "programs", segment.program_id) if segment.program_id else None
        profile_id = (program or {}).get("taxProfileId") or "phd_ca"
        return _domain_lookup(domains, "tax_profiles", profile_id) or {}
    if segment.activity_type in ("tech_career", "research_career"):
        threshold = _rule(domains, "high_income_salary_threshold", field="valueNumber", default=200000)
        profile_id = "civilian_mid_default_ca" if salary_annualized < threshold else "civilian_high_default"
        return _domain_lookup(domains, "tax_profiles", profile_id) or {}
    if segment.activity_type == "retire":
        return _domain_lookup(domains, "retirement_tax_profiles", "retirement_income_default") or {}
    if segment.service_status == "military_retired":
        return _domain_lookup(domains, "tax_profiles", "retirement_transition_default") or {}
    return {"id": "gap_year_tax_free", "federalRate": 0.0, "stateRate": 0.0}


def _profile_cost(profile: dict, calendar_year: int, family: bool, people: int) -> float:
    """A healthcare profile's annual premium for one year: family or individual
    tier (or per person), grown from the year the figure is quoted for."""
    if profile.get("perPerson"):
        base = float(profile.get("annualCost", 0) or 0) * people
    elif family and profile.get("annualCostFamily") is not None:
        base = float(profile.get("annualCostFamily") or 0)
    else:
        base = float(profile.get("annualCost", 0) or 0)
    cost_year = int(profile.get("costYear", 2026) or 2026)
    near = float(profile.get("inflationRate", 0) or 0)
    long_rate = profile.get("longRunInflationRate")
    long_from = profile.get("longRunFromYear")
    if isinstance(long_rate, (int, float)) and isinstance(long_from, (int, float)):
        # Near-term rate until the switch year, then the long-run rate.
        switch = int(long_from)
        near_years = max(min(calendar_year, switch - 1) - cost_year, 0)
        long_years = max(calendar_year - max(switch - 1, cost_year), 0)
        return base * (1 + near) ** near_years * (1 + float(long_rate)) ** long_years
    return base * (1 + near) ** max(calendar_year - cost_year, 0)


def _segment_healthcare(segment: YearSegment, domains: dict, age: int, calendar_year: int = 2026,
                        family: bool = False) -> tuple[float, str]:
    """Annual health-coverage premiums for the segment (before proration) and the profile id.

    * Active duty: $0.
    * Military retiree: TRICARE Select Group A enrollment fee until 65, then
      TRICARE For Life — whose only cost is the Medicare Part B premium.
    * Everyone else: employer plan while working a civilian job, unsubsidized
      marketplace in years without one, Medicare + Medigap + Part D at 65.
    `family` is True while the household has a dependent; at 65+ Medicare is
    priced per person (you plus one dependent, assumed to be a spouse)."""
    medicare = _domain_lookup(domains, "medicare_profiles", "medicare_baseline") or {}
    medicare_age = int(medicare.get("startAge", 65))
    people = 2 if family else 1

    if segment.activity_type == "active_duty":
        return 0.0, "active_duty_covered"
    if segment.service_status == "military_retired":
        if age >= medicare_age:
            profile = _domain_lookup(domains, "healthcare_profiles", "tricare_for_life") or {}
            return _profile_cost(profile, calendar_year, family, people), "tricare_for_life"
        profile = _domain_lookup(domains, "healthcare_profiles", "tricare_select_retiree") or {}
        return _profile_cost(profile, calendar_year, family, people), "tricare_select_retiree"
    if segment.activity_type == "grad_school":
        return 0.0, "university_funded_healthcare"
    if age >= medicare_age:
        # Part B (same premium a retiree pays under TFL) + Medigap & Part D.
        part_b = _domain_lookup(domains, "healthcare_profiles", "tricare_for_life") or {}
        return (_profile_cost(part_b, calendar_year, family, people)
                + _profile_cost(medicare, calendar_year, family, people)), "medicare_baseline"
    profile_id = "marketplace_gap_year" if segment.activity_type in ("gap", "retire") else "civilian_employer_plan"
    profile = _domain_lookup(domains, "healthcare_profiles", profile_id) or {}
    return _profile_cost(profile, calendar_year, family, people), profile_id


def _ss_annual(scenario: ScenarioV2, domains: dict, age: int, auto_monthly: float | None = None,
               years_from_today: int = 0) -> float:
    """Annual benefit in a year. Auto mode starts from the SSA-formula monthly
    amount at the claim age (already includes the claiming factor)."""
    ret = scenario.retirement
    if not ret.social_security_enabled or age < ret.ss_claim_age:
        return 0.0
    if ret.ss_mode == "auto":
        if not auto_monthly:
            return 0.0
        years_claimed = age - int(ret.ss_claim_age)
        return auto_monthly * 12 * ss_cola_factor(years_claimed)
    if ret.ss_fra_monthly <= 0:
        return 0.0
    # SSA statement amount: today's dollars at full retirement age, grown by
    # COLAs from today, with the early/delayed claiming factor.
    factor_record = _domain_lookup(domains, "ss_claim_factors", f"ss_claim_{int(ret.ss_claim_age)}") or {"factor": 1.0}
    return ret.ss_fra_monthly * 12 * float(factor_record["factor"]) * ss_cola_factor(years_from_today)


def _ss_taxable_portion(ss_annual: float, other_gross: float, domains: dict) -> float:
    """Simplified IRS provisional-income inclusion (0% / 50% / 85%), capped at 85%."""
    if ss_annual <= 0:
        return 0.0
    thresholds = _domain_lookup(domains, "ss_taxation_thresholds", "ss_tax_single") or {}
    lower = float(thresholds.get("lowerThreshold", 25000))
    upper = float(thresholds.get("upperThreshold", 34000))
    cap = float(thresholds.get("maxInclusion", 0.85))
    provisional = other_gross + 0.5 * ss_annual
    if provisional <= lower:
        return 0.0
    if provisional <= upper:
        return 0.5 * ss_annual
    return cap * ss_annual


def _rmd_for_age(domains: dict, age: int, trad_balance: float) -> float:
    record = _domain_lookup(domains, "rmd_divisors", f"rmd_{age}")
    if not record or trad_balance <= 0:
        return 0.0
    return trad_balance / float(record["divisor"])


def _ss_summary(scenario, estimate, earnings, assumed_grades, birth_year, domains) -> dict:
    """What the Path Builder shows: the benefit at each claim age from the same
    earnings record, plus how it was worked out."""
    from .social_security import monthly_at_claim

    if not scenario.retirement.social_security_enabled:
        return {"enabled": False}
    def record(claim_age: int) -> dict:
        return {y: v for y, v in earnings.items() if y < birth_year + claim_age}

    by_age = {}
    for claim_age in range(62, 71):
        by_age[str(claim_age)] = monthly_at_claim(record(claim_age), birth_year, claim_age, domains)["monthlyAtClaim"]
    claim = int(scenario.retirement.ss_claim_age)
    detail = monthly_at_claim(record(claim), birth_year, claim, domains)
    return {
        "enabled": True, "mode": scenario.retirement.ss_mode,
        "birthYear": birth_year, "claimAge": int(scenario.retirement.ss_claim_age),
        "monthlyByClaimAge": by_age, "detail": detail,
        "earnings": {str(y): round(v) for y, v in sorted(earnings.items()) if v > 0},
        "assumedPastGrades": assumed_grades,
    }


def _residency_state(tax_residency: list[dict], calendar_year: int) -> str | None:
    state = None
    for entry in tax_residency:
        if int(entry.get("fromYear", 0) or 0) <= calendar_year:
            state = str(entry["stateCode"]).upper()
    return state


def state_income_tax(record: dict, taxable_income: float) -> float:
    """State income tax for a single filer: brackets on income after the standard
    deduction and personal exemption, less any personal credit (2026 tables)."""
    if record.get("type") == "none" or not record.get("brackets"):
        return 0.0
    income = taxable_income - float(record.get("stdDeductionSingle") or 0) - float(record.get("personalExemptionSingle") or 0)
    if income <= 0:
        return 0.0
    brackets = sorted((float(low), float(rate)) for low, rate in record["brackets"])
    tax = 0.0
    for i, (low, rate) in enumerate(brackets):
        high = brackets[i + 1][0] if i + 1 < len(brackets) else float("inf")
        if income > low:
            tax += (min(income, high) - low) * rate
    return max(tax - float(record.get("personalCreditSingle") or 0), 0.0)


def _state_pension_taxable_share(record: dict, pension_annual: float) -> float:
    treatment = record.get("militaryRetiredPayTreatment", "taxed")
    if treatment in ("exempt", "none"):
        return 0.0
    if treatment == "partial":
        amount = record.get("militaryRetiredPayExemptAmount")
        share = record.get("militaryRetiredPayExemptShare")
        if amount:
            return max(pension_annual - float(amount), 0.0) / pension_annual
        if share:
            return 1.0 - float(share)
    return 1.0


def _serialize_lines(final_lines: dict[str, dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for line_id, entry in final_lines.items():
        if abs(entry["calc"]) < 0.005 and abs(entry["value"]) < 0.005 and not entry.get("status") and not entry.get("notes"):
            continue
        item = {
            "calc": _round(entry["calc"]),
            "value": _round(entry["value"]),
            "months": round(float(entry["months"]), 3),
        }
        if entry.get("overridden"):
            item["overridden"] = True
        if entry.get("status"):
            item["status"] = entry["status"]
        if entry.get("notes"):
            item["notes"] = entry["notes"]
        out[line_id] = item
    return out


def ss_cola_factor(years_claimed: int) -> float:
    from .social_security import load as _ss_load

    return (1 + float(_ss_load().get("projection", {}).get("cola", 0.025))) ** max(years_claimed, 0)


def project_scenario_v2(
    scenario: ScenarioV2 | dict,
    planner_profile: dict,
    reference_tables: dict,
    manual_inputs: dict,
    reference_domains: dict | None = None,
) -> tuple[list[dict], dict]:
    """Project a composable V2 scenario with the full retirement lifecycle."""
    if isinstance(scenario, dict):
        scenario = ScenarioV2.from_dict(scenario)
    domains = merge_v2_reference_domains(
        hydrate_military_reference_domains(reference_domains or REFERENCE_DOMAINS, planner_profile)
    )

    base_year = int(planner_profile["baseYear"])
    start_age = int(planner_profile["startAge"])
    # Balances are as of the start of this year. Earlier years are history: they
    # shape pay, stations and Social Security but aren't projected again.
    plan_start = max(int(planner_profile.get("planStartYear") or base_year), base_year)
    projection_years = int(planner_profile["projectionYears"])
    default_location = planner_profile.get("defaultLocationId", "sacramento_ca")

    expense_inputs = flatten_manual_finance_group(manual_inputs.get("expenses", []))
    asset_inputs = flatten_manual_finance_group(manual_inputs.get("assets", []))
    override_living_monthly = scenario.overrides.get("monthlyLivingExpenses")

    growth_policy = _domain_lookup(domains, "investment_policies", "portfolio_growth_core") or {}
    return_rate = float(growth_policy.get("annualReturnRate", 0.07))
    savings_plan = resolve_savings_plan(manual_inputs)
    withdrawal_rate = float(growth_policy.get("withdrawalRate", 0.04))
    inflation = _rule(domains, "inflation_general_default", default=0.025)
    # VA compensation and military retired pay get the same statutory COLA as
    # Social Security (one rule: ss_cola_default).
    va_cola = _rule(domains, "ss_cola_default", default=0.025)
    capital_gains_rate = _rule(domains, "capital_gains_rate_default", default=0.15)
    match_rate_default = _rule(domains, "employer_match_effective_default", default=0.04)
    gi_months_total = int(_rule(domains, "gi_bill_usage_default", field="valueNumber", default=36))

    # --- Opening account ledger from Manual Finance assets --------------------
    def held(*item_ids: str) -> float:
        return sum(_manual_asset_amount_any(asset_inputs, [item_id]) for item_id in item_ids)

    accounts = {
        "cash": held("asset_checking", "checking_accounts", "asset_savings", "savings_accounts",
                     "emergency_savings", "cash_on_hand", "money_market_accounts", "certificates_of_deposit"),
        # mutual_funds: plans saved before assets were listed by account.
        "brokerage": held("asset_brokerage", "stocks_bonds", "mutual_funds"),
        "rothIra": held("asset_roth_ira", "ira_pensions"),
        "tspRoth": held("asset_tsp", "tsp"),
        "trad401k": held("k401_403b", "traditional_ira"),
    }
    brokerage_basis = accounts["brokerage"]
    cash_floor = accounts["cash"]  # preserve the starting reserve as the floor

    exit = scenario.service_exit
    is_military_retirement = exit.type == "military_retirement"
    pension_info = derive_high3_pension(domains, planner_profile, exit.year, exit.month) if is_military_retirement else None
    pension_cola = _rule(domains, "ss_cola_default", default=0.025)
    va = _domain_lookup(domains, "va_disability", scenario.selected_va_rating_id)

    withdrawal_age = float(scenario.retirement.withdrawal_age_years)
    edu_rules = load_education_rules()
    edu_ledger = {
        "giRemaining": int(edu_rules.get("giEntitlementMonths", gi_months_total) or gi_months_total),
        "giUsed": 0.0,
        "vreUsed": 0.0,
    }
    pay_data = load_military_pay_2026()
    pay_data_year = int(pay_data.get("effectiveYear", 2026) or 2026)
    military_raise = _rule(domains, "military_raise_default", default=0.035)
    category_growth = expense_growth_rates(domains)
    wage_growth = _rule(domains, "wage_growth_default", default=0.035)
    tuition_growth = _rule(domains, "tuition_growth_default", default=0.03)
    service_dependents = bool((planner_profile.get("serviceProfile") or {}).get("dependents", False))
    tax_residency = sorted(
        [entry for entry in planner_profile.get("taxResidency") or [] if entry.get("stateCode")],
        key=lambda entry: int(entry.get("fromYear", 0) or 0),
    )
    household_categories: dict[str, dict] = {}
    # Social Security: covered earnings by year (past military pay rebuilt from
    # official tables + this path's projected pay/salary), benefit from SSA's formula.
    from .social_security import monthly_at_claim, past_military_earnings

    birth_year = base_year - start_age
    covered_earnings, assumed_grades = past_military_earnings(pay_data, planner_profile, base_year)
    ss_estimate: dict | None = None

    rows: list[YearProjection] = []
    totals = {"gross": 0.0, "taxFree": 0.0, "taxes": 0.0, "healthcare": 0.0, "netCf": 0.0,
              "match": 0.0, "unfunded": 0.0, "pensionPaid": 0.0, "ssPaid": 0.0}
    depletion_age: int | None = None
    pension_start_year: int | None = None
    ss_start_year: int | None = None

    for year_index in range(projection_years):
        calendar_year = base_year + year_index
        age = start_age + year_index
        # Years since the amounts you typed (budget, savings, balances) were current.
        plan_index = max(calendar_year - plan_start, 0)
        segments = resolve_year_segments(scenario, planner_profile, year_index)
        lead = dominant_segment(segments)

        year_lines = YearLines()
        contributions_by_account: dict[str, float] = {key: 0.0 for key in accounts}
        employer_match = 0.0
        placeholders = {"bonusPlaceholder": 0.0, "rsuPlaceholder": 0.0}
        segments_meta: list[dict[str, Any]] = []
        rate_samples: list[tuple[float, float, float]] = []  # (weight, fed, state)

        post_exit = any(seg.service_status != "active_duty" for seg in segments)
        # Family (health coverage, VR&E rate) vs. allowance dependents: BAH /
        # OHA / COLA use with-dependent rates only for dependents living with you.
        household_dep = household_has_dependents(planner_profile, calendar_year)
        dependents = service_dependents if household_dep is None else household_dep
        allowance_dep = household_has_dependents(planner_profile, calendar_year, for_allowances=True)
        allowance_dependents = service_dependents if allowance_dep is None else allowance_dep
        residency = _residency_state(tax_residency, calendar_year)

        for seg in segments:
            f = seg.fraction
            months = float(seg.months)
            taxable: list[tuple[str, float]] = []
            salary_annualized = 0.0
            funded_this_year = True
            program = None

            location_id = _segment_location_id(seg, domains, default_location)
            location = _domain_lookup(domains, "locations", location_id)
            cost_profile = _domain_lookup(domains, "location_cost_profiles", (location or {}).get("costProfileId"))
            # Rent growth also projects the OHA ceiling forward (OHA tracks local rents).
            expense_growth = category_growth["housing"]
            allowance = None

            if seg.activity_type == "active_duty":
                pay = _military_pay_for_year(domains, calendar_year)
                year_lines.add("basePay", pay["basePay"] * f, months)
                taxable.append(("basePay", pay["basePay"] * f))
                year_lines.add("bas", pay["bas"] * f, months)
                if seg.station_index is not None:
                    allowance = station_allowances(
                        domains, pay_data, location, location_id, seg.housing or "off_base", pay["payGrade"], allowance_dependents,
                        calendar_year - pay_data_year, military_raise, expense_growth,
                        yos=int(pay.get("yos") or 0),
                    )
                    if allowance["bah"] > 0:
                        year_lines.add("bah", allowance["bah"] * months, months)
                    for missing in allowance["missing"]:
                        target = "bah" if missing.startswith("BAH") else "cola" if missing.startswith("COLA") else "oha"
                        line = year_lines.get(target)
                        line.status = "missing_official_rate"
                        line.note(f"{missing}: no official DTMO rate is loaded, so it pays $0 here. "
                                  "Enter the DTMO figure in Assumptions.")
                    if allowance["cola"] > 0:
                        year_lines.add("cola", allowance["cola"] * months, months)
                    if allowance["ua"] > 0:
                        year_lines.add("ua", allowance["ua"] * months, months).note(
                            "Flat OHA utility/maintenance allowance, paid on top of rent.")
                    for note in allowance["notes"]:
                        year_lines.get("bah" if not allowance["overseas"] else "oha").note(note)
                    if allowance["onBase"]:
                        year_lines.get("bah" if not allowance["overseas"] else "oha").note(
                            "Living in government quarters — no housing allowance; housing is provided.")
                else:
                    year_lines.add("bah", pay["bah"] * f, months)
            else:
                # Pension (military retirement only), with COLA from the exit year.
                if is_military_retirement and pension_info:
                    pension_annual = pension_info["annualAtRetirement"] * ((1 + pension_cola) ** seg.years_since_exit)
                    year_lines.add("pension", pension_annual * f, months)
                    taxable.append(("pension", pension_annual * f))
                    if pension_start_year is None:
                        pension_start_year = calendar_year
                # VA disability for any post-service segment.
                if scenario.use_va and va:
                    years_since_service = max(calendar_year - exit.year, 0)
                    va_annual = float(va.get("annual", 0)) * ((1 + va_cola) ** years_since_service)
                    year_lines.add("va", va_annual * f, months)

                if seg.activity_type == "grad_school":
                    program = _domain_lookup(domains, "programs", seg.program_id) if seg.program_id else None
                    funded_this_year, stipend = _stipend_for(program, seg)
                    stipend *= (1 + wage_growth) ** year_index  # quoted in 2026 dollars
                    if stipend > 0:
                        year_lines.add("stipend", stipend * f, months)
                        taxable.append(("stipend", stipend * f))
                    elif program:
                        year_lines.get("stipend").note(
                            "No stipend this year — the program's funded years are used up or it isn't funded.")
                    edu_ledger = _apply_education(
                        year_lines, seg, program, domains, edu_rules, edu_ledger, scenario, dependents,
                        funded_this_year,
                        price={
                            "tuition": (1 + tuition_growth) ** year_index,
                            "housing": (1 + military_raise) ** year_index,  # MHA = E-5 BAH
                            "cola": (1 + va_cola) ** year_index,
                        },
                    )
                elif seg.activity_type in ("tech_career", "research_career"):
                    career = _career_profile(reference_tables, seg.career_profile_id) or {}
                    # Your own starting salary / raise for this block, if set,
                    # replace the company preset's (bonus, RSU, match % stay).
                    block_ov = seg.block_overrides or {}
                    start_annual = block_ov.get("salaryStartAnnual")
                    if isinstance(start_annual, (int, float)) and start_annual > 0:
                        growth = block_ov.get("salaryGrowthRate")
                        career = {**career, "baseSalary": float(start_annual), "compSegments": [],
                                  "growthRate": float(growth) if isinstance(growth, (int, float))
                                  else float(career.get("growthRate", 0.03) or 0.03)}
                    elif isinstance(block_ov.get("salaryGrowthRate"), (int, float)):
                        career = {**career, "compSegments": [], "growthRate": float(block_ov["salaryGrowthRate"])}
                    # Offers are in today's (2026) dollars: a job that starts later
                    # starts higher by market wage growth up to its first year.
                    start_index = seg.block_start_month_index // 12
                    salary_annualized = salary_for_year(career, seg.years_in_activity) * (1 + wage_growth) ** start_index
                    year_lines.add("salary", salary_annualized * f, months)
                    taxable.append(("salary", salary_annualized * f))
                    placeholders["bonusPlaceholder"] += salary_annualized * float(career.get("bonusPct", 0) or 0) * f
                    placeholders["rsuPlaceholder"] += float(career.get("annualRsu", 0) or 0) * f
                    match_rate = float(career.get("employerMatchRate", match_rate_default) or match_rate_default)
                    employer_match += salary_annualized * match_rate * f

            # Taxes for this segment (flat effective rates on taxable gross),
            # attributed to each taxable line so edits carry their taxes.
            tax_profile = _segment_tax_profile(seg, domains, salary_annualized)
            fed_rate = float(tax_profile.get("federalRate", 0) or 0)
            state_rate = float(tax_profile.get("stateRate", 0) or 0)
            if seg.activity_type == "retire":
                override_rate = scenario.overrides.get("retirementStateTaxRate")
                if isinstance(override_rate, (int, float)):
                    state_rate = float(override_rate)
            state_record = _domain_lookup(domains, "state_tax_rates", residency) if residency else None
            pension_taxable_share = 1.0
            if state_record:
                # Annualized income this segment, with the state's military-retirement exclusion applied.
                annual = {line_id: amount / f for line_id, amount in taxable} if f else {}
                pension_annual = annual.get("pension", 0.0)
                if pension_annual > 0:
                    pension_taxable_share = _state_pension_taxable_share(state_record, pension_annual)
                base = sum(v for k, v in annual.items() if k != "pension") + pension_annual * pension_taxable_share
                state_rate = state_income_tax(state_record, base) / base if base > 0 else 0.0
            for line_id, amount in taxable:
                line_state = state_rate * (pension_taxable_share if line_id == "pension" else 1.0)
                line = year_lines.get(line_id)
                line.fed_tax += amount * fed_rate
                line.state_tax += amount * line_state
            rate_samples.append((months, fed_rate, state_rate))

            # Health coverage. Grad years without funding pay the school plan.
            seg_health, _health_id = _segment_healthcare(seg, domains, age, calendar_year, bool(dependents))
            if seg.activity_type == "grad_school" and seg_health == 0 and program and not funded_this_year:
                seg_health = float(program.get("healthInsuranceAnnual", 0) or 0)
            health_line = year_lines.add("healthcare", seg_health * f, months)
            who = "you and your spouse" if dependents else "you"
            per_person = seg_health / (2 if dependents else 1) / 12 if seg_health else 0.0
            health_note = {
                "active_duty_covered": "Active duty: TRICARE Prime at no cost.",
                "tricare_select_retiree": f"Military retiree: TRICARE Select Group A {'family' if dependents else 'individual'} enrollment fee (rises with the retiree COLA).",
                "tricare_for_life": f"TRICARE For Life: no TRICARE premium, but Medicare Part B is required for {who} (${per_person:,.0f}/mo each this year). "
                                    "Spouse assumed to reach 65 the same year as you.",
                "medicare_baseline": f"Medicare at 65 for {who}: Part B + Medigap Plan G + Part D (estimate for the supplements).",
                "civilian_employer_plan": f"Employer plan, your share of the premium ({'family' if dependents else 'single'} coverage).",
                "marketplace_gap_year": f"No employer plan: unsubsidized marketplace premium ({'family' if dependents else 'single'}, estimate).",
                "university_funded_healthcare": "Grad school: covered by the program while funded.",
            }.get(_health_id)
            if health_note:
                health_line.note(health_note)

            # Living expenses for this segment's location. The current duty
            # station uses your own Finance numbers; later stations and
            # post-service blocks use the location's researched costs.
            uses_location_costs = seg.activity_type != "active_duty" or (seg.station_index or 0) > 0
            seg_expenses = _blended_expense_breakdown(
                expense_inputs, cost_profile, category_growth, year_index, plan_index,
                float(override_living_monthly) if override_living_monthly is not None else None,
                post_service=uses_location_costs,
            )
            on_base = bool(allowance and allowance["onBase"])
            for key, value in seg_expenses.items():
                if on_base and key in ("housing", "utilities"):
                    line = year_lines.get(key)
                    line.status = "quarters"
                    line.note("Government quarters — provided while on base.")
                    continue
                year_lines.add(key, value * f, months)
            if allowance and allowance["overseas"] and not on_base:
                cap = allowance["ohaCap"]
                housing_line = year_lines.get("housing")
                # Off-base overseas housing: rent is taken to be the full OHA
                # rental allowance — you receive it and all of it goes to rent,
                # so OHA and rent net to $0. (Type a different rent in the
                # year editor to model renting above or below the cap.)
                local_rent = seg_expenses.get("housing", 0.0) * f
                housing_line.calc -= local_rent
                rent_monthly = cap
                if cap > 0:
                    year_lines.add("housing", cap * months, 0)
                    housing_line.status = "covered"
                    housing_line.note(
                        f"Rent = your full OHA (${cap:,.0f}/mo) — it all goes to rent, so OHA and rent net to $0.")
                else:
                    housing_line.status = "pending_official_rate"
                    housing_line.note(
                        "Official OHA rate not entered yet — OHA and rent are both held at $0 (they net to $0 once "
                        "the DTMO figure is entered).")
                oha_monthly = rent_monthly if cap > 0 else 0.0
                year_lines.add("oha", oha_monthly * months, months)
                prior = year_lines.oha_months
                year_lines.oha_months += months
                year_lines.oha_cap_monthly = (
                    (year_lines.oha_cap_monthly * prior + cap * months) / year_lines.oha_months
                )
                if cap > 0:
                    cur = allowance["currency"]
                    official = allowance["ohaCapOfficialLocal"]
                    if allowance["projected"]:
                        year_lines.get("oha").note(
                            f"Full DTMO OHA rental allowance: {cur} {official:,.2f}/mo "
                            f"({allowance.get('source', 'DTMO')}), projected to {cur} {cap * allowance['roe']:,.0f} "
                            f"(${cap:,.0f}) for {calendar_year} as local rents rise. All of it goes to rent.")
                    else:
                        year_lines.get("oha").note(
                            f"Full DTMO OHA rental allowance: {cur} {official:,.2f} "
                            f"(${cap:,.0f})/mo ({allowance.get('source', 'DTMO')}). All of it goes to rent.")
                if allowance["ua"] > 0:
                    year_lines.get("utilities").note("Offset by the OHA utility allowance.")
                # MIHA: one-time move-in allowance in the first month at the station,
                # matched by the move-in costs it reimburses.
                if allowance["miha"] > 0 and seg.block_start_month_index // 12 == year_index:
                    year_lines.add("miha", allowance["miha"], 1).note(
                        "One-time Move-In Housing Allowance (DTMO) in your first month.")
                    move_in = year_lines.add("moveIn", allowance["miha"], 1)
                    move_in.status = "covered"
                    move_in.note("Move-in costs (fees, appliances, hookups) reimbursed by MIHA — nets to $0.")

            segments_meta.append({
                "blockId": seg.block_id, "type": seg.block_type, "months": seg.months,
                "phaseLabel": seg.phase_label, "activityType": seg.activity_type,
                "locationId": location_id, "locationLabel": (location or {}).get("label"),
                "housing": seg.housing, "benefit": seg.benefit,
            })

        # Household members' costs (user-entered, whole years).
        for item in household_lines(planner_profile, calendar_year):
            # Entered in today's (base-year) dollars; grows like its category.
            key = _category_field_map().get(item["category"], item["category"])
            hh_growth = category_growth.get(key, category_growth["miscellaneous"])
            year_lines.add(item["id"], item["monthly"] * 12.0 * (1 + hh_growth) ** plan_index, 12.0)
            household_categories[item["id"]] = item

        # Planned contributions, one line per account (editable per year).
        add_contribution_lines(
            year_lines, segments, savings_plan,
            contribution_limits(domains, calendar_year, age, inflation),
            growth=(1 + inflation) ** plan_index,
        )

        weight = sum(w for w, _, _ in rate_samples) or 1.0
        fallback_tax = (
            sum(w * fed for w, fed, _ in rate_samples) / weight,
            sum(w * st for w, _, st in rate_samples) / weight,
        )
        final_lines = resolve_year_lines(year_lines, scenario.line_overrides, calendar_year, fallback_tax)

        gross = 0.0
        tax_free = 0.0
        federal_tax = 0.0
        state_tax = 0.0
        living = 0.0
        healthcare = 0.0
        income_breakdown: dict[str, Any] = {
            "militaryBasePay": 0.0, "militaryBah": 0.0, "militaryBas": 0.0, "militaryOha": 0.0,
            "militaryUa": 0.0, "militaryCola": 0.0, "militaryMiha": 0.0, "pension": 0.0,
            "salaryBase": 0.0, "phdStipend": 0.0, "vaCompensation": 0.0,
            "giBillHousing": 0.0, "giBillBooks": 0.0, "vreSubsistence": 0.0, "tuitionPaidByVa": 0.0,
            "socialSecurity": 0.0, **placeholders,
        }
        expense_breakdown_total: dict[str, float] = {key: 0.0 for key in LIVING_LINE_IDS}
        expense_breakdown_total["tuitionFees"] = 0.0
        for line_id, entry in final_lines.items():
            value = entry["value"]
            definition = LINE_BY_ID.get(line_id)
            if definition is None:  # household member line
                category = household_categories.get(line_id, {}).get("category", "miscellaneous")
                if category not in expense_breakdown_total:
                    category = "miscellaneous"
                expense_breakdown_total[category] += value
                living += value
                continue
            if definition["kind"] == "saving":
                contributions_by_account[LINE_TO_ACCOUNT[line_id]] += value
            elif definition["kind"] == "income":
                income_breakdown[definition["breakdown"]] = income_breakdown.get(definition["breakdown"], 0.0) + value
                if definition.get("taxable"):
                    gross += value
                else:
                    tax_free += value
                federal_tax += entry.get("fedTax", 0.0)
                state_tax += entry.get("stateTax", 0.0)
            elif line_id == "healthcare":
                healthcare += value
            else:
                expense_breakdown_total[definition["breakdown"]] = expense_breakdown_total.get(definition["breakdown"], 0.0) + value
                living += value

        # Social Security covered earnings this year (military basic pay, salary).
        covered_earnings[calendar_year] = (
            final_lines.get("basePay", {}).get("value", 0.0) + final_lines.get("salary", {}).get("value", 0.0)
        )
        if calendar_year < plan_start:
            continue
        if (scenario.retirement.ss_mode == "auto" and ss_estimate is None
                and age >= int(scenario.retirement.ss_claim_age)):
            ss_estimate = monthly_at_claim(
                {y: v for y, v in covered_earnings.items() if y < calendar_year},
                birth_year, int(scenario.retirement.ss_claim_age), domains,
            )
        # Social Security (independent of blocks once claimed).
        ss_annual = _ss_annual(
            scenario, domains, age, (ss_estimate or {}).get("monthlyAtClaim"), years_from_today=plan_index,
        ) if post_exit else 0.0
        if ss_annual > 0:
            ss_taxable = _ss_taxable_portion(ss_annual, gross, domains)
            gross += ss_taxable
            tax_free += ss_annual - ss_taxable
            income_breakdown["socialSecurity"] = ss_annual
            retirement_fed = float((_domain_lookup(domains, "retirement_tax_profiles", "retirement_income_default") or {}).get("federalRate", 0.12))
            federal_tax += ss_taxable * retirement_fed
            totals["ssPaid"] += ss_annual
            final_lines["socialSecurity"] = {
                "calc": ss_annual, "value": ss_annual, "months": 12.0, "overridden": False,
                "status": None, "notes": [], "fedTax": ss_taxable * retirement_fed, "stateTax": 0.0,
            }
            if ss_start_year is None:
                ss_start_year = calendar_year

        if income_breakdown["pension"] > 0 and pension_start_year is None:
            pension_start_year = calendar_year
        retirement_contributions = sum(contributions_by_account.values())
        taxes = federal_tax + state_tax
        net_cash_flow = gross + tax_free - taxes - healthcare - living - retirement_contributions
        # Whatever is left is kept: it tops cash up to the target, then goes to the brokerage.
        cash_target = savings_plan["cashTarget"] * (1 + inflation) ** plan_index
        leftover = max(net_cash_flow, 0.0)
        leftover_to_cash = min(leftover, max(cash_target - accounts["cash"], 0.0))
        surplus_invested = leftover - leftover_to_cash

        # --- Ledger update ---------------------------------------------------
        growth_by_account = {key: (accounts[key] * return_rate if key != "cash" else 0.0) for key in accounts}
        for key, value in growth_by_account.items():
            accounts[key] += value
        for key, value in contributions_by_account.items():
            accounts[key] += value
        accounts["trad401k"] += employer_match
        accounts["cash"] += leftover_to_cash
        accounts["brokerage"] += surplus_invested
        brokerage_basis += surplus_invested

        # Cover any deficit; in retirement also honor fixed-annual withdrawals.
        deficit = max(-net_cash_flow, 0.0) - surplus_invested if net_cash_flow < 0 else 0.0
        in_retire_block = any(seg.activity_type == "retire" for seg in segments)
        if in_retire_block and scenario.retirement.withdrawal_policy == "fixed_annual":
            deficit = max(deficit, float(scenario.retirement.fixed_annual_withdrawal))

        withdrawals = {"cash": 0.0, "brokerage": 0.0, "trad401k": 0.0, "tspRoth": 0.0, "rothIra": 0.0, "taxesOnWithdrawals": 0.0}
        unfunded = 0.0
        rmd_amount = 0.0

        if deficit > 0:
            need = deficit
            take_cash = min(max(accounts["cash"] - cash_floor, 0.0), need)
            accounts["cash"] -= take_cash
            withdrawals["cash"] = take_cash
            need -= take_cash

            if need > 0 and accounts["brokerage"] > 0:
                gain_fraction = max(1 - (brokerage_basis / accounts["brokerage"] if accounts["brokerage"] else 1.0), 0.0)
                effective_tax = gain_fraction * capital_gains_rate
                gross_needed = need / max(1 - effective_tax, 1e-9)
                take = min(accounts["brokerage"], gross_needed)
                tax_on_sale = take * effective_tax
                accounts["brokerage"] -= take
                brokerage_basis = max(brokerage_basis - take * (1 - gain_fraction), 0.0)
                withdrawals["brokerage"] = take
                withdrawals["taxesOnWithdrawals"] += tax_on_sale
                need -= take - tax_on_sale

            if need > 0 and age >= withdrawal_age:
                retirement_tax = _domain_lookup(domains, "retirement_tax_profiles", "retirement_income_default") or {}
                trad_rate = float(retirement_tax.get("federalRate", 0.12)) + float(retirement_tax.get("stateRate", 0.07))
                gross_needed = need / max(1 - trad_rate, 1e-9)
                take = min(accounts["trad401k"], gross_needed)
                accounts["trad401k"] -= take
                withdrawals["trad401k"] = take
                withdrawals["taxesOnWithdrawals"] += take * trad_rate
                need -= take * (1 - trad_rate)

                for roth_key in ("tspRoth", "rothIra"):
                    if need <= 0:
                        break
                    take = min(accounts[roth_key], need)
                    accounts[roth_key] -= take
                    withdrawals[roth_key] = take
                    need -= take

            if need > 1e-6:
                unfunded = need
                totals["unfunded"] += need
                if depletion_age is None and sum(accounts[key] for key in INVESTED_ACCOUNTS) <= 1.0:
                    depletion_age = age

        # RMDs on traditional balances from age 73 (withdraw max(spending, RMD)).
        if age >= 73:
            rmd_amount = _rmd_for_age(domains, age, accounts["trad401k"])
            extra_rmd = max(rmd_amount - withdrawals["trad401k"], 0.0)
            if extra_rmd > 0:
                take = min(accounts["trad401k"], extra_rmd)
                retirement_tax = _domain_lookup(domains, "retirement_tax_profiles", "retirement_income_default") or {}
                trad_rate = float(retirement_tax.get("federalRate", 0.12)) + float(retirement_tax.get("stateRate", 0.07))
                accounts["trad401k"] -= take
                after_tax = take * (1 - trad_rate)
                accounts["brokerage"] += after_tax  # reinvest unused after-tax RMD proceeds
                brokerage_basis += after_tax
                withdrawals["trad401k"] += take
                withdrawals["taxesOnWithdrawals"] += take * trad_rate

        # Cash above the target (e.g. a large opening balance) moves to the brokerage.
        excess_cash = accounts["cash"] - cash_target
        if excess_cash > 0:
            accounts["cash"] -= excess_cash
            accounts["brokerage"] += excess_cash
            brokerage_basis += excess_cash

        portfolio = sum(accounts.values())
        totals["gross"] += gross
        totals["taxFree"] += tax_free
        totals["taxes"] += taxes + withdrawals["taxesOnWithdrawals"]
        totals["healthcare"] += healthcare
        totals["netCf"] += net_cash_flow
        totals["match"] += employer_match
        totals["pensionPaid"] += income_breakdown["pension"]

        real_factor = 1.0 / ((1 + inflation) ** plan_index)
        expense_breakdown_total["healthcareProgramCost"] = healthcare
        expense_breakdown_total["livingExpensesTotal"] = living

        rows.append(
            YearProjection(
                scenario_id=scenario.id,
                year_index=year_index,
                calendar_year=calendar_year,
                age=age,
                phase_id=lead.phase_id,
                phase_label=lead.phase_label,
                service_status=lead.service_status,
                activity_type=lead.activity_type,
                gross_income=gross,
                tax_free_income=tax_free,
                taxes=taxes,
                healthcare_cost=healthcare,
                living_expenses=living,
                retirement_savings=retirement_contributions,
                net_cash_flow=net_cash_flow,
                portfolio=portfolio,
                positive_surplus_invested=surplus_invested,
                income_breakdown=income_breakdown,
                expense_breakdown=expense_breakdown_total,
                tax_breakdown={"federalTax": federal_tax, "stateTax": state_tax,
                               "withdrawalTax": withdrawals["taxesOnWithdrawals"],
                               "totalTaxes": taxes + withdrawals["taxesOnWithdrawals"]},
                savings_breakdown={"retirementSavings": retirement_contributions,
                                   "surplusInvested": surplus_invested,
                                   "leftoverToCash": leftover_to_cash,
                                   "employerMatch": employer_match},
                investment_breakdown={"contributions": {**contributions_by_account,
                                                        "employerMatch": employer_match,
                                                        "totalContributions": retirement_contributions + surplus_invested + leftover_to_cash + employer_match},
                                      "growth": {"assumedReturnRate": return_rate,
                                                 "portfolioGrowth": sum(growth_by_account.values())}},
                portfolio_breakdown={"accounts": dict(accounts),
                                     "summary": {"investedPortfolio": sum(accounts[key] for key in INVESTED_ACCOUNTS),
                                                 "totalInvestableAssets": portfolio,
                                                 "brokerageCostBasis": brokerage_basis}},
                account_balances=dict(accounts),
                retirement_income={"pension": income_breakdown["pension"],
                                   "socialSecurity": income_breakdown["socialSecurity"],
                                   "vaCompensation": income_breakdown["vaCompensation"]},
                withdrawals=withdrawals,
                employer_match=employer_match,
                rmd_amount=rmd_amount,
                unfunded_spending=unfunded,
                real_dollar_factor=real_factor,
                segments_meta=segments_meta,
                lines=_serialize_lines(final_lines),
            )
        )

    milestone_rows = []
    for milestone in planner_profile.get("milestones", []):
        # Age milestones follow the profile's age; the rest are dated from the base year.
        label = str(milestone["label"])
        idx = (int(float(label[4:])) - start_age) if label.startswith("Age ") else int(milestone["yearIndex"])
        idx = max(idx - (plan_start - base_year), 0) if label == "Today" else idx - (plan_start - base_year)
        if 0 <= idx < len(rows):
            row = rows[idx]
            milestone_rows.append({
                "label": label, "yearIndex": idx, "calendarYear": row.calendar_year,
                "age": row.age, "portfolio": _round(row.portfolio),
                "withdrawalAt4Pct": _round(row.portfolio * withdrawal_rate),
                "portfolioReal": _round(row.portfolio * row.real_dollar_factor),
                "withdrawalAt4PctReal": _round(row.portfolio * withdrawal_rate * row.real_dollar_factor),
            })

    final_row = rows[-1]
    metrics = {
        "finalPortfolio": _round(final_row.portfolio),
        "finalPortfolioReal": _round(final_row.portfolio * final_row.real_dollar_factor),
        "totalGrossIncome": _round(totals["gross"]),
        "totalTaxFreeIncome": _round(totals["taxFree"]),
        "totalTaxes": _round(totals["taxes"]),
        "totalHealthcareCost": _round(totals["healthcare"]),
        "totalNetCashFlow": _round(totals["netCf"]),
        "totalEmployerMatch": _round(totals["match"]),
        "totalUnfundedSpending": _round(totals["unfunded"]),
        "lifetimePensionValue": _round(totals["pensionPaid"]),
        "lifetimeSocialSecurity": _round(totals["ssPaid"]),
        "pensionStartYear": pension_start_year,
        "ssStartYear": ss_start_year,
        "withdrawalEligibleYear": base_year + max(int(withdrawal_age - start_age + 0.999), 0),
        "depletionAge": depletion_age,
        "milestones": milestone_rows,
        "socialSecurity": _ss_summary(scenario, ss_estimate, covered_earnings, assumed_grades, birth_year, domains),
    }
    row_dicts = [row.as_dict() for row in rows]
    metrics["real"] = real_lifetime_totals(row_dicts)
    return row_dicts, metrics


def _deflated_sum(rows: list[dict], getter) -> float:
    return sum(float(getter(r) or 0) * float(r.get("realDollarFactor") or 1) for r in rows)


def real_lifetime_totals(rows: list[dict]) -> dict:
    """Lifetime totals in today's (base-year) dollars: each year's amount is
    deflated before summing, so the 'Real $' view and export can swap in
    these for the nominal totals."""
    inc = lambda key: (lambda r: (r.get("incomeBreakdown") or {}).get(key, 0))  # noqa: E731
    final = rows[-1] if rows else {}
    return {
        "finalPortfolio": _round(float(final.get("portfolio") or 0) * float(final.get("realDollarFactor") or 1)),
        "totalGrossIncome": _round(_deflated_sum(rows, lambda r: r.get("grossIncome"))),
        "totalTaxFreeIncome": _round(_deflated_sum(rows, lambda r: r.get("taxFreeIncome"))),
        "totalTaxes": _round(_deflated_sum(rows, lambda r: r.get("taxes"))),
        "totalHealthcareCost": _round(_deflated_sum(rows, lambda r: r.get("healthcareCost"))),
        "totalNetCashFlow": _round(_deflated_sum(rows, lambda r: r.get("netCashFlow"))),
        "totalEmployerMatch": _round(_deflated_sum(rows, lambda r: r.get("employerMatch"))),
        "totalUnfundedSpending": _round(_deflated_sum(rows, lambda r: r.get("unfundedSpending"))),
        "lifetimePensionValue": _round(_deflated_sum(rows, inc("pension"))),
        "lifetimeSocialSecurity": _round(_deflated_sum(rows, inc("socialSecurity"))),
    }


def compare_scenarios_v2(results: dict[str, dict], baseline_id: str | None = None) -> dict:
    """Comparison layer: sustained breakeven + biggest direct cash-flow driver."""
    ids = list(results.keys())
    if not ids:
        return {"baselineScenarioId": None, "comparisons": []}
    baseline_id = baseline_id if baseline_id in results else ids[0]
    base = results[baseline_id]

    driver_fields = [
        ("totalIncome", "Total income", 1),
        ("taxes", "Taxes", -1),
        ("healthcareCost", "Healthcare", -1),
        ("livingExpenses", "Living costs", -1),
        ("employerMatch", "Employer match", 1),
    ]

    comparisons = []
    for scenario_id in ids:
        if scenario_id == baseline_id:
            continue
        candidate = results[scenario_id]
        base_rows = base["projection"]
        cand_rows = candidate["projection"]

        # Sustained breakeven: first year the candidate-minus-baseline portfolio
        # delta turns >= 0 and never goes negative again.
        breakeven_year = None
        deltas = [c["portfolio"] - b["portfolio"] for b, c in zip(base_rows, cand_rows)]
        for idx, delta in enumerate(deltas):
            if delta >= 0 and all(d >= 0 for d in deltas[idx:]):
                breakeven_year = cand_rows[idx]["calendarYear"]
                break

        cumulative: dict[str, float] = {}
        cumulative_real: dict[str, float] = {}
        for field_key, label, sign in driver_fields:
            base_total = sum(float(row.get(field_key, 0) or 0) for row in base_rows)
            cand_total = sum(float(row.get(field_key, 0) or 0) for row in cand_rows)
            cumulative[label] = sign * (cand_total - base_total)
            cumulative_real[label] = sign * (
                _deflated_sum(cand_rows, lambda r, k=field_key: r.get(k)) - _deflated_sum(base_rows, lambda r, k=field_key: r.get(k))
            )
        biggest_driver = max(cumulative.items(), key=lambda item: abs(item[1]))
        biggest_real = max(cumulative_real.items(), key=lambda item: abs(item[1]))
        base_real = base["metrics"].get("real") or real_lifetime_totals(base_rows)
        cand_real = candidate["metrics"].get("real") or real_lifetime_totals(cand_rows)

        comparisons.append({
            "baselineScenarioId": baseline_id,
            "scenarioId": scenario_id,
            "finalPortfolioDelta": _round(candidate["metrics"]["finalPortfolio"] - base["metrics"]["finalPortfolio"]),
            "finalPortfolioRealDelta": _round(candidate["metrics"].get("finalPortfolioReal", 0) - base["metrics"].get("finalPortfolioReal", 0)),
            "totalTaxesDelta": _round(candidate["metrics"]["totalTaxes"] - base["metrics"]["totalTaxes"]),
            "healthcareCostDelta": _round(candidate["metrics"]["totalHealthcareCost"] - base["metrics"]["totalHealthcareCost"]),
            "breakevenYear": breakeven_year,
            "biggestDriver": {"label": biggest_driver[0], "cumulativeDelta": _round(biggest_driver[1])},
            "drivers": {label: _round(value) for label, value in cumulative.items()},
            # The same in today's dollars (each year deflated before summing).
            "totalTaxesDeltaReal": _round(cand_real["totalTaxes"] - base_real["totalTaxes"]),
            "healthcareCostDeltaReal": _round(cand_real["totalHealthcareCost"] - base_real["totalHealthcareCost"]),
            "biggestDriverReal": {"label": biggest_real[0], "cumulativeDelta": _round(biggest_real[1])},
            "driversReal": {label: _round(value) for label, value in cumulative_real.items()},
        })
    return {"baselineScenarioId": baseline_id, "comparisons": comparisons}
