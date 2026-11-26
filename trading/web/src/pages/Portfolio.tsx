import { useQuery } from "@tanstack/react-query";
import { Wallet } from "lucide-react";
import { useState } from "react";
import { EquityChart } from "../components/charts";
import { PageHeader } from "../components/Layout";
import { Badge, Bar, Empty, LiveNumber, Panel, Stat, Tabs } from "../components/ui";
import { PositionsTable } from "../components/widgets";
import { get } from "../lib/api";
import { money, pct, signColor } from "../lib/format";
import { useLive } from "../lib/store";

const COLORS: Record<string, string> = { crypto: "#22d3ee", fx: "#a78bfa", metal: "#facc15", equity: "#34d399", other: "#94a3b8" };

function Donut({ parts }: { parts: { label: string; value: number; color: string }[] }) {
  const total = parts.reduce((a, b) => a + b.value, 0);
  if (!total) return <Empty title="Fully in cash" hint="No market exposure." />;
  let acc = 0;
  const R = 52, C = 2 * Math.PI * R;
  return (
    <div className="flex items-center gap-5">
      <svg viewBox="0 0 140 140" className="w-36 -rotate-90">
        <circle cx="70" cy="70" r={R} fill="none" stroke="rgba(255,255,255,.05)" strokeWidth="16" />
        {parts.map((p) => {
          const len = (p.value / total) * C;
          const el = <circle key={p.label} cx="70" cy="70" r={R} fill="none" stroke={p.color} strokeWidth="16" strokeDasharray={`${len} ${C - len}`} strokeDashoffset={-acc} style={{ filter: `drop-shadow(0 0 6px ${p.color}66)` }} />;
          acc += len;
          return el;
        })}
      </svg>
      <div className="space-y-1.5">{parts.map((p) => <div key={p.label} className="flex items-center gap-2 text-sm"><span className="h-2.5 w-2.5 rounded-sm" style={{ background: p.color }} /><span className="w-20 text-slate-300">{p.label}</span><span className="num text-slate-400">{(p.value / total * 100).toFixed(1)}%</span></div>)}</div>
    </div>
  );
}

export default function Portfolio() {
  const account = useLive((s) => s.account);
  const positions = useLive((s) => s.positions);
  const [days, setDays] = useState<"1" | "7" | "30" | "365">("7");
  const { data } = useQuery({ queryKey: ["equity", days], queryFn: () => get<{ points: [number, number, number][] }>(`/portfolio/equity?days=${days}`), refetchInterval: 60_000 });
  const parts = Object.entries(account?.exposure_by_class ?? {}).map(([k, v]) => ({ label: k, value: v, color: COLORS[k] ?? COLORS.other }));
  if (account) parts.push({ label: "cash", value: Math.max(0, account.equity - (account.gross_exposure ?? 0)), color: "#334155" });
  return (
    <div className="space-y-4">
      <PageHeader title="Portfolio" icon={<Wallet className="h-6 w-6 text-cyan-300" />} subtitle="Aggregated across the internal paper broker and any connected broker sandboxes." />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        <Panel className="col-span-2" bodyClass="p-4"><Stat big label="Equity" value={<LiveNumber value={account?.equity} format={(v) => money(v)} />} sub={<>return <span className={signColor(account?.total_return_pct)}>{pct(account?.total_return_pct)}</span> on {money(account?.starting_balance)}</>} /></Panel>
        <Panel bodyClass="p-4"><Stat label="Cash" value={money(account?.cash)} /></Panel>
        <Panel bodyClass="p-4"><Stat label="Buying power" value={money(account?.buying_power)} /></Panel>
        <Panel bodyClass="p-4"><Stat label="Realised" tone={signColor(account?.realized_pnl)} value={money(account?.realized_pnl, { sign: true })} sub={`fees ${money(account?.fees_paid)}`} /></Panel>
        <Panel bodyClass="p-4"><Stat label="Unrealised" tone={signColor(account?.unrealized_pnl)} value={money(account?.unrealized_pnl, { sign: true })} /></Panel>
        <Panel bodyClass="p-4"><Stat label="Drawdown" value={pct(account?.drawdown_pct, 2, false)} sub={`peak ${money(account?.peak_equity)}`} /><Bar className="mt-2" value={account?.drawdown_pct ?? 0} max={10} tone="#fb7185" /></Panel>
      </div>
      <div className="grid gap-4 xl:grid-cols-3">
        <Panel className="xl:col-span-2" title="Equity curve" action={<Tabs tabs={[{ id: "1", label: "1D" }, { id: "7", label: "7D" }, { id: "30", label: "30D" }, { id: "365", label: "1Y" }]} value={days} onChange={setDays} />}>
          {(data?.points?.length ?? 0) > 1 ? <EquityChart points={data!.points} height={280} baseline={account?.starting_balance} /> : <Empty title="Collecting equity history" hint="The P&L agent snapshots equity every minute." />}
        </Panel>
        <Panel title="Allocation"><Donut parts={parts} /></Panel>
      </div>
      <Panel title={`Open positions (${positions.length})`}><PositionsTable positions={positions} /></Panel>
      <Panel title="Accounts by venue">
        <div className="grid gap-3 md:grid-cols-3">
          {(account?.accounts ?? []).map((a) => (
            <div key={a.broker} className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-3">
              <div className="flex items-center justify-between"><span className="font-semibold capitalize text-slate-100">{a.broker === "paper" ? "Internal paper broker" : `${a.broker} sandbox`}</span><Badge tone={a.connected ? "green" : "red"} dot>{a.connected ? "connected" : "offline"}</Badge></div>
              <div className="mt-2 grid grid-cols-2 gap-2 text-xs"><div className="text-slate-500">Equity <div className="num text-slate-200">{money(a.equity)}</div></div><div className="text-slate-500">Cash <div className="num text-slate-200">{money(a.cash)}</div></div></div>
              {a.error && <div className="mt-2 text-xs text-rose-300">{a.error}</div>}
              <div className="mt-2 text-[10px] uppercase tracking-wider text-emerald-300/80">{a.sandbox ? "sandbox · no real money" : ""}</div>
            </div>
          ))}
        </div>
      </Panel>
    </div>
  );
}
