import { useQuery } from "@tanstack/react-query";
import { History as HistoryIcon } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { PageHeader } from "../components/Layout";
import { Badge, Empty, Panel, Tabs, cx, statusTone } from "../components/ui";
import { CancelOrderButton } from "../components/widgets";
import { get } from "../lib/api";
import { dt, duration, money, pct, price, qty, signColor } from "../lib/format";
import { useLive } from "../lib/store";
import type { Decision, OrderRow, TradeRow } from "../lib/types";

type Tab = "decisions" | "orders" | "trades";

export default function HistoryPage() {
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as Tab) ?? "decisions";
  const [holds, setHolds] = useState(false);
  const [symbol, setSymbol] = useState("");
  const ordersVersion = useLive((s) => s.ordersVersion);
  const lastDecision = useLive((s) => s.decisions[0]?.id);
  const dq = useQuery({ queryKey: ["decisions", "all", holds, symbol, lastDecision], queryFn: () => get<{ decisions: Decision[] }>(`/decisions?limit=200&include_holds=${holds}${symbol ? `&symbol=${symbol}` : ""}`), enabled: tab === "decisions" });
  const oq = useQuery({ queryKey: ["orders", ordersVersion, symbol], queryFn: () => get<{ orders: OrderRow[] }>(`/orders?limit=300${symbol ? `&symbol=${symbol}` : ""}`), enabled: tab === "orders" });
  const tq = useQuery({ queryKey: ["trades", ordersVersion, symbol], queryFn: () => get<{ trades: TradeRow[] }>(`/trades?limit=500${symbol ? `&symbol=${symbol}` : ""}`), enabled: tab === "trades" });
  return (
    <div className="space-y-4">
      <PageHeader title="Trading history" icon={<HistoryIcon className="h-6 w-6 text-cyan-300" />} subtitle="Every decision the agents made, every order and every closed trade — with full reasoning."
        actions={<input className="input w-36" placeholder="Filter symbol" value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} />} />
      <Tabs tabs={[{ id: "decisions", label: "Decisions" }, { id: "orders", label: "Orders" }, { id: "trades", label: "Closed trades" }]} value={tab} onChange={(t) => setParams({ tab: t })} />
      {tab === "decisions" && (
        <Panel title="Decision records" action={<label className="flex items-center gap-2 text-xs text-slate-400"><input type="checkbox" className="accent-cyan-400" checked={holds} onChange={(e) => setHolds(e.target.checked)} /> include holds</label>}>
          <div className="-mx-4 overflow-x-auto scroll-thin">
            <table className="table-x">
              <thead><tr><th>#</th><th>Time</th><th>Symbol</th><th>Action</th><th>Status</th><th>Strategy</th><th className="text-right">Conf.</th><th className="text-right">Score</th><th className="text-right">Qty</th><th className="text-right">Entry</th><th>Mode</th></tr></thead>
              <tbody>
                {(dq.data?.decisions ?? []).map((d) => (
                  <tr key={d.id} className="cursor-pointer">
                    <td><Link className="text-cyan-300 hover:underline" to={`/decisions/${d.id}`}>{d.id}</Link></td>
                    <td className="num text-xs text-slate-400">{dt(d.ts)}</td>
                    <td className="font-medium text-slate-200">{d.symbol}</td>
                    <td className={cx("font-semibold", d.action === "buy" ? "text-emerald-300" : d.action === "sell" ? "text-rose-300" : "text-slate-400")}>{d.action}</td>
                    <td><Badge tone={statusTone(d.status)}>{d.status.replace(/_/g, " ")}</Badge></td>
                    <td className="text-xs text-slate-400">{d.strategy ?? "—"}</td>
                    <td className="num text-right">{d.confidence.toFixed(2)}</td>
                    <td className={cx("num text-right", signColor(d.score))}>{d.score.toFixed(2)}</td>
                    <td className="num text-right">{qty(d.quantity)}</td>
                    <td className="num text-right">{price(d.entry_price)}</td>
                    <td className="text-xs text-slate-500">{d.mode}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!dq.isLoading && !dq.data?.decisions?.length && <Empty title="No decisions match" hint="Tick 'include holds' to see every evaluation, including those that ended in HOLD." />}
          </div>
        </Panel>
      )}
      {tab === "orders" && (
        <Panel title="Orders">
          <div className="-mx-4 overflow-x-auto scroll-thin">
            <table className="table-x">
              <thead><tr><th>#</th><th>Time</th><th>Venue</th><th>Symbol</th><th>Side</th><th>Type</th><th className="text-right">Qty</th><th className="text-right">Fill</th><th className="text-right">Fees</th><th>Status</th><th>Source</th><th>Note</th><th /></tr></thead>
              <tbody>{(oq.data?.orders ?? []).map((o) => (
                <tr key={o.id}>
                  <td className="text-slate-500">{o.id}</td><td className="num text-xs text-slate-400">{dt(o.created_at)}</td><td className="text-xs">{o.broker}</td>
                  <td className="font-medium text-slate-200">{o.symbol}</td><td className={o.side === "buy" ? "text-emerald-300" : "text-rose-300"}>{o.side}{o.reduce_only ? " (close)" : ""}</td><td className="text-xs">{o.type}</td>
                  <td className="num text-right">{qty(o.quantity)}</td><td className="num text-right">{price(o.avg_fill_price)}</td><td className="num text-right text-slate-400">{money(o.fees)}</td>
                  <td><Badge tone={statusTone(o.status)}>{o.status}</Badge></td><td className="text-xs text-slate-400">{o.source}</td>
                  <td className="max-w-xs truncate text-xs text-slate-500" title={o.reason ?? ""}>{o.reason ?? ""}{o.decision_id ? <Link to={`/decisions/${o.decision_id}`} className="ml-1 text-cyan-300">#{o.decision_id}</Link> : null}</td>
                  <td>{o.status === "open" && <CancelOrderButton id={o.id} onDone={() => oq.refetch()} />}</td>
                </tr>))}</tbody>
            </table>
            {!oq.isLoading && !oq.data?.orders?.length && <Empty title="No orders yet" />}
          </div>
        </Panel>
      )}
      {tab === "trades" && (
        <Panel title="Closed trades">
          <div className="-mx-4 overflow-x-auto scroll-thin">
            <table className="table-x">
              <thead><tr><th>Exit</th><th>Symbol</th><th>Side</th><th className="text-right">Qty</th><th className="text-right">Entry</th><th className="text-right">Exit</th><th className="text-right">P&amp;L</th><th className="text-right">R</th><th>Held</th><th>Reason</th><th>Strategy</th></tr></thead>
              <tbody>{(tq.data?.trades ?? []).map((t) => (
                <tr key={t.id}>
                  <td className="num text-xs text-slate-400">{dt(t.exit_time)}</td><td className="font-medium text-slate-200">{t.symbol}</td>
                  <td><Badge tone={t.direction > 0 ? "green" : "red"}>{t.side}</Badge></td><td className="num text-right">{qty(t.quantity)}</td>
                  <td className="num text-right">{price(t.entry_price)}</td><td className="num text-right">{price(t.exit_price)}</td>
                  <td className={cx("num text-right font-semibold", signColor(t.pnl))}>{money(t.pnl, { sign: true })}<div className="text-[10px] font-normal">{pct(t.pnl_pct)}</div></td>
                  <td className={cx("num text-right", signColor(t.r_multiple))}>{t.r_multiple !== null ? t.r_multiple.toFixed(2) : "—"}</td>
                  <td className="text-xs text-slate-400">{duration(t.holding_seconds)}</td><td className="text-xs">{t.exit_reason}</td><td className="text-xs text-slate-400">{t.strategy}</td>
                </tr>))}</tbody>
            </table>
            {!tq.isLoading && !tq.data?.trades?.length && <Empty title="No closed trades yet" hint="Round trips appear here once a position is closed by a stop, a target, a signal or you." />}
          </div>
        </Panel>
      )}
    </div>
  );
}
