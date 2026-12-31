/* Saving & investing: what goes into each account every month, by career
   phase. Stored in manualInputs.savingsPlan; the engine turns it into one
   year-by-year line per account, so single years are edited in the drawer. */

import type { ReactNode } from "react";
import { fmtMoney, useAppState, useDispatch } from "../state/store";

const SAVINGS_LINES: { account: string; label: string; line: string; phases: Phase[]; sub: string }[] = [
  { account: "tsp", label: "TSP", line: "tspContribution", phases: ["military"], sub: "From your paycheck" },
  { account: "k401", label: "401(k)", line: "k401Contribution", phases: ["work"], sub: "Employer match is added on top" },
  { account: "rothIra", label: "Roth IRA", line: "rothIraContribution", phases: ["military", "work", "school"], sub: "" },
  { account: "brokerage", label: "Brokerage", line: "brokerageContribution", phases: ["military", "work", "school"], sub: "Taxable account" },
];

type Phase = "military" | "work" | "school";
const PHASE_LABEL: Record<Phase, string> = { military: "Military", work: "Working", school: "School" };

export function SavingsPlanCard({ byYear }: { byYear: (line: string, label: string) => ReactNode }) {
  const { manualInputs, bootstrap, profile } = useAppState();
  const dispatch = useDispatch();
  const plan = manualInputs?.savingsPlan ?? bootstrap?.defaults?.manualInputs?.savingsPlan;
  if (!plan) return null;

  const limit = (bootstrap?.referenceDomains?.contribution_limits ?? []).find((r: any) => r.year === profile?.baseYear);
  const save = (next: any) => dispatch({ type: "setManualInputs", manualInputs: { ...manualInputs, savingsPlan: next } });
  const set = (account: string, phase: Phase, value: number | "max") =>
    save({ ...plan, [account]: { ...plan[account], [phase]: value } });

  const maxed = Object.values(plan.rothIra).every((v) => v === "max");
  const maxMonthly = Math.round((limit?.iraLimit ?? 0) / 12);
  const setMaxed = (on: boolean) => {
    const value = on ? "max" : maxMonthly;
    save({ ...plan, rothIra: { military: value, work: value, school: value } });
  };

  return (
    <section className="card">
      {SAVINGS_LINES.map(({ account, label, line, phases, sub }) => {
        const isMax = account === "rothIra" && maxed;
        return (
          <div className="save-row" key={account}>
            <div className="row between">
              <h3 style={{ margin: 0 }}>{label}</h3>
              {byYear(line, label)}
            </div>
            {account === "rothIra" ? (
              <label className="save-max">
                <input type="checkbox" checked={maxed} onChange={(e) => setMaxed(e.target.checked)} />
                Max it out every year
                {limit ? ` (${fmtMoney(limit.iraLimit)} in ${limit.year})` : ""}
              </label>
            ) : (
              <p className="sub" style={{ margin: 0 }}>{sub}</p>
            )}
            {!isMax && (
              <div className="save-phases">
                {phases.map((phase) => (
                  <label key={phase}>
                    <span>{PHASE_LABEL[phase]} $/mo</span>
                    <input
                      type="number"
                      inputMode="decimal"
                      min={0}
                      aria-label={`${label} per month, ${PHASE_LABEL[phase]}`}
                      value={plan[account][phase] === "max" ? maxMonthly : plan[account][phase] ?? 0}
                      onChange={(e) => set(account, phase, Math.max(Number(e.target.value) || 0, 0))}
                    />
                  </label>
                ))}
              </div>
            )}
          </div>
        );
      })}
      <div className="save-row">
        <h3 style={{ margin: 0 }}>Leftover cash</h3>
        <p className="sub" style={{ margin: 0 }}>Whatever is left each year stays in cash, unless you send a share to the brokerage.</p>
        <div className="save-phases">
          <label>
            <span>% to brokerage</span>
            <input
              type="number"
              inputMode="decimal"
              min={0}
              max={100}
              aria-label="Percent of leftover cash moved to brokerage"
              value={Math.round((plan.leftoverToBrokerage ?? 0) * 100)}
              onChange={(e) => save({ ...plan, leftoverToBrokerage: Math.min(Math.max(Number(e.target.value) || 0, 0), 100) / 100 })}
            />
          </label>
        </div>
      </div>
      <p className="notice" style={{ margin: "10px 0 0" }}>
        In today's dollars; amounts rise with inflation. Contributions stop in gap years and when you retire.
      </p>
    </section>
  );
}
