/* Finances: the primary editing screen. The monthly budget runs top to bottom
   the way money moves: income, taxes, saving & investing, living expenses,
   then what's left over. Income and taxes come from the live projection;
   savings and living expenses are typed here. Assets are listed by account. */

import { useState } from "react";
import { useAppState, useDispatch, fmtMoney, planStartYear } from "../state/store";
import { HouseholdCard } from "../components/HouseholdCard";
import { LinesOverview } from "../components/LinesOverview";
import { SavingsPlanCard } from "../components/SavingsPlanCard";
import { YearDrawer } from "../components/YearDrawer";

/* Which year-by-year line each living-expense section feeds. Sections
   the engine doesn't break out (clothing, pets, …) roll into Miscellaneous. */
const SECTION_LINE: Record<string, string> = {
  housing: "housing", utilities: "utilities", transportation: "transportation", food: "food",
  insurance: "insurance", healthcare: "healthcareOutOfPocket", personal: "personal", gifts: "gifts",
};
function ByYearButton({ onClick, label }: { onClick: () => void; label: string }) {
  return (
    <button className="by-year-btn" onClick={onClick} aria-label={`${label}: year by year`} title="Year by year">
      <svg viewBox="0 0 16 12" width="16" height="12" aria-hidden>
        <rect x="1" y="7" width="2.6" height="4" />
        <rect x="5" y="4" width="2.6" height="7" />
        <rect x="9" y="5.5" width="2.6" height="5.5" />
        <rect x="13" y="1" width="2.6" height="10" />
      </svg>
      by year
    </button>
  );
}

type Bucket = "income" | "expenses" | "assets" | "debts";
const TABS = [
  { id: "budget", label: "Monthly budget" },
  { id: "assets", label: "Assets" },
  { id: "debts", label: "Debts" },
] as const;

const amountKeyOf = (bucket: Bucket) => (bucket === "income" || bucket === "expenses" ? "amountMonthly" : "amount");
const sum = (values: number[]) => values.reduce((a, b) => a + b, 0);

/* Asset sections the projection doesn't grow or draw on. */
const NOT_PROJECTED = new Set(["other_assets", "real_estate", "personal_property"]);

function GroupHead({ title, amount, sign }: { title: string; amount: number; sign?: string }) {
  return (
    <div className="budget-head">
      <h3>{title}</h3>
      <strong>{sign}{fmtMoney(amount)}<span>/mo</span></strong>
    </div>
  );
}

export function Finances() {
  const { manualInputs, results, bootstrap, scenarios, profile } = useAppState();
  const dispatch = useDispatch();
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("budget");
  const [showAll, setShowAll] = useState<Record<string, boolean>>({});
  const [openLine, setOpenLine] = useState<string | null>(null);

  if (!manualInputs) {
    return (
      <header className="screen-head">
        <h2>Finances</h2>
        <p>Loading…</p>
      </header>
    );
  }

  const entry = results?.scenarios?.find((s: any) => s.scenarioId === scenarios[0]?.id) ?? results?.scenarios?.[0];
  const row0 = entry?.projection?.[0];
  const startYear = planStartYear(profile);
  const baseYear = profile?.baseYear ?? 2026;
  const startYears = Array.from({ length: Math.max(startYear - baseYear, 0) + 3 }, (_, i) => baseYear + i);
  const lineDefs: any[] = bootstrap?.lineDefs ?? [];
  const monthlyOf = (line: string) => (row0?.lines?.[line]?.value ?? 0) / 12;

  function updateItem(bucket: Bucket, sectionId: string, itemId: string, value: number) {
    dispatch({
      type: "setManualInputs",
      manualInputs: {
        ...manualInputs,
        [bucket]: manualInputs[bucket].map((section: any) =>
          section.id !== sectionId
            ? section
            : {
                ...section,
                items: section.items.map((item: any) => (item.id === itemId ? { ...item, [amountKeyOf(bucket)]: value } : item)),
              },
        ),
      },
    });
  }

  /* Cards of typed amounts, one per section. */
  function sectionCards(bucket: Bucket, sections: any[]) {
    const key = amountKeyOf(bucket);
    return (
      <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))" }}>
        {sections.map((section) => {
          const listAll = section.id === "investment_accounts";
          const used = section.items.filter(
            (item: any) => (Number(item[key]) || 0) !== 0 || item.isCustom || String(item.id).startsWith("migrated_"),
          );
          const expanded = showAll[section.id];
          const items = expanded || listAll ? section.items : used.length ? used : section.items.slice(0, 4);
          const hiddenCount = section.items.length - items.length;
          return (
            <section className="card" key={section.id}>
              <div className="row between" style={{ marginBottom: 4 }}>
                <h3 style={{ margin: 0 }}>{section.label}</h3>
                {bucket === "expenses" && (
                  <ByYearButton label={section.label} onClick={() => setOpenLine(SECTION_LINE[section.id] ?? "miscellaneous")} />
                )}
              </div>
              {bucket === "assets" && NOT_PROJECTED.has(section.id) && (
                <p className="sub">Counted in total assets, not in the projection.</p>
              )}
              {section.id === "investment_accounts" && (
                <p className="sub">The balance of each account, whatever funds or stocks it holds.</p>
              )}
              {items.map((item: any) => (
                <div className="row between" key={item.id} style={{ marginBottom: 6 }}>
                  <label htmlFor={`${section.id}-${item.id}`} style={{ fontSize: 12.5, flex: 1 }}>
                    {String(item.id).startsWith("migrated_") ? `${item.label} (baseline)` : item.label}
                  </label>
                  <input
                    id={`${section.id}-${item.id}`}
                    type="number"
                    style={{ width: 110 }}
                    value={Number(item[key]) || 0}
                    onChange={(e) => updateItem(bucket, section.id, item.id, Number(e.target.value))}
                  />
                </div>
              ))}
              {hiddenCount > 0 && !expanded && (
                <button className="small" onClick={() => setShowAll({ ...showAll, [section.id]: true })}>
                  Show {hiddenCount} more field{hiddenCount > 1 ? "s" : ""}
                </button>
              )}
              {expanded && !listAll && (
                <button className="small" onClick={() => setShowAll({ ...showAll, [section.id]: false })}>
                  Show fewer
                </button>
              )}
            </section>
          );
        })}
      </div>
    );
  }

  const incomeLines = lineDefs.filter((d) => d.kind === "income" && monthlyOf(d.id) > 0.5);
  const income = sum(incomeLines.map((d) => monthlyOf(d.id)));
  const taxes = (row0?.taxes ?? 0) / 12;
  const saving = (row0?.retirementSavings ?? 0) / 12;
  const living = ((row0?.livingExpenses ?? 0) + (row0?.healthcareCost ?? 0)) / 12;
  const leftover = (row0?.netCashFlow ?? 0) / 12;

  /* Typed income the engine doesn't read yet: shown only when used or asked for. */
  const typedIncome = (manualInputs.income ?? [])
    .map((s: any) => ({ ...s, items: s.items.filter((i: any) => i.entryMode === "manual_only") }))
    .filter((s: any) => s.items.length);
  const typedIncomeUsed = typedIncome.some((s: any) => s.items.some((i: any) => Number(i.amountMonthly)));
  const showTyped = showAll.typedIncome ?? typedIncomeUsed;

  const bucketTotal = (bucket: Bucket) =>
    sum((manualInputs[bucket] ?? []).flatMap((s: any) => s.items.map((i: any) => Number(i[amountKeyOf(bucket)]) || 0)));

  return (
    <>
      <header className="screen-head">
        <h2>Finances</h2>
        <p>
          Your money today: what comes in, what you invest, what you spend, and what each account holds. Tap{" "}
          <strong>by year</strong> on anything to change a single year on a path.
        </p>
      </header>

      <div className="row" style={{ marginBottom: 14 }}>
        <div className="toggle" role="group" aria-label="Finances view">
          {TABS.map((t) => (
            <button key={t.id} className={tab === t.id ? "on" : ""} aria-pressed={tab === t.id} onClick={() => setTab(t.id)}>
              {t.label}
            </button>
          ))}
        </div>
        {tab !== "budget" && (
          <span className="notice" style={{ marginLeft: "auto", fontFamily: "var(--font-mono)" }}>
            Total: {fmtMoney(bucketTotal(tab))}
          </span>
        )}
      </div>

      {tab === "budget" && (
        <>
          <GroupHead title="Income" amount={income} />
          <section className="card">
            {incomeLines.map((d) => (
              <div className="row between budget-row" key={d.id}>
                <span>{d.label}</span>
                <span className="budget-amt">
                  {fmtMoney(monthlyOf(d.id))} <ByYearButton label={d.label} onClick={() => setOpenLine(d.id)} />
                </span>
              </div>
            ))}
            <p className="notice" style={{ margin: "8px 0 0" }}>
              From the official pay tables for your grade and station (<a href="#assumptions">Assumptions</a>).{" "}
              {!showTyped && (
                <button className="linkish" onClick={() => setShowAll({ ...showAll, typedIncome: true })}>Other income fields</button>
              )}
            </p>
          </section>
          {showTyped && (
            <>
              <p className="notice" style={{ margin: "10px 0" }}>Other income is a note for now: the projection and the totals here don't use it yet.</p>
              {sectionCards("income", typedIncome)}
            </>
          )}

          <GroupHead title="Taxes" amount={taxes} sign="−" />
          <section className="card">
            <div className="row between budget-row"><span>Federal</span><span className="budget-amt">{fmtMoney((row0?.taxBreakdown?.federalTax ?? 0) / 12)}</span></div>
            <div className="row between budget-row"><span>State</span><span className="budget-amt">{fmtMoney((row0?.taxBreakdown?.stateTax ?? 0) / 12)}</span></div>
          </section>

          <GroupHead title="Saving & investing" amount={saving} sign="−" />
          <SavingsPlanCard byYear={(line, label) => <ByYearButton label={label} onClick={() => setOpenLine(line)} />} />

          <GroupHead title="Living expenses" amount={living} sign="−" />
          {sectionCards("expenses", manualInputs.expenses ?? [])}

          <div className="budget-total">
            <GroupHead title="Left over" amount={leftover} />
            <p className="notice" style={{ margin: 0 }}>
              Income − taxes − saving &amp; investing − living expenses. It tops up your cash first, then goes to the brokerage, as set above.
            </p>
          </div>
        </>
      )}
      {tab === "assets" && (
        <>
          <div className="row" style={{ marginBottom: 14, fontSize: 13 }}>
            <label htmlFor="plan-start">Balances as of the start of</label>
            <select
              id="plan-start"
              value={startYear}
              onChange={(e) => dispatch({ type: "setProfile", profile: { ...profile, planStartYear: Number(e.target.value) } })}
            >
              {startYears.map((y) => <option key={y} value={y}>{y}</option>)}
            </select>
            <span className="notice">The plan adds contributions from this year on. Move it forward when you update your balances.</span>
          </div>
          {sectionCards("assets", manualInputs.assets ?? [])}
        </>
      )}
      {tab === "debts" && sectionCards("debts", manualInputs.debts ?? [])}

      <div style={{ height: 24 }} />
      <LinesOverview />
      <HouseholdCard />
      {openLine && <YearDrawer lineId={openLine} onClose={() => setOpenLine(null)} />}
    </>
  );
}
