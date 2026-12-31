/* App state: planner payload + engine results, persisted to IndexedDB with
   JSON export/import for backup. Any payload edit triggers a debounced
   recompute in the Pyodide worker. */

import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  type ReactNode,
} from "react";
import { EMBEDDED } from "../embedded";
import { computePayload, onEngineStatus, startEngine, type EngineStatus } from "../engine/client";

export type Theme = "light" | "dark";

/* localStorage can throw in odd contexts (file:// snapshots, sandboxed
   frames) — never let a pref read/write take the app down. */
function lsGet(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function lsSet(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* prefs simply don't persist */
  }
}

export interface AppState {
  profile: any;
  scenarios: any[];
  manualInputs: any;
  baselineId: string | null;
  referenceOverrides: any[];
  bootstrap: any | null;
  results: any | null;
  errors: Record<string, string[]> | null;
  engineStatus: EngineStatus;
  computing: boolean;
  realDollars: boolean;
  theme: Theme;
  chartsEnabled: string[];
  focusPathId: string | null;
  /* Paths left off the dashboard charts and comparisons. Per-device view
     preference, not part of the plan; at least one path always stays shown. */
  hiddenPathIds: string[];
  panelBrightness: number;
  hydrated: boolean;
}

export const DEFAULT_CHARTS = ["net_cf", "portfolio", "income", "spending"];
export const FALLBACK_CHART = "net_cf";
const VALID_CHARTS = new Set(["net_cf", "portfolio", "income", "spending", "savings", "taxes", "healthcare", "retirement_income"]);

const initial: AppState = {
  profile: null,
  scenarios: [],
  manualInputs: null,
  baselineId: null,
  referenceOverrides: [],
  bootstrap: null,
  results: null,
  errors: null,
  engineStatus: "loading",
  computing: false,
  realDollars: EMBEDDED?.uiPrefs.realDollars ?? (lsGet("cpc-real") ? lsGet("cpc-real") === "1" : true),
  theme:
    EMBEDDED?.uiPrefs.theme ??
    ((lsGet("cpc-theme") as Theme) ||
      (window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light")),
  chartsEnabled: (() => {
    const stored = EMBEDDED?.uiPrefs.chartsEnabled ?? JSON.parse(lsGet("cpc-charts") || "null");
    const migrate: Record<string, string> = { income_vs_expenses: "net_cf", income_comp: "income", expense_comp: "spending" };
    const valid = Array.isArray(stored)
      ? [...new Set(stored.map((id: string) => migrate[id] ?? id))].filter((id) => VALID_CHARTS.has(id))
      : [];
    return valid.length ? valid : DEFAULT_CHARTS;
  })(),
  focusPathId: null,
  hiddenPathIds: (() => {
    try {
      const stored = EMBEDDED?.uiPrefs.hiddenPathIds ?? JSON.parse(lsGet("cpc-hidden-paths") || "[]");
      return Array.isArray(stored) ? stored.filter((id: unknown) => typeof id === "string") : [];
    } catch {
      return [];
    }
  })(),
  panelBrightness: EMBEDDED?.uiPrefs.panelBrightness ?? Number(lsGet("cpc-panel-bright") ?? 25),
  hydrated: false,
};

type Action =
  | { type: "hydrate"; payload: Partial<AppState> }
  | { type: "bootstrap"; bootstrap: any }
  | { type: "engineStatus"; status: EngineStatus }
  | { type: "computing"; value: boolean }
  | { type: "results"; results: any }
  | { type: "errors"; errors: Record<string, string[]> }
  | { type: "setScenarios"; scenarios: any[] }
  | { type: "setManualInputs"; manualInputs: any }
  | { type: "setBaseline"; id: string }
  | { type: "setOverrides"; overrides: any[] }
  | { type: "setRealDollars"; value: boolean }
  | { type: "setTheme"; value: Theme }
  | { type: "setChartsEnabled"; charts: string[] }
  | { type: "setFocusPath"; id: string | null }
  | { type: "setPathVisible"; id: string; visible: boolean }
  | { type: "showAllPaths" }
  | { type: "setPanelBrightness"; value: number }
  | { type: "setProfile"; profile: any }
  | { type: "replaceAll"; payload: Partial<AppState> };

function reducer(state: AppState, action: Action): AppState {
  switch (action.type) {
    case "hydrate":
      return { ...state, ...action.payload, hydrated: true };
    case "bootstrap":
      return { ...state, bootstrap: action.bootstrap };
    case "engineStatus":
      return { ...state, engineStatus: action.status };
    case "computing":
      return { ...state, computing: action.value };
    case "results":
      return { ...state, results: action.results, errors: null, computing: false };
    case "errors":
      return { ...state, errors: action.errors, computing: false };
    case "setScenarios": {
      const scenarios = withColorSlots(action.scenarios);
      // Reordering shouldn't wait for the engine: show computed paths in the
      // new order right away (the recompute keeps the same order).
      let results = state.results;
      if (results?.scenarios) {
        const pos = new Map(scenarios.map((sc: any, i: number) => [sc.id, i]));
        const sorted = [...results.scenarios].sort(
          (a: any, b: any) => (pos.get(a.scenarioId) ?? 999) - (pos.get(b.scenarioId) ?? 999),
        );
        if (sorted.some((e: any, i: number) => e !== results.scenarios[i])) results = { ...results, scenarios: sorted };
      }
      return { ...state, scenarios, results };
    }
    case "setManualInputs":
      return { ...state, manualInputs: action.manualInputs };
    case "setBaseline": {
      // The baseline is the comparison anchor, so it is always on the charts.
      const hiddenPathIds = state.hiddenPathIds.filter((id) => id !== action.id);
      lsSet("cpc-hidden-paths", JSON.stringify(hiddenPathIds));
      return { ...state, baselineId: action.id, hiddenPathIds };
    }
    case "setOverrides":
      return { ...state, referenceOverrides: action.overrides };
    case "setRealDollars":
      lsSet("cpc-real", action.value ? "1" : "0");
      return { ...state, realDollars: action.value };
    case "setTheme":
      lsSet("cpc-theme", action.value);
      document.documentElement.dataset.theme = action.value;
      return { ...state, theme: action.value };
    case "setChartsEnabled": {
      // Never allow an empty chart set — income vs expenses is the floor.
      const charts = action.charts.length ? action.charts : [FALLBACK_CHART];
      lsSet("cpc-charts", JSON.stringify(charts));
      return { ...state, chartsEnabled: charts };
    }
    case "setFocusPath":
      return { ...state, focusPathId: action.id };
    case "setPathVisible": {
      const rest = state.hiddenPathIds.filter((id) => id !== action.id);
      const next = action.visible ? rest : [...rest, action.id];
      lsSet("cpc-hidden-paths", JSON.stringify(next));
      return { ...state, hiddenPathIds: next };
    }
    case "showAllPaths":
      lsSet("cpc-hidden-paths", "[]");
      return { ...state, hiddenPathIds: [] };
    case "setProfile":
      return { ...state, profile: action.profile };
    case "setPanelBrightness":
      lsSet("cpc-panel-bright", String(action.value));
      applyPanelBrightness(action.value);
      return { ...state, panelBrightness: action.value };
    case "replaceAll":
      return { ...state, ...action.payload };
    default:
      return state;
  }
}

/* ---------- IndexedDB (tiny, no deps) ---------- */

const DB_NAME = "career-plan-codex";
const STORE = "state";

function idbOpen(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => req.result.createObjectStore(STORE);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function idbGet(key: string): Promise<any> {
  const db = await idbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readonly").objectStore(STORE).get(key);
    tx.onsuccess = () => resolve(tx.result);
    tx.onerror = () => reject(tx.error);
  });
}

async function idbSet(key: string, value: any): Promise<void> {
  const db = await idbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite").objectStore(STORE).put(value, key);
    tx.onsuccess = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

async function idbClear(): Promise<void> {
  const db = await idbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite").objectStore(STORE).clear();
    tx.onsuccess = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

/* ---------- context ---------- */

const StateCtx = createContext<AppState>(initial);
const DispatchCtx = createContext<(a: Action) => void>(() => {});

export function useAppState() {
  return useContext(StateCtx);
}
export function useDispatch() {
  return useContext(DispatchCtx);
}

/* Payload v3: paths gain duty stations + year-by-year line edits; grad blocks
   pointing at a workbook program id move to its researched degree offering
   (same money — the engine treats both ids alike). Safe to run repeatedly. */
/* Each path keeps its own color (colorSlot) wherever it sits in the order,
   so dragging paths around never swaps their colors. New paths take the
   lowest free slot. */
export function withColorSlots(scenarios: any[]): any[] {
  const used = new Set(scenarios.map((s) => s.colorSlot).filter((n) => typeof n === "number"));
  let changed = false;
  const out = scenarios.map((s, i) => {
    if (typeof s.colorSlot === "number") return s;
    let slot = used.has(i) ? 0 : i;
    while (used.has(slot)) slot += 1;
    used.add(slot);
    changed = true;
    return { ...s, colorSlot: slot };
  });
  return changed ? out : scenarios;
}

export function normalizeScenarios(scenarios: any[], bootstrap: any): any[] {
  const programs: any[] = bootstrap?.referenceDomains?.programs ?? [];
  const legacy = new Map(programs.filter((p) => p.legacy && p.offeringId).map((p) => [p.id, p.offeringId]));
  return withColorSlots((scenarios ?? []).map((s) => ({
    ...s,
    stations: Array.isArray(s.stations) ? s.stations : [],
    lineOverrides: s.lineOverrides && typeof s.lineOverrides === "object" ? s.lineOverrides : {},
    blocks: (s.blocks ?? []).map((b: any) =>
      b.type === "grad_school" && legacy.has(b.programId) ? { ...b, programId: legacy.get(b.programId) } : b,
    ),
  })));
}

/* First projected year; "today's dollars" are this year's dollars. */
export function planStartYear(profile: any): number {
  return Number(profile?.planStartYear ?? profile?.baseYear ?? 2026);
}

/* Real vs. nominal: one rule for every number tied to a projection
   year. Real = the year's amount x realDollarFactor (today's dollars); nominal
   = that year's own dollars. Lifetime totals swap to metrics.real. Values you
   type in today's dollars (Finances, household, salary, OHA) need no change. */
export function useDollars() {
  const { realDollars, profile } = useAppState();
  const year = planStartYear(profile);
  const factor = (row: any) => (realDollars ? Number(row?.realDollarFactor ?? 1) || 1 : 1);
  return {
    real: realDollars,
    factor,
    v: (row: any, value: number) => value * factor(row),
    toStored: (row: any, shown: number) => shown / factor(row),
    metric: (entry: any, key: string): number => {
      const realValue = entry?.metrics?.real?.[key];
      return realDollars && typeof realValue === "number" ? realValue : entry?.metrics?.[key];
    },
    year,
    unit: realDollars ? `real ${year}$` : "nominal",
    unitLong: realDollars ? `today's dollars (${year})` : "each year's own dollars (nominal)",
  };
}

/* Color for a path by id (results entries use scenarioId, plan paths use id). */
export function usePathColor(): (id: string) => string {
  const { scenarios, theme } = useAppState();
  return (id: string) => {
    const i = scenarios.findIndex((sc) => sc.id === id);
    const slot = i < 0 ? 0 : typeof scenarios[i].colorSlot === "number" ? scenarios[i].colorSlot : i;
    return pathColor(slot, theme);
  };
}

/* Profile v4: the household timeline drives with/without-dependent rates
   (BAH / OHA / COLA) and family vs. individual health coverage. Profiles that
   predate it get the default timeline once — single until 2034, then one
   dependent — which the user can move or remove in Household. */
export const DEFAULT_DEPENDENTS_FROM = 2034;
export function normalizeProfile(saved: any, bootstrap: any): any {
  if (!saved) return saved;
  /* Profile v5: the plan starts in planStartYear (balances and contributions
     begin there; earlier years are history). The old demo age moves with it. */
  const defaults = bootstrap?.plannerProfile;
  const profile =
    saved.planStartYear || !defaults?.planStartYear
      ? saved
      : { ...saved, planStartYear: defaults.planStartYear, startAge: saved.startAge === 36 ? defaults.startAge : saved.startAge };
  if (profile.householdTimelineSeeded) return profile;
  const household: any[] = Array.isArray(profile.household) ? profile.household : [];
  return {
    ...profile,
    householdTimelineSeeded: true,
    household: household.length
      ? household
      : [{ id: "m_dependent", name: "Dependent", dependent: true, fromYear: DEFAULT_DEPENDENTS_FROM, toYear: null, costs: [] }],
  };
}

/* Finances v2: assets are listed by account and contributions live in
   manualInputs.savingsPlan. Runs once per saved plan (or imported backup):
   - Mutual funds + Stocks / bonds become Brokerage. The $10,000 demo value is
     dropped when real mutual-fund money was entered beside it.
   - Contribution amounts typed in Assumptions are dropped: they moved to
     Finances and start from the default plan.
   Custom rows and every other amount carry over unchanged. */
const RETIRED_POLICY_FIELDS = new Set(["annualContribution", "monthlyContribution", "surplusInvestmentRate"]);
const RETIRED_INCOME_ITEMS = new Set(["tsp", "k401", "spouse_tsp"]);

export function normalizeFinances(manualInputs: any, overrides: any[], bootstrap: any): { manualInputs: any; referenceOverrides: any[] } {
  const referenceOverrides = (overrides ?? []).filter(
    (o) => !(o.domain === "investment_policies" && RETIRED_POLICY_FIELDS.has(o.field)),
  );
  const defaults = bootstrap?.defaults?.manualInputs;
  if (!manualInputs || manualInputs.savingsPlan || !defaults) return { manualInputs, referenceOverrides };

  const saved: any[] = (manualInputs.assets ?? []).flatMap((s: any) =>
    (s.items ?? []).map((item: any) => ({ ...item, sectionId: s.id })),
  );
  const amountOf = (id: string) => Number(saved.find((i) => i.id === id)?.amount) || 0;
  const demoBrokerage = (defaults.assets ?? []).flatMap((s: any) => s.items).find((i: any) => i.id === "stocks_bonds")?.amount;
  const funds = amountOf("mutual_funds");
  const stocks = amountOf("stocks_bonds");
  const brokerage = funds > 0 && stocks === demoBrokerage ? funds : funds + stocks;

  const known = new Set<string>(["mutual_funds"]);
  const assets = (defaults.assets ?? []).map((section: any) => ({
    ...section,
    items: section.items.map((item: any) => {
      known.add(item.id);
      if (item.id === "stocks_bonds") return { ...item, amount: brokerage, notes: "" };
      const old = saved.find((i) => i.id === item.id);
      return { ...item, amount: Number(old?.amount) || 0, notes: old?.notes ?? "" };
    }),
  }));
  for (const item of saved) {
    if (known.has(item.id)) continue;
    const { sectionId, ...rest } = item;
    const target = assets.find((s: any) => s.id === sectionId) ?? assets.find((s: any) => s.id === "other_assets");
    target?.items.push(rest);
  }
  return {
    referenceOverrides,
    manualInputs: {
      ...manualInputs,
      assets,
      income: (manualInputs.income ?? []).map((s: any) => ({ ...s, items: (s.items ?? []).filter((i: any) => !RETIRED_INCOME_ITEMS.has(i.id)) })),
      expenses: (manualInputs.expenses ?? []).map((s: any) => (s.id === "contributions" ? { ...s, label: "Donations" } : s)),
      savingsPlan: defaults.savingsPlan,
    },
  };
}

/* Everything set aside in a year: planned contributions, employer match, and
   leftover cash (invested or kept). */
export function totalSaved(row: any): number {
  return row.retirementSavings + (row.employerMatch ?? 0) + row.positiveSurplusInvested + (row.savingsBreakdown?.leftoverToCash ?? 0);
}

/* Visible paths for charts/comparisons, each with its stable color index. */
export function visiblePaths<T extends { scenarioId: string }>(
  scenarios: T[],
  hiddenPathIds: string[],
  baselineId: string | null,
): { entry: T; colorIndex: number }[] {
  void baselineId; // any path, baseline included, can be hidden
  const hidden = new Set(hiddenPathIds);
  const shown = scenarios.map((entry, colorIndex) => ({ entry, colorIndex })).filter(({ entry }) => !hidden.has(entry.scenarioId));
  return shown.length ? shown : scenarios.map((entry, colorIndex) => ({ entry, colorIndex }));
}

export function buildPayload(state: AppState) {
  return {
    plannerProfile: state.profile,
    scenarios: state.scenarios,
    manualInputs: state.manualInputs,
    baselineId: state.baselineId,
    referenceOverrides: state.referenceOverrides,
  };
}

export function exportStateJson(state: AppState): string {
  return JSON.stringify(
    {
      version: 3,
      exportedAt: new Date().toISOString(),
      plannerProfile: state.profile,
      scenarios: state.scenarios,
      manualInputs: state.manualInputs,
      baselineId: state.baselineId,
      referenceOverrides: state.referenceOverrides,
    },
    null,
    2,
  );
}

export async function clearLocalData(): Promise<void> {
  await idbClear().catch(() => {});
  window.location.reload();
}

export function StoreProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(reducer, initial);
  const computeSeq = useRef(0);
  const debounceTimer = useRef<number | undefined>(undefined);

  // Boot: bootstrap data + saved state + engine warm-up.
  useEffect(() => {
    document.documentElement.dataset.theme = initial.theme;
    applyPanelBrightness(initial.panelBrightness);
    const offStatus = onEngineStatus((status) => dispatch({ type: "engineStatus", status }));
    if (EMBEDDED) {
      // Snapshot boot: everything is in the bundle — zero network, no
      // persistence, engine stays idle until the first edit.
      dispatch({ type: "bootstrap", bootstrap: EMBEDDED.bootstrap });
      dispatch({
        type: "hydrate",
        payload: {
          profile: EMBEDDED.payload.plannerProfile,
          scenarios: EMBEDDED.payload.scenarios,
          manualInputs: EMBEDDED.payload.manualInputs,
          baselineId: EMBEDDED.payload.baselineId,
          referenceOverrides: EMBEDDED.payload.referenceOverrides ?? [],
        },
      });
      dispatch({ type: "results", results: EMBEDDED.results });
      return offStatus;
    }
    startEngine();
    (async () => {
      const resp = await fetch(`${import.meta.env.BASE_URL}planner_data.json`);
      const bootstrap = await resp.json();
      dispatch({ type: "bootstrap", bootstrap });
      let saved: any = null;
      try {
        saved = await idbGet("payload");
      } catch {
        /* private-mode etc. — run without persistence */
      }
      // Durable personal baseline (gitignored, owner's machine only): when the
      // browser has no saved state, restore from it instead of demo defaults.
      // The public site 404s here and falls back to the sanitized bundle.
      let personal: any = null;
      if (!saved) {
        try {
          const p = await fetch(`${import.meta.env.BASE_URL}personal_baseline.local.json`);
          if (p.ok) personal = await p.json();
        } catch {
          /* offline or absent — demo defaults */
        }
      }
      const defaults = bootstrap.defaults;
      const seed = saved ?? personal ?? {};
      dispatch({
        type: "hydrate",
        payload: {
          profile: normalizeProfile(seed.plannerProfile ?? defaults.plannerProfile, bootstrap),
          scenarios: normalizeScenarios(seed.scenarios ?? defaults.scenarios, bootstrap),
          baselineId: seed.baselineId ?? defaults.baselineId,
          ...normalizeFinances(seed.manualInputs ?? defaults.manualInputs, seed.referenceOverrides ?? [], bootstrap),
        },
      });
    })();
    return offStatus;
  }, []);

  // Persist + recompute on payload change (debounced).
  useEffect(() => {
    if (!state.hydrated) return;
    const payload = buildPayload(state);
    if (EMBEDDED) {
      // The snapshot already holds results for exactly this payload — only a
      // real edit should wake the engine (robust to StrictMode re-runs).
      if (JSON.stringify(payload) === JSON.stringify(EMBEDDED.payload)) return;
      if (state.engineStatus === "idle") {
        startEngine(); // status flips → this effect re-runs and computes
        return;
      }
    } else {
      idbSet("payload", payload).catch(() => {});
    }
    if (state.engineStatus !== "ready") return;
    window.clearTimeout(debounceTimer.current);
    debounceTimer.current = window.setTimeout(async () => {
      const seq = ++computeSeq.current;
      dispatch({ type: "computing", value: true });
      try {
        const result = await computePayload(payload);
        if (seq !== computeSeq.current) return; // stale
        if (result.ok) dispatch({ type: "results", results: result });
        else dispatch({ type: "errors", errors: result.errors });
      } catch (error) {
        if (seq === computeSeq.current)
          dispatch({ type: "errors", errors: { engine: [String(error)] } });
      }
    }, 250);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    state.hydrated,
    state.engineStatus,
    state.scenarios,
    state.manualInputs,
    state.baselineId,
    state.referenceOverrides,
    state.profile,
  ]);

  const dispatchStable = useMemo(() => dispatch, []);
  return (
    <StateCtx.Provider value={state}>
      <DispatchCtx.Provider value={dispatchStable}>{children}</DispatchCtx.Provider>
    </StateCtx.Provider>
  );
}

/* Read-only provider for static rendering (report export): fixed state, inert
   dispatch, so any component tree renders exactly as it does live. */
export function StaticStateProvider({ state, children }: { state: AppState; children: ReactNode }) {
  return (
    <StateCtx.Provider value={state}>
      <DispatchCtx.Provider value={() => {}}>{children}</DispatchCtx.Provider>
    </StateCtx.Provider>
  );
}

/* ---------- shared formatting & palettes ----------
   Cybernetic Premium: panels are carbon material in BOTH modes (the cream-card
   inversion was too bright for night data work), so one chart palette serves
   both — validator-passed against carbon #17161A through the brightest
   panel-slider position (#393735). */

/* Material-derived accents (validated on carbon through the slider range):
   paths — brass, anodized steel, verdigris, titanium violet;
   cats  — copper, steel, verdigris, ti-violet, brass, rose. */
const CARBON_PATHS = ["#BD8322", "#4E8FC4", "#4AA173", "#9A6BB5"];
const CARBON_CATS = ["#B5714B", "#4E8FC4", "#4AA173", "#9A6BB5", "#BD8322", "#C56A8C"];

export const PATH_COLORS: Record<Theme, string[]> = { light: CARBON_PATHS, dark: CARBON_PATHS };
export const CAT_COLORS: Record<Theme, string[]> = { light: CARBON_CATS, dark: CARBON_CATS };
/* Stacked-bar categories: up to eight parts per bar need eight hues that stay
   apart for every adjacent pair. Validated (dataviz six checks) on carbon
   #17161A — CVD ΔE ≥ 8.4, normal-vision ΔE ≥ 19.3, all ≥ 3:1. Slot order is
   part of the validation; assign in order, never cycle. */
export const STACK_COLORS = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"];

export const NEGATIVE_COLORS: Record<Theme, string> = { light: "#D06557", dark: "#D06557" };

/* Panel brightness: slider 0–100 → cream-into-carbon mix 2%–14% on .card. */
export function applyPanelBrightness(value: number): void {
  const mix = 2 + (Math.min(Math.max(value, 0), 100) / 100) * 12;
  document.documentElement.style.setProperty("--panel-mix", `${mix.toFixed(1)}%`);
}

export function pathColor(index: number, theme: Theme = "light"): string {
  const palette = PATH_COLORS[theme];
  return palette[index % palette.length];
}

export function fmtMoney(value: number | null | undefined, compact = false): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (compact) {
    const abs = Math.abs(value);
    if (abs >= 1_000_000) return `$${(value / 1_000_000).toFixed(2)}M`;
    if (abs >= 1_000) return `$${(value / 1_000).toFixed(0)}K`;
  }
  return `$${Math.round(value).toLocaleString()}`;
}
