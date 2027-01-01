"use client";
// Risk against expected return: the line of best mixes, with today's mix and the suggested one marked.
import { CartesianGrid, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis } from "recharts";
import { share } from "@/lib/format";

// Same values as the chart tokens in globals.css; SVG attributes don't resolve CSS variables everywhere.
const LINE = "#008c99";
const NOW = "#c2571a";
const SUGGESTED = "#00204a";
const GRID = "#e5e9ef";

type Point = { volatility: number; expected: number };

function Tip({ active, payload }: { active?: boolean; payload?: readonly { payload?: Point & { name?: string } }[] }) {
  const p = active ? payload?.[0]?.payload : undefined;
  if (!p) return null;
  return (
    <div className="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 shadow-sm">
      <div className="font-medium text-slate-900">{p.name ?? "Best mix at this risk"}</div>
      <div>Expected return {share(p.expected)}</div>
      <div>Volatility {share(p.volatility)}</div>
    </div>
  );
}

export function FrontierChart({ frontier, current, suggested }: { frontier: Point[]; current: Point; suggested: Point | null }) {
  const axis = { tick: { fontSize: 11, fill: "#64748b" }, tickLine: false, tickFormatter: (v: number) => share(v, Number.isInteger(v) ? 0 : 1), type: "number" as const };
  // Evenly spaced round ticks that take in every point.
  const scale = (key: keyof Point) => {
    const all = [...frontier, current, ...(suggested ? [suggested] : [])].map((p) => p[key]);
    const lo = Math.min(...all);
    const hi = Math.max(...all);
    const step = [0.5, 1, 2, 5, 10, 20, 50].find((x) => (hi - lo) / x <= 5) ?? 100;
    const first = Math.floor(lo / step - 0.1);
    const last = Math.ceil(hi / step + 0.1);
    const ticks = Array.from({ length: last - first + 1 }, (_, i) => (first + i) * step);
    return { ticks, domain: [ticks[0], ticks[ticks.length - 1]] as [number, number], interval: 0 };
  };
  return (
    <figure className="px-4 pb-3 pt-3">
      <figcaption className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-600">
        <span className="flex items-center gap-1.5"><span className="h-[3px] w-4 rounded" style={{ background: LINE }} />Best mixes within your limit</span>
        <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full" style={{ background: NOW }} />Now</span>
        {suggested && <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rotate-45" style={{ background: SUGGESTED }} />Suggested</span>}
      </figcaption>
      <div className="h-64" role="img" aria-label={`Expected return against volatility. Now: ${share(current.expected)} at ${share(current.volatility)} volatility.${suggested ? ` Suggested: ${share(suggested.expected)} at ${share(suggested.volatility)}.` : ""}`}>
        <ResponsiveContainer width="100%" height="100%">
          <ScatterChart margin={{ top: 4, right: 12, bottom: 16, left: 0 }}>
            <CartesianGrid stroke={GRID} vertical={false} />
            <XAxis {...axis} dataKey="volatility" {...scale("volatility")} axisLine={{ stroke: GRID }} label={{ value: "Volatility a year", position: "insideBottom", offset: -10, fontSize: 11, fill: "#64748b" }} />
            <YAxis {...axis} dataKey="expected" {...scale("expected")} axisLine={false} width={48} />
            <Tooltip content={<Tip />} cursor={false} />
            <Scatter data={frontier} line={{ stroke: LINE, strokeWidth: 2 }} lineType="joint" shape={() => <g />} isAnimationActive={false} />
            <Scatter data={[{ ...current, name: "Now" }]} fill={NOW} stroke="#fff" strokeWidth={2} isAnimationActive={false} shape="circle" />
            {suggested && <Scatter data={[{ ...suggested, name: "Suggested" }]} fill={SUGGESTED} stroke="#fff" strokeWidth={2} isAnimationActive={false} shape="diamond" />}
          </ScatterChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}
