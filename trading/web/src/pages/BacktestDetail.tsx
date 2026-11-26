import { useQuery } from "@tanstack/react-query";
import { FlaskConical } from "lucide-react";
import { useParams } from "react-router-dom";
import { EquityChart } from "../components/charts";
import { Crumb, PageHeader } from "../components/Layout";
import { Badge, Empty, ErrorNote, Panel, Spinner, Stat, cx, statusTone } from "../components/ui";
import { get } from "../lib/api";
import { dt, duration, money, num, pct, price, signColor } from "../lib/format";
import type { BacktestRow } from "../lib/types";

export default function BacktestDetail() {
  const { id } = useParams();
  const { data: b, error } = useQuery({ queryKey: ["backtest", id], queryFn: () => get<BacktestRow>(`/backtests/${id}`),
    refetchInterval: (q) => (q.state.data && ["queued", "running"].includes(q.state.data.status) ? 2000 : false) });
  if (error) return <ErrorNote error={error} />;
  if (!b) return <div className="skeleton h-72 rounded-2xl" />;
  const m = b.metrics ?? {};
  const wf = m.walk_forward ?? {};
  return (
    <div className="space-y-4">
      <Crumb to="/backtests" label="Backtests" />
      <PageHeader title={`Backtest #${b.id}: ${b.strategy.replace(/_/g, " ")} on ${b.symbol}`} icon={<FlaskConical className="h-6 w-6 text-cyan-300" />}
        subtitle={<>{b.timeframe} · {dt(b.start_ts)} → {dt(b.end_ts)} · fees {m.fee_bps ?? "?"} bps · slippage {m.slippage_bps ?? "?"} bps · {m.allow_short ? "long & short" : "long only"}</>}
        actions={<Badge tone={statusTone(b.status)}>{b.status}</Badge>} />
      {["queued", "running"].includes(b.status) && <Panel><div className="flex items-center gap-3 text-sm text-slate-300"><Spinner /> Fetching real history and simulating… this takes a few seconds.</div></Panel>}
      {b.status === "failed" && <ErrorNote error={new Error(b.error ?? "failed")} />}
      {b.status === "done" && (
        <>
          {(m.warnings ?? []).map((w: string) => <div key={w} className="rounded-xl border border-amber-400/25 bg-amber-400/[0.06] px-3 py-2 text-xs text-amber-200">{w}</div>)}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-8">
            <Panel bodyClass="p-3"><Stat label="Return" tone={signColor(m.total_return_pct)} value={pct(m.total_return_pct)} sub={`buy & hold ${pct(m.benchmark_return_pct)}`} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Final equity" value={money(m.final_equity)} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Trades" value={m.trades} sub={`${m.signals ?? 0} signals`} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Win rate" value={m.win_rate !== null && m.win_rate !== undefined ? `${(m.win_rate * 100).toFixed(1)}%` : "—"} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Profit factor" value={num(m.profit_factor)} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Sharpe" value={num(m.sharpe)} sub={`Sortino ${num(m.sortino)}`} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Max DD" value={pct(m.max_drawdown_pct, 2, false)} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Exposure" value={pct(m.exposure_pct, 1, false)} sub={`${m.bars} bars`} /></Panel>
          </div>
          <div className="grid gap-4 xl:grid-cols-3">
            <Panel className="xl:col-span-2" title="Equity curve">{(b.equity_curve?.length ?? 0) > 1 ? <EquityChart points={b.equity_curve as any} height={300} /> : <Empty title="No equity data" />}</Panel>
            <Panel title="Walk-forward (70% / 30%)">
              <div className="space-y-4">
                {(["in_sample", "out_of_sample"] as const).map((k) => (
                  <div key={k}><div className="panel-title mb-2">{k.replace(/_/g, " ")}</div>
                    {wf[k]?.error ? <div className="text-xs text-slate-500">{wf[k].error}</div> : (
                      <div className="grid grid-cols-3 gap-3"><Stat label="Return" tone={signColor(wf[k]?.total_return_pct)} value={pct(wf[k]?.total_return_pct)} /><Stat label="PF" value={num(wf[k]?.profit_factor)} /><Stat label="Trades" value={wf[k]?.trades ?? 0} /></div>
                    )}</div>
                ))}
                <p className="text-[11px] text-slate-500">If out-of-sample collapses relative to in-sample, the edge is likely curve-fitted.</p>
              </div>
            </Panel>
          </div>
          <Panel title={`Trades (${b.trades?.length ?? 0})`}>
            <div className="-mx-4 max-h-[420px] overflow-auto scroll-thin">
              <table className="table-x"><thead><tr><th>Entry</th><th>Side</th><th className="text-right">Entry</th><th className="text-right">Exit</th><th className="text-right">P&amp;L</th><th className="text-right">R</th><th>Held</th><th>Exit reason</th></tr></thead>
                <tbody>{(b.trades ?? []).slice().reverse().map((t: any, i: number) => (
                  <tr key={i}><td className="num text-xs text-slate-400">{dt(t.entry_ts)}</td><td><Badge tone={t.direction > 0 ? "green" : "red"}>{t.direction > 0 ? "long" : "short"}</Badge></td>
                    <td className="num text-right">{price(t.entry)}</td><td className="num text-right">{price(t.exit)}</td>
                    <td className={cx("num text-right", signColor(t.pnl))}>{money(t.pnl, { sign: true })}</td><td className="num text-right">{num(t.r_multiple)}</td>
                    <td className="text-xs">{duration(t.holding_seconds)}</td><td className="text-xs text-slate-400">{t.exit_reason}</td></tr>))}</tbody></table>
            </div>
          </Panel>
        </>
      )}
    </div>
  );
}
