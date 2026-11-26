import { useQuery } from "@tanstack/react-query";
import { PieChart } from "lucide-react";
import { useState } from "react";
import { PageHeader } from "../components/Layout";
import { Empty, Panel, Stat, Tabs, cx } from "../components/ui";
import { get } from "../lib/api";
import { money, num, pct, signColor } from "../lib/format";

function Bars({ data }: { data: Record<string, number> }) {
  const entries = Object.entries(data).sort(([a], [b]) => a.localeCompare(b)).slice(-31);
  if (!entries.length) return <Empty title="No closed trades in this period" />;
  const max = Math.max(...entries.map(([, v]) => Math.abs(v)), 1);
  return (
    <div className="flex h-40 items-center gap-1">
      {entries.map(([k, v]) => (
        <div key={k} className="group relative flex h-full flex-1 flex-col justify-center" title={`${k}: ${money(v, { sign: true })}`}>
          <div className="flex h-1/2 items-end"><div className="w-full rounded-t bg-emerald-400/70" style={{ height: v > 0 ? `${(v / max) * 100}%` : 0 }} /></div>
          <div className="flex h-1/2 items-start"><div className="w-full rounded-b bg-rose-400/70" style={{ height: v < 0 ? `${(-v / max) * 100}%` : 0 }} /></div>
        </div>
      ))}
    </div>
  );
}

function Attribution({ title, rows }: { title: string; rows: Record<string, { trades: number; pnl: number; win_rate: number | null }> }) {
  const list = Object.entries(rows).sort(([, a], [, b]) => b.pnl - a.pnl);
  return (
    <Panel title={title}>
      {!list.length ? <Empty title="No data yet" /> : (
        <table className="table-x -mx-4"><thead><tr><th>Name</th><th className="text-right">Trades</th><th className="text-right">Win rate</th><th className="text-right">P&amp;L</th></tr></thead>
          <tbody>{list.map(([k, v]) => <tr key={k}><td className="text-slate-200">{k}</td><td className="num text-right">{v.trades}</td><td className="num text-right">{v.win_rate !== null ? `${(v.win_rate * 100).toFixed(0)}%` : "—"}</td><td className={cx("num text-right font-semibold", signColor(v.pnl))}>{money(v.pnl, { sign: true })}</td></tr>)}</tbody></table>
      )}
    </Panel>
  );
}

export default function Analytics() {
  const [days, setDays] = useState<"7" | "30" | "90" | "all">("30");
  const { data, isLoading } = useQuery({ queryKey: ["performance", days], queryFn: () => get<any>(`/analytics/performance${days === "all" ? "" : `?days=${days}`}`), refetchInterval: 60_000 });
  const stats = useQuery({ queryKey: ["math-stats"], queryFn: () => get<any>("/analytics/stats"), refetchInterval: 60_000 });
  const ts = data?.trade_stats ?? {};
  const es = data?.equity_stats ?? {};
  const ms = stats.data ?? {};
  return (
    <div className="space-y-4">
      <PageHeader title="Performance analytics" icon={<PieChart className="h-6 w-6 text-cyan-300" />} subtitle="Statistics are computed from real paper/sandbox fills and minute equity snapshots — small samples are flagged."
        actions={<Tabs tabs={[{ id: "7", label: "7D" }, { id: "30", label: "30D" }, { id: "90", label: "90D" }, { id: "all", label: "All" }]} value={days} onChange={setDays} />} />
      {ts.trades > 0 && ts.trades < 30 && <div className="rounded-xl border border-amber-400/25 bg-amber-400/[0.06] px-3 py-2 text-xs text-amber-200">Only {ts.trades} closed trades — treat these figures as anecdotal, not statistically meaningful.</div>}
      {isLoading ? <div className="skeleton h-40 rounded-2xl" /> : (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-8">
          <Panel bodyClass="p-3"><Stat label="Trades" value={ts.trades ?? 0} /></Panel>
          <Panel bodyClass="p-3"><Stat label="Win rate" value={ts.win_rate !== null && ts.win_rate !== undefined ? `${(ts.win_rate * 100).toFixed(1)}%` : "—"} /></Panel>
          <Panel bodyClass="p-3"><Stat label="Profit factor" value={num(ts.profit_factor)} /></Panel>
          <Panel bodyClass="p-3"><Stat label="Expectancy" tone={signColor(ts.expectancy)} value={money(ts.expectancy, { sign: true })} sub="per trade" /></Panel>
          <Panel bodyClass="p-3"><Stat label="Avg win / loss" value={<span className="text-base"><span className="text-emerald-300">{money(ts.avg_win)}</span> / <span className="text-rose-300">{money(ts.avg_loss)}</span></span>} /></Panel>
          <Panel bodyClass="p-3"><Stat label="Avg R" value={num(ts.avg_r)} /></Panel>
          <Panel bodyClass="p-3"><Stat label="Max DD" value={pct(es.max_drawdown_pct ?? ms.max_drawdown_pct, 2, false)} /></Panel>
          <Panel bodyClass="p-3"><Stat label="Sharpe (hourly)" value={num(ms.sharpe)} sub={`Sortino ${num(ms.sortino)}`} /></Panel>
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-3">
        <Panel className="lg:col-span-2" title="Daily realised P&L"><Bars data={data?.daily_pnl ?? {}} /></Panel>
        <Panel title="Risk statistics (Math agent)">
          {ms.note ? <div className="text-sm text-slate-500">{ms.note}</div> : (
            <div className="grid grid-cols-2 gap-4">
              <Stat label="Volatility (ann.)" value={pct(ms.volatility_pct, 1, false)} />
              <Stat label="VaR 95% (1h)" value={pct(ms.var95_pct, 3, false)} sub={`CVaR ${pct(ms.cvar95_pct, 3, false)}`} />
              <Stat label="Parametric VaR" value={pct(ms.parametric_var95_pct, 3, false)} />
              <Stat label="Beta to BTC" value={num(ms.beta_to_btc)} />
              <Stat label="Return" tone={signColor(ms.total_return_pct)} value={pct(ms.total_return_pct)} sub="last 30 days" />
              <Stat label="Snapshots" value={ms.points ?? 0} sub={`${ms.hourly_points ?? 0} hourly`} />
            </div>
          )}
        </Panel>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Attribution title="By instrument" rows={data?.by_symbol ?? {}} />
        <Attribution title="By strategy" rows={data?.by_strategy ?? {}} />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Monte Carlo (trade resampling)">
          {data?.monte_carlo ? (
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
              <Stat label="Return p5" tone={signColor(data.monte_carlo.final_return_pct.p5)} value={pct(data.monte_carlo.final_return_pct.p5)} />
              <Stat label="Return p50" tone={signColor(data.monte_carlo.final_return_pct.p50)} value={pct(data.monte_carlo.final_return_pct.p50)} />
              <Stat label="Return p95" tone={signColor(data.monte_carlo.final_return_pct.p95)} value={pct(data.monte_carlo.final_return_pct.p95)} />
              <Stat label="Max DD p50" value={pct(data.monte_carlo.max_drawdown_pct.p50, 2, false)} />
              <Stat label="Max DD p95" value={pct(data.monte_carlo.max_drawdown_pct.p95, 2, false)} />
              <Stat label="P(loss)" value={`${(data.monte_carlo.probability_of_loss * 100).toFixed(0)}%`} sub={`${data.monte_carlo.runs} runs`} />
            </div>
          ) : <Empty title="Needs at least 5 closed trades" />}
        </Panel>
        <Panel title="Decision outcomes">
          <div className="flex flex-wrap gap-2">{Object.entries(data?.decisions ?? {}).map(([k, v]) => <span key={k} className="chip border-white/10 text-slate-300">{k.replace(/_/g, " ")} <b className="num text-slate-100">{String(v)}</b></span>)}</div>
          <div className="mt-3 text-xs text-slate-500">Monthly P&amp;L: {Object.entries(data?.monthly_pnl ?? {}).map(([k, v]) => `${k} ${money(v as number, { sign: true })}`).join(" · ") || "—"}</div>
        </Panel>
      </div>
    </div>
  );
}
