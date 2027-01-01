"use client";
// The Optimize tab: pick a goal and a limit per holding, and see the mix of today's holdings that best meets
// it, its risk next to today's, and a link that opens the Rebalance tab with that mix as the targets.
// The maths is optimizer.py, through /api/py/optimize on every change.
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Card, Empty, Notice, Stat } from "@/components/ui";
import { DataTable } from "@/components/DataTable";
import { date, monthYear, num, pct, share } from "@/lib/format";
import type { Holding } from "@/lib/portfolios";
import { FrontierChart } from "./FrontierChart";
import type { RebalanceOptions } from "./Rebalancer";

const GOALS = [
  { key: "sharpe", label: "Best return for the risk" },
  { key: "risk", label: "Lowest risk" },
  { key: "target", label: "Target return" },
] as const;
type Goal = (typeof GOALS)[number]["key"];
const PERIODS = ["1Y", "3Y", "5Y"] as const;
const ALL_ACCOUNTS = "All accounts";
const DEBOUNCE_MS = 400;

type Risk = { expected: number; volatility: number; sharpe: number | null; maxDrawdown: number; valueAtRisk: number };
type Row = {
  ticker: string; currentPct: number; suggestedPct: number | null; change: number | null; expectedPct: number; volatilityPct: number;
  currentRiskPct: number; suggestedRiskPct: number | null;
};
type Response = {
  accounts: string[]; goal: Goal; period: string; start: string; end: string; maxWeight: number; maxWeightRaised: boolean;
  rows: Row[]; current: Risk; suggested: Risk | null; frontier: { volatility: number; expected: number }[]; returnRange: [number, number];
  optimizedPct: number; kept: { ticker: string; reason: string }[]; shortenedBy: Record<string, string>; targets: Record<string, number>;
};

function Pills<T extends string>({ label, options, value, onPick }: { label: string; options: readonly { key: T; label: string }[]; value: T; onPick: (v: T) => void }) {
  return (
    <div>
      <div className="mb-1 text-xs font-medium text-slate-600">{label}</div>
      <div className="flex flex-wrap gap-1" role="group" aria-label={label}>
        {options.map((o) => (
          <button key={o.key} type="button" aria-pressed={o.key === value} onClick={() => onPick(o.key)}
            className={`rounded-md px-2.5 py-1 text-xs font-medium ${o.key === value ? "bg-brand-600 text-white" : "bg-white text-slate-700 ring-1 ring-inset ring-slate-300 hover:bg-slate-50"}`}>
            {o.label}
          </button>
        ))}
      </div>
    </div>
  );
}

function Percent({ label, value, onChange, error, title }: { label: string; value: string; onChange: (v: string) => void; error?: string; title?: string }) {
  return (
    <label className="block" title={title}>
      <span className="text-xs font-medium text-slate-600">{label}</span>
      <input className={`input mt-1 block w-24 text-right ${error ? "border-red-500" : ""}`} inputMode="decimal" aria-label={label} aria-invalid={!!error} value={value} onChange={(e) => onChange(e.target.value)} />
      {error && <span className="mt-0.5 block text-xs text-red-700">{error}</span>}
    </label>
  );
}

/** A typed percentage within [min, max], or null. */
const read = (v: string, min: number, max: number) => {
  const n = v.trim() === "" ? NaN : Number(v.replace(/[%\s]/g, "").replace(",", "."));
  return n >= min && n <= max ? n : null;
};

/** `rebalancePath` is the Rebalance tab's URL; the suggested targets ride along in its `rebalance` parameter. */
export function Optimizer({ holdings, base, rebalancePath }: { holdings: Holding[]; base: string; rebalancePath: string }) {
  const [goal, setGoal] = useState<Goal>("sharpe");
  const [period, setPeriod] = useState<(typeof PERIODS)[number]>("3Y");
  const [scope, setScope] = useState(ALL_ACCOUNTS);
  const [cap, setCap] = useState("25");
  const [rate, setRate] = useState("2.5");
  const [target, setTarget] = useState("8");
  const [result, setResult] = useState<Response | null>(null);
  const [accounts, setAccounts] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const request = useRef(0);

  const maxWeight = read(cap, 1, 100);
  const riskFree = read(rate, -5, 50);
  const targetReturn = read(target, -100, 1000);
  const ready = maxWeight != null && riskFree != null && (goal !== "target" || targetReturn != null);
  const body = { goal, period, scope, maxWeight, riskFree, ...(goal === "target" && { targetReturn }) };
  const signature = JSON.stringify(body);

  useEffect(() => {
    const id = ++request.current;
    if (!ready) {
      setLoading(false);
      return;
    }
    setLoading(true);
    const timer = setTimeout(async () => {
      try {
        const res = await fetch("/api/py/optimize", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ holdings, base, ...body }),
        });
        const json = await res.json().catch(() => null);
        if (id !== request.current) return; // a newer change is on its way
        if (!res.ok) throw new Error(typeof json?.detail === "string" ? json.detail : `The optimizer failed (${res.status}).`);
        setResult(json);
        setAccounts(json.accounts);
        setError(null);
      } catch (e) {
        if (id !== request.current) return;
        setError(e instanceof Error ? e.message : String(e));
        setResult(null);
      } finally {
        if (id === request.current) setLoading(false);
      }
    }, request.current > 1 ? DEBOUNCE_MS : 0);
    return () => clearTimeout(timer);
    // signature covers every input; holdings and base change only with a new page
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, ready, holdings, base]);

  // One account with too few holdings still needs the list to switch back, so it's also read from the holdings.
  const choices = accounts.length ? accounts : [...new Set(holdings.map((h) => h.account).filter((a): a is string => !!a))];
  const shown = ready && !error ? result : null;
  const s = shown?.suggested;
  const now = shown?.current;
  const options: RebalanceOptions | null = shown && s ? { groupBy: "Holding", scope, cash: 0, buyOnly: false, fractional: true, targets: shown.targets } : null;
  const late = Object.entries(shown?.shortenedBy ?? {});

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-end gap-4 px-4 py-3">
          <Pills label="Goal" options={GOALS} value={goal} onPick={setGoal} />
          {goal === "target" && <Percent label="Return to aim for (% a year)" value={target} onChange={setTarget} error={targetReturn == null ? "Enter a percentage." : undefined} />}
          <Pills label="Price history" options={PERIODS.map((p) => ({ key: p, label: p }))} value={period} onPick={setPeriod} />
          <label className="block">
            <span className="text-xs font-medium text-slate-600">Account</span>
            <select className="input mt-1 block" aria-label="Account" value={scope} onChange={(e) => setScope(e.target.value)} title="Pick one account to get a mix you can reach by trading inside it.">
              {[ALL_ACCOUNTS, ...choices].map((a) => <option key={a}>{a}</option>)}
            </select>
          </label>
          <Percent label="Most in one holding (%)" value={cap} onChange={setCap} error={maxWeight == null ? "Enter 1 to 100." : undefined} title="Stops the optimizer from piling into one or two holdings." />
          <Percent label="Risk-free rate (%)" value={rate} onChange={setRate} error={riskFree == null ? "Enter -5 to 50." : undefined} title="What cash or a treasury bill earns a year." />
          {loading && <span className="py-1.5 text-xs text-slate-500" role="status">Working…</span>}
        </div>
      </Card>

      {error && <Notice tone="error">{error}</Notice>}
      {!shown && !error && <Card><Empty>{ready ? "Finding the best mix…" : "Fix the highlighted figure to see a suggestion."}</Empty></Card>}

      {shown && now && (
        <div className={`space-y-4 ${loading ? "opacity-60" : ""}`}>
          {shown.maxWeightRaised && <Notice>With {shown.rows.length} holdings, the limit has to be at least {share(shown.maxWeight)} each, so that was used.</Notice>}
          {!s && (
            <Notice tone="warn">
              {goal === "target"
                ? `These holdings aren't expected to earn that much within your limit. The most is ${share(shown.returnRange[1])} a year.`
                : "No mix of these holdings is expected to earn more than the risk-free rate. Try Lowest risk, or a longer price history."}
            </Notice>
          )}
          {s && goal === "target" && targetReturn != null && targetReturn < shown.returnRange[0] && (
            <Notice>The lowest-risk mix is already expected to earn {share(s.expected)} a year, more than you asked for.</Notice>
          )}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="Return" value={share((s ?? now).expected)} sub={s ? `Expected a year. Now: ${share(now.expected)}` : "Expected a year, as held now"}
              info="Estimated from past returns, with each holding pulled halfway toward the average of them all. An input to the maths, not a forecast." />
            <Stat label="Volatility" value={share((s ?? now).volatility)} sub={s ? `A year. Now: ${share(now.volatility)}` : "A year, as held now"} infoAlign="end"
              info="How much the value tends to swing in a year. Lower is steadier." />
            <Stat label="Worst fall" value={pct((s ?? now).maxDrawdown)} sub={s ? `Over the period. Now: ${pct(now.maxDrawdown)}` : "Over the period, as held now"}
              info="The largest drop from a peak this mix would have had over the price history, kept at these weights." />
            <Stat label="Sharpe ratio" value={num((s ?? now).sharpe, 2)} sub={s ? `Now: ${num(now.sharpe, 2)}` : "As held now"} infoAlign="end"
              info="Expected return above the risk-free rate, per unit of volatility. Higher means more return for the risk." />
          </div>

          <div className="grid gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
            <Card title={s ? "Suggested mix" : "Your holdings"} action={options ? <Link href={`${rebalancePath}&rebalance=${encodeURIComponent(JSON.stringify(options))}`} className="btn btn-sm">See the trades</Link> : undefined}>
              <DataTable
                label={s ? "Suggested mix" : "Your holdings"}
                columns={[
                  { key: "ticker", label: "Ticker" },
                  { key: "now", label: "Now", kind: "number", align: "right" },
                  ...(s ? [{ key: "suggested", label: "Suggested", kind: "number" as const, align: "right" as const }, { key: "change", label: "Change", kind: "number" as const, align: "right" as const }] : []),
                  { key: "volatility", label: "Volatility", kind: "number", align: "right" },
                  { key: "risk", label: s ? "Share of risk" : "Share of risk now", kind: "number", align: "right" },
                ]}
                rows={shown.rows.map((r) => {
                  const risk = s ? r.suggestedRiskPct : r.currentRiskPct;
                  return {
                    key: r.ticker,
                    cells: {
                      ticker: { value: r.ticker, className: "font-medium text-slate-800" },
                      now: { value: r.currentPct, display: share(r.currentPct) },
                      suggested: { value: r.suggestedPct, display: share(r.suggestedPct), className: "font-medium text-slate-900" },
                      change: { value: r.change, display: num(r.change, 1, { signed: true }) },
                      volatility: { value: r.volatilityPct, display: share(r.volatilityPct) },
                      risk: { value: risk, display: share(risk) },
                    },
                  };
                })}
              />
              {shown.kept.length > 0 && (
                <p className="border-t border-slate-100 px-4 py-2 text-xs text-slate-500">
                  Left as they are: {shown.kept.map((k) => `${k.ticker} (${k.reason})`).join(", ")}. The weights above are shares of the other {share(shown.optimizedPct)} of the portfolio.
                </p>
              )}
            </Card>
            <Card title="Risk and return">
              <FrontierChart frontier={shown.frontier} current={now} suggested={s ?? null} />
              <p className="border-t border-slate-100 px-4 py-2 text-xs text-slate-500">
                On 1 day in 20, {s ? "the suggested mix" : "this mix"} would have lost more than {share((s ?? now).valueAtRisk)}{s ? `; today's mix, ${share(now.valueAtRisk)}` : ""}.
              </p>
            </Card>
          </div>
          <p className="text-xs text-slate-500">
            Based on daily prices from {date(shown.start)} to {date(shown.end)} in {base}, dividends included.
            {late.length > 0 && ` Starts later than the period because ${late.map(([t, d]) => `${t} has prices only from ${monthYear(d)}`).join(", ")}.`}
            {" "}The result leans on the past, and small changes in the inputs can move it a lot. It ignores tax and trading costs. Informational only, not investment advice.
          </p>
        </div>
      )}
    </div>
  );
}
