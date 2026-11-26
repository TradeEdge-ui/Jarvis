import { useQuery } from "@tanstack/react-query";
import { Activity, BrainCircuit, Gauge, Network, RefreshCw, ShieldCheck, Sparkles, TrendingUp, Wallet } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AgentNetwork } from "../components/AgentNetwork";
import { PriceChart } from "../components/charts";
import { PageHeader } from "../components/Layout";
import { Badge, Bar, LiveNumber, Panel, Stat, cx } from "../components/ui";
import { ActivityFeed, DecisionRows, FearGreedGauge, PendingApprovals, PositionsTable, SessionGrid, UpcomingEvents, WatchList } from "../components/widgets";
import { get, post } from "../lib/api";
import { ago, money, pct, signColor } from "../lib/format";
import { useLive } from "../lib/store";
import type { Decision } from "../lib/types";

export default function CommandCenter() {
  const account = useLive((s) => s.account);
  const positions = useLive((s) => s.positions);
  const trading = useLive((s) => s.trading);
  const agents = useLive((s) => s.agents);
  const briefing = useLive((s) => s.briefing);
  const liveDecisions = useLive((s) => s.decisions);
  const user = useLive((s) => s.user);
  const [symbol, setSymbol] = useState<string | null>(null);
  const sym = symbol ?? trading?.watchlist?.[0] ?? "BTC-USD";
  const tf = trading?.timeframe ?? "1h";
  const { data: decisionData } = useQuery({ queryKey: ["decisions", "recent", liveDecisions[0]?.id], queryFn: () => get<{ decisions: Decision[] }>("/decisions?limit=8") });
  const [briefBusy, setBriefBusy] = useState(false);
  const pos = positions.find((p) => p.symbol === sym);
  const lines = useMemo(() => pos ? [
    { price: pos.avg_price, color: "#94a3b8", title: "entry" },
    ...(pos.stop_loss ? [{ price: pos.stop_loss, color: "#fb7185", title: "stop" }] : []),
    ...(pos.take_profit ? [{ price: pos.take_profit, color: "#34d399", title: "target" }] : []),
  ] : [], [pos]);
  const agentList = Object.values(agents);
  const working = agentList.filter((a) => ["running", "processing"].includes(a.status)).length;
  const errors = agentList.filter((a) => a.status === "error").length;
  const refreshBriefing = async () => { setBriefBusy(true); try { await post("/briefing"); } finally { setBriefBusy(false); } };

  return (
    <div className="space-y-4">
      <PageHeader title="Command Center" icon={<BrainCircuit className="h-6 w-6 text-cyan-300" />}
        subtitle={<>Live paper portfolio · {agentList.length} agents · mode <b className="text-slate-300">{trading?.mode ?? "…"}</b> · {trading?.timeframe} bars</>}
        actions={user?.role !== "viewer" ? <Link to="/approvals" className="btn-ghost"><ShieldCheck className="h-4 w-4" /> Approvals</Link> : null} />

      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Panel className="col-span-2 md:col-span-1 xl:col-span-2" bodyClass="p-4" glow="#22d3ee">
          <Stat big label="Equity" icon={<Wallet className="h-3.5 w-3.5" />} value={<LiveNumber value={account?.equity} format={(v) => money(v)} />}
            sub={<>since start <span className={signColor(account?.total_pnl)}>{money(account?.total_pnl, { sign: true })} ({pct(account?.total_return_pct)})</span></>} />
        </Panel>
        <Panel bodyClass="p-4"><Stat label="Today" tone={signColor(account?.day_pnl)} value={money(account?.day_pnl, { sign: true })} sub={pct(account?.day_pnl_pct)} /></Panel>
        <Panel bodyClass="p-4"><Stat label="Unrealised" tone={signColor(account?.unrealized_pnl)} value={money(account?.unrealized_pnl, { sign: true })} sub={`realised ${money(account?.realized_pnl, { sign: true })}`} /></Panel>
        <Panel bodyClass="p-4">
          <Stat label="Drawdown" tone={(account?.drawdown_pct ?? 0) > 5 ? "text-rose-300" : "text-slate-100"} value={pct(account?.drawdown_pct, 2, false)} sub={`peak ${money(account?.peak_equity, { compact: true })}`} />
          <Bar className="mt-2" value={account?.drawdown_pct ?? 0} max={10} tone="#fb7185" />
        </Panel>
        <Panel bodyClass="p-4">
          <Stat label="Exposure" value={pct(account?.gross_exposure_pct, 1, false)} sub={`${account?.open_positions ?? 0} positions · BP ${money(account?.buying_power, { compact: true })}`} />
          <Bar className="mt-2" value={account?.gross_exposure_pct ?? 0} max={100} />
        </Panel>
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        <Panel className="xl:col-span-2" title={<span className="flex items-center gap-2"><TrendingUp className="h-3.5 w-3.5" /> {sym} · {tf}</span>}
          action={<Link to={`/markets/${sym}`} className="text-xs text-slate-400 hover:text-cyan-200">open market →</Link>} bodyClass="p-2 sm:p-3">
          <div className="mb-2 flex gap-1.5 overflow-x-auto px-1 scroll-thin">
            {(trading?.watchlist ?? []).map((s) => (
              <button key={s} onClick={() => setSymbol(s)} className={cx("chip whitespace-nowrap", s === sym ? "border-cyan-400/40 bg-cyan-400/15 text-cyan-200" : "border-white/10 text-slate-400 hover:text-slate-200")}>{s}</button>
            ))}
          </div>
          <PriceChart symbol={sym} timeframe={tf} height={360} lines={lines} />
        </Panel>
        <Panel title={<span className="flex items-center gap-2"><Network className="h-3.5 w-3.5" /> Agent network</span>}
          action={<span className="text-[11px] text-slate-500">{working} working{errors ? <span className="text-rose-300"> · {errors} error</span> : null}</span>}>
          <AgentNetwork size={380} />
          <div className="mt-1 flex justify-center gap-3 text-[10px] text-slate-500">
            <span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-cyan-400" />request</span>
            <span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-violet-400" />reply</span>
            <span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />event</span>
          </div>
        </Panel>
      </div>

      <div className="grid gap-4 lg:grid-cols-2 xl:grid-cols-3">
        <Panel title={<span className="flex items-center gap-2"><Activity className="h-3.5 w-3.5" /> Live agent activity</span>} bodyClass="max-h-[420px] overflow-y-auto p-3 scroll-thin">
          <ActivityFeed max={60} />
        </Panel>
        <Panel title="Watchlist" action={<Link to="/markets" className="text-xs text-slate-400 hover:text-cyan-200">markets →</Link>} bodyClass="px-3 pb-2 pt-1">
          <WatchList selected={sym} onSelect={setSymbol} />
        </Panel>
        <div className="space-y-4">
          <Panel title="Awaiting your approval" action={<Link to="/approvals" className="text-xs text-slate-400 hover:text-cyan-200">all →</Link>}>
            <PendingApprovals limit={2} />
          </Panel>
          <Panel title={<span className="flex items-center gap-2"><Gauge className="h-3.5 w-3.5" /> Sentiment</span>}><FearGreedGauge /></Panel>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2 xl:grid-cols-3">
        <Panel className="xl:col-span-2" title="Open positions" action={<Link to="/portfolio" className="text-xs text-slate-400 hover:text-cyan-200">portfolio →</Link>}>
          <PositionsTable positions={positions} compact />
        </Panel>
        <Panel title="Market sessions"><SessionGrid /><div className="mt-4 border-t border-white/[0.05] pt-3"><div className="panel-title mb-2">Upcoming events</div><UpcomingEvents /></div></Panel>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Recent decisions" action={<Link to="/history" className="text-xs text-slate-400 hover:text-cyan-200">history →</Link>}>
          <DecisionRows decisions={decisionData?.decisions ?? []} />
        </Panel>
        <Panel title={<span className="flex items-center gap-2"><Sparkles className="h-3.5 w-3.5" /> Orchestrator briefing</span>}
          action={<button onClick={refreshBriefing} disabled={briefBusy} className="text-slate-400 hover:text-cyan-200" title="Regenerate"><RefreshCw className={cx("h-4 w-4", briefBusy && "animate-spin")} /></button>}>
          {briefing ? (
            <div className="space-y-2 text-sm leading-relaxed text-slate-300">
              {briefing.narrated && <p className="rounded-xl border border-violet-400/20 bg-violet-400/[0.05] p-3 text-slate-200">{briefing.narrated} <Badge tone="violet" className="ml-1">Claude</Badge></p>}
              {briefing.text.split("\n").map((l, i) => <p key={i}>{l}</p>)}
              <div className="text-[11px] text-slate-500">{ago(briefing.ts)}</div>
            </div>
          ) : <div className="text-sm text-slate-500">The first briefing is prepared shortly after start-up.</div>}
        </Panel>
      </div>
    </div>
  );
}
