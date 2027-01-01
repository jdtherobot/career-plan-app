/* Assumptions & Reference: public-knowledge tables, locked by default.
   Editing requires an explicit override (new value + reason + confirm);
   overridden cells are badged and revertible. */

import { useState } from "react";
import { useAppState, useDispatch } from "../state/store";

/* "annualReturnRate" → "annual return rate" (headers are uppercased by CSS). */
const fieldLabel = (field: string) => field.replace(/([a-z])([A-Z0-9])/g, "$1 $2").toLowerCase();

const DOMAIN_GROUPS: { title: string; note: string; domains: { id: string; label: string; fields: string[]; only?: string[] }[] }[] = [
  {
    title: "Compensation catalogs",
    note: "levels.fyi-sourced comp used by work blocks.",
    domains: [
      { id: "tech_companies", label: "Tech companies", fields: ["baseSalary", "bonusPct", "annualRsu", "growthRate"] },
      { id: "research_employers", label: "Research employers", fields: ["baseSalary", "bonusPct", "annualRsu", "growthRate"] },
      { id: "programs", label: "Degree programs", fields: ["tuitionAnnual", "stipendAnnual", "fundedYears", "durationYearsDefault", "healthInsuranceAnnual"] },
    ],
  },
  {
    title: "Locations & living costs",
    note: "Researched 2026 cost-of-living. School blocks use the program's city; work blocks use the employer's city.",
    domains: [
      { id: "location_cost_profiles", label: "Living costs by location", fields: ["housingMonthly", "foodMonthly", "utilitiesMonthly", "transportationMonthly", "annualGrowthRate"] },
      { id: "career_locations", label: "Employer → location", fields: ["locationId"] },
    ],
  },
  {
    title: "Duty stations & overseas allowances",
    note: "DTMO values only: 'official' rows come from a DTMO result, 'republished' rows from sites that copy DTMO's tables. OHA pays rent up to the rental allowance; UA is paid on top; MIHA once on arrival. Rows marked 'missing' pay $0 until you enter the figure from the DTMO OHA / COLA calculator — the planner never estimates them.",
    domains: [
      { id: "overseas_allowances", label: "Overseas stations (DTMO rate of exchange)", fields: ["roeLocalPerUsd", "roeEffective", "ratesEffective"] },
      { id: "oha_rates", label: "OHA by grade (local currency / mo)", fields: ["rentLocal", "uaLocal", "mihaLocal", "verificationStatus"] },
      { id: "overseas_cola", label: "Overseas COLA by grade (USD / mo)", fields: ["monthlyUsd", "verificationStatus"] },
    ],
  },
  {
    title: "Benefits & rates",
    note: "Military, VA, and benefit rules.",
    domains: [
      { id: "va_disability", label: "VA disability rates", fields: ["monthly", "annual"] },
      { id: "gi_bill_benefits", label: "GI Bill benefits (incl. foreign schools)", fields: ["monthlyHousingAllowance", "booksSuppliesAnnual", "tuitionFeesCapAnnual", "vaProgramApproved"] },
      { id: "benefit_rules", label: "Benefit rules", fields: ["valuePercent", "valueNumber"] },
      { id: "v2_benefit_rules", label: "Lifecycle rules", fields: ["valuePercent", "valueNumber"] },
    ],
  },
  {
    title: "Taxes, healthcare & retirement",
    note: "Effective-rate profiles and lifecycle tables.",
    domains: [
      { id: "tax_profiles", label: "Tax profiles", fields: ["federalRate", "stateRate"] },
      { id: "state_tax_rates", label: "State income tax (state of residence)", fields: ["effectiveRateAt80k", "effectiveRateAt150k", "militaryRetiredPayExempt"] },
      { id: "healthcare_profiles", label: "Healthcare profiles", fields: ["annualCost", "inflationRate"] },
      { id: "retirement_tax_profiles", label: "Retirement taxes", fields: ["federalRate", "stateRate"] },
      { id: "medicare_profiles", label: "Medicare", fields: ["annualCost", "inflationRate", "startAge"] },
      { id: "ss_claim_factors", label: "Social Security claim factors", fields: ["factor"] },
      { id: "investment_policies", label: "Investment growth", fields: ["annualReturnRate"], only: ["portfolio_growth_core"] },
      { id: "contribution_limits", label: "IRS contribution limits", fields: ["iraLimit", "iraCatchUp", "deferralLimit", "deferralCatchUp"] },
    ],
  },
];

interface DialogState {
  domain: string;
  recordId: string;
  recordLabel: string;
  field: string;
  original: any;
}

export function Assumptions() {
  const { bootstrap, referenceOverrides } = useAppState();
  const dispatch = useDispatch();
  const [dialog, setDialog] = useState<DialogState | null>(null);
  const [newValue, setNewValue] = useState("");
  const [reason, setReason] = useState("");

  if (!bootstrap) {
    return (
      <header className="screen-head">
        <h2>Assumptions &amp; Reference</h2>
        <p>Loading…</p>
      </header>
    );
  }

  const catalogs: Record<string, any[]> = { ...bootstrap.referenceDomains, ...bootstrap.referenceTables };

  function findOverride(domain: string, id: string, field: string) {
    return referenceOverrides.find((o) => o.domain === domain && o.id === id && o.field === field);
  }

  function commitOverride() {
    if (!dialog) return;
    const value = Number(newValue);
    if (Number.isNaN(value)) return;
    const next = referenceOverrides.filter(
      (o) => !(o.domain === dialog.domain && o.id === dialog.recordId && o.field === dialog.field),
    );
    next.push({
      domain: dialog.domain,
      id: dialog.recordId,
      field: dialog.field,
      value,
      original: dialog.original,
      reason,
      at: new Date().toISOString(),
    });
    dispatch({ type: "setOverrides", overrides: next });
    setDialog(null);
    setNewValue("");
    setReason("");
  }

  function revert(domain: string, id: string, field: string) {
    dispatch({
      type: "setOverrides",
      overrides: referenceOverrides.filter((o) => !(o.domain === domain && o.id === id && o.field === field)),
    });
  }

  return (
    <>
      <header className="screen-head">
        <h2>Assumptions &amp; Reference</h2>
        <p>
          Public-knowledge data is locked by design — click the lock on any value to override it deliberately.
          Overrides are badged, kept with your reason, and revertible. Your own finances live in Finances.
        </p>
      </header>

      {referenceOverrides.length > 0 && (
        <div className="callout">
          <strong>{referenceOverrides.length} active override{referenceOverrides.length > 1 ? "s" : ""}.</strong>{" "}
          Projections use your overridden values; originals are preserved below.
        </div>
      )}

      {DOMAIN_GROUPS.map((group) => (
        <section key={group.title}>
          <p className="section-h">{group.title}</p>
          <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))" }}>
            {group.domains.map((domain) => {
              const rows = (catalogs[domain.id] ?? []).filter((r: any) => !domain.only || domain.only.includes(r.id));
              if (!rows.length) return null;
              return (
                <div className="card" key={domain.id}>
                  <h3>{domain.label}</h3>
                  <p className="sub">{group.note}</p>
                  <div className="table-scroll" style={{ maxHeight: 300, overflowY: "auto", border: "none" }}>
                    <table className="data">
                      <thead>
                        <tr>
                          <th>Record</th>
                          {domain.fields.map((f) => <th key={f}>{fieldLabel(f)}</th>)}
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map((record: any) => (
                          <tr key={record.id}>
                            <td style={{ maxWidth: 170, overflow: "hidden", textOverflow: "ellipsis" }}>{record.label ?? record.id}</td>
                            {domain.fields.map((field) => {
                              const override = findOverride(domain.id, record.id, field);
                              const raw = override ? override.value : record[field];
                              const display =
                                raw === null || raw === undefined
                                  ? "—"
                                  : field === "vaProgramApproved"
                                    ? (Number(raw) >= 1 ? "Yes (1)" : "No (0)")
                                  : typeof raw === "number" && Math.abs(raw) < 1
                                    ? `${(raw * 100).toFixed(1)}%`
                                    : typeof raw === "number"
                                      ? raw.toLocaleString()
                                      : String(raw);
                              return (
                                <td key={field}>
                                  {display}
                                  {override ? (
                                    <>
                                      <span className="override-badge" title={`was ${override.original} — ${override.reason}`}>edited</span>
                                      <button className="lock-btn" onClick={() => revert(domain.id, record.id, field)} title="Revert to source value">↺</button>
                                    </>
                                  ) : (
                                    record[field] !== undefined && (
                                      <button
                                        className="lock-btn"
                                        title="Locked reference value — click to override"
                                        onClick={() => {
                                          setDialog({
                                            domain: domain.id,
                                            recordId: record.id,
                                            recordLabel: record.label ?? record.id,
                                            field,
                                            original: record[field],
                                          });
                                          setNewValue(String(record[field] ?? ""));
                                        }}
                                      >
                                        🔒
                                      </button>
                                    )
                                  )}
                                </td>
                              );
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      ))}

      {dialog && (
        <div className="dialog-backdrop" onClick={() => setDialog(null)}>
          <div className="dialog" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
            <h3>Override a locked value</h3>
            <p className="sub">
              {dialog.recordLabel} · <code>{dialog.field}</code> — source value <strong>{String(dialog.original)}</strong>.
              This is public reference data; override only if you have better information.
            </p>
            <label className="field">New value</label>
            <input type="number" step="any" value={newValue} onChange={(e) => setNewValue(e.target.value)} autoFocus />
            <label className="field">Why are you overriding it?</label>
            <input
              type="text"
              value={reason}
              placeholder="Updated 2027 BAH tables"
              onChange={(e) => setReason(e.target.value)}
            />
            <div className="row" style={{ marginTop: 14, justifyContent: "flex-end" }}>
              <button onClick={() => setDialog(null)}>Cancel</button>
              <button className="primary" disabled={!reason.trim() || newValue === ""} onClick={commitOverride}>
                Apply override
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
