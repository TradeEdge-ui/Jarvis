import { useQuery } from "@tanstack/react-query";
import { FlaskConical, Play } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { PageHeader } from "../components/Layout";
import { Badge, Empty, ErrorNote, Field, Panel, Spinner, cx, statusTone } from "../components/ui";
import { get, post } from "../lib/api";
import { ago, num, pct, signColor } from "../lib/format";
import { useLive } from "../lib/store";
import type { BacktestRow } from "../lib/types";

export default function Backtests() {
  const trading = useLive((s) => s.trading);
  const user = useLive((s) => s.user);
  const navigate = useNavigate();
  const strategies = useQuery({ queryKey: ["strategies"], queryFn: () => get<any>("/strategies"), refetchInterval: 60_000 });
  const list = useQuery({ queryKey: ["backtests"], queryFn: () => get<{ backtests: BacktestRow[] }>("/backtests"), refetchInterval: 5_000 });
  const [form, setForm] = useState({ symbol: "", strategy: "ema_trend", timeframe: "1h", days: 90 });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  useEffect(() => { if (!form.symbol && trading?.watchlist?.length) setForm((f) => ({ ...f, symbol: trading.watchlist[0], timeframe: trading.timeframe })); }, [trading, form.symbol]);
  const run = async () => {
    setBusy(true); setErr(null);
    try { const r = await post<{ id: number }>("/backtests", form); navigate(`/backtests/${r.id}`); } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const evaluation = strategies.data?.evaluation?.results ?? {};
  const gate = strategies.data?.evidence_gate;
  const strats: string[] = (strategies.data?.strategies ?? []).map((s: any) => s.name);
  return (
    <div className="space-y-4">
      <PageHeader title="Backtesting & testing" icon={<FlaskConical className="h-6 w-6 text-cyan-300" />}
        subtitle="Real exchange history · next-bar-open fills · fees & slippage · conservative stop-first intrabar rule · walk-forward validation." />
      <div className="grid gap-4 xl:grid-cols-3">
        <Panel title="Run a backtest">
          {user?.role === "viewer" ? <div className="text-sm text-slate-500">Viewers cannot start backtests.</div> : (
            <div className="space-y-3">
              <Field label="Instrument"><select className="input" value={form.symbol} onChange={(e) => setForm({ ...form, symbol: e.target.value })}>{(trading?.watchlist ?? []).map((s) => <option key={s}>{s}</option>)}</select></Field>
              <Field label="Strategy"><select className="input" value={form.strategy} onChange={(e) => setForm({ ...form, strategy: e.target.value })}>{[...strats, "ensemble"].map((s) => <option key={s} value={s}>{s.replace(/_/g, " ")}</option>)}</select></Field>
              <div className="grid grid-cols-2 gap-3">
                <Field label="Timeframe"><select className="input" value={form.timeframe} onChange={(e) => setForm({ ...form, timeframe: e.target.value })}>{["5m", "15m", "1h", "6h", "1d"].map((t) => <option key={t}>{t}</option>)}</select></Field>
                <Field label="Days of history"><input className="input num" type="number" min={7} max={730} value={form.days} onChange={(e) => setForm({ ...form, days: Number(e.target.value) })} /></Field>
              </div>
              <ErrorNote error={err} />
              <button className="btn-primary w-full" disabled={busy || !form.symbol} onClick={run}>{busy ? <Spinner /> : <Play className="h-4 w-4" />} Run backtest</button>
              <p className="text-[11px] text-slate-500">Uses the current fee/slippage settings and risk per trade. Short entries follow the instrument's short-selling setting.</p>
            </div>
          )}
        </Panel>
        <Panel className="xl:col-span-2" title="Evidence gate — walk-forward out-of-sample results"
          action={gate && <span className="text-[11px] text-slate-500">gate: PF ≥ {gate.profit_factor} over ≥ {gate.min_trades} trades · {gate.timeframe} · {gate.days}d</span>}>
          {!Object.keys(evaluation).length ? <Empty title="Evaluation pending" hint="The Backtesting agent runs the first walk-forward evaluation shortly after start-up and every 6 hours." /> : (
            <div className="-mx-4 overflow-x-auto scroll-thin">
              <table className="table-x">
                <thead><tr><th>Instrument</th>{strats.map((s) => <th key={s} className="text-center">{s.replace(/_/g, " ")}</th>)}</tr></thead>
                <tbody>{Object.entries(evaluation).map(([sym, row]: [string, any]) => (
                  <tr key={sym}><td className="font-medium text-slate-200">{sym}</td>
                    {strats.map((s) => {
                      const o = row[s]?.out_of_sample ?? {};
                      const pass = gate && (gate.profit_factor <= 0 || ((o.profit_factor ?? 0) >= gate.profit_factor && (o.trades ?? 0) >= gate.min_trades));
                      return <td key={s} className="text-center"><span className={cx("num rounded-lg px-2 py-1 text-xs", pass ? "bg-emerald-400/15 text-emerald-200" : "bg-white/[0.03] text-slate-500")} title={`OOS return ${pct(o.total_return_pct)} · IS PF ${num(row[s]?.in_sample?.profit_factor)}`}>
                        PF {o.profit_factor === null || o.profit_factor === undefined ? "—" : num(o.profit_factor)} · {o.trades ?? 0}t</span></td>;
                    })}</tr>))}</tbody>
              </table>
              <p className="px-4 pt-2 text-[11px] text-slate-500">Green cells may open trades on that instrument. In-sample results often look good and then fail out-of-sample — that is exactly what the gate protects against.</p>
            </div>
          )}
        </Panel>
      </div>
      <Panel title="Backtest runs">
        {!list.data?.backtests?.length ? <Empty title="No backtests yet" /> : (
          <div className="-mx-4 overflow-x-auto scroll-thin">
            <table className="table-x">
              <thead><tr><th>#</th><th>When</th><th>Strategy</th><th>Instrument</th><th>TF</th><th>Status</th><th className="text-right">Return</th><th className="text-right">Benchmark</th><th className="text-right">Trades</th><th className="text-right">PF</th><th className="text-right">Max DD</th></tr></thead>
              <tbody>{list.data.backtests.map((b) => (
                <tr key={b.id} className="cursor-pointer" onClick={() => navigate(`/backtests/${b.id}`)}>
                  <td><Link to={`/backtests/${b.id}`} className="text-cyan-300">{b.id}</Link></td><td className="text-xs text-slate-400">{ago(b.created_at)}</td>
                  <td className="text-slate-200">{b.strategy}</td><td>{b.symbol}</td><td className="text-xs">{b.timeframe}</td>
                  <td><Badge tone={statusTone(b.status)}>{b.status}</Badge></td>
                  <td className={cx("num text-right", signColor(b.metrics?.total_return_pct))}>{pct(b.metrics?.total_return_pct)}</td>
                  <td className={cx("num text-right", signColor(b.metrics?.benchmark_return_pct))}>{pct(b.metrics?.benchmark_return_pct)}</td>
                  <td className="num text-right">{b.metrics?.trades ?? "—"}</td><td className="num text-right">{num(b.metrics?.profit_factor)}</td>
                  <td className="num text-right">{pct(b.metrics?.max_drawdown_pct, 2, false)}</td>
                </tr>))}</tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}
