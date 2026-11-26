import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, motion } from "framer-motion";
import { Check, Clock, Pencil, ShieldCheck, X, XCircle } from "lucide-react";
import { Fragment, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { del, get, patch, post } from "../lib/api";
import { ago, dt, money, pct, price, qty, signColor, until } from "../lib/format";
import { useLive } from "../lib/store";
import type { Approval, Decision, Position } from "../lib/types";
import { Badge, Empty, ErrorNote, LiveNumber, ScoreBar, StatusDot, cx, statusTone } from "./ui";

export function WatchList({ selected, onSelect, dense }: { selected?: string; onSelect?: (s: string) => void; dense?: boolean }) {
  const quotes = useLive((s) => s.quotes);
  const dirs = useLive((s) => s.quoteDir);
  const research = useLive((s) => s.research);
  const tech = useLive((s) => s.technical);
  const trading = useLive((s) => s.trading);
  const rows = useMemo(() => {
    const syms = trading?.watchlist ?? Object.keys(quotes);
    const byRow = Object.fromEntries((research?.rows ?? []).map((r) => [r.symbol, r]));
    return syms.map((s) => ({ symbol: s, q: quotes[s], r: byRow[s], t: tech[s] }));
  }, [quotes, research, tech, trading]);
  const navigate = useNavigate();
  return (
    <div className="divide-y divide-white/[0.05]">
      {rows.map(({ symbol, q, r, t }) => (
        <button key={symbol} onClick={() => (onSelect ? onSelect(symbol) : navigate(`/markets/${symbol}`))}
          className={cx("flex w-full items-center gap-3 px-1 py-2 text-left transition hover:bg-white/[0.03]", selected === symbol && "bg-cyan-400/[0.06]")}>
          <div className="w-24 min-w-0">
            <div className="truncate text-sm font-semibold text-slate-100">{symbol}</div>
            {!dense && <div className="truncate text-[11px] text-slate-500">{r?.regime ?? "—"}</div>}
          </div>
          <div className="flex-1">{t && <ScoreBar score={t.score} />}</div>
          <div className="text-right">
            <LiveNumber value={q?.mid} format={price} className={cx("text-sm", dirs[symbol] === 1 ? "text-emerald-300" : dirs[symbol] === -1 ? "text-rose-300" : "text-slate-200")} />
            <div className={cx("num text-[11px]", signColor(r?.change_24h))}>{pct(r?.change_24h)}</div>
          </div>
        </button>
      ))}
      {!rows.length && <Empty title="No market data yet" hint="Prices appear as soon as the market data stream connects." />}
    </div>
  );
}

const LEVEL_TONE: Record<string, string> = { decision: "text-cyan-300", warning: "text-amber-300", error: "text-rose-300", info: "text-slate-400", debug: "text-slate-600" };

export function ActivityFeed({ max = 40, agent, decisionsOnly }: { max?: number; agent?: string; decisionsOnly?: boolean }) {
  const logs = useLive((s) => s.logs);
  const agents = useLive((s) => s.agents);
  const items = logs.filter((l) => (!agent || l.agent === agent) && (!decisionsOnly || l.level !== "info")).slice(0, max);
  return (
    <div className="space-y-1.5">
      <AnimatePresence initial={false}>
        {items.map((l, i) => (
          <motion.div key={`${l.ts}-${l.agent}-${i}`} layout initial={{ opacity: 0, x: -8 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0 }}
            className="flex gap-2.5 rounded-lg px-1.5 py-1 text-xs hover:bg-white/[0.02]">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full" style={{ background: agents[l.agent]?.color ?? "#64748b", boxShadow: `0 0 8px ${agents[l.agent]?.color ?? "#64748b"}` }} />
            <div className="min-w-0 flex-1">
              <div className="flex items-baseline gap-2">
                <Link to={`/agents/${l.agent}`} className="shrink-0 font-semibold text-slate-300 hover:text-cyan-200">{agents[l.agent]?.title.replace(" Agent", "") ?? l.agent}</Link>
                <span className="text-[10px] text-slate-600">{ago(l.ts)}</span>
              </div>
              <div className={cx("break-words leading-snug", LEVEL_TONE[l.level] ?? "text-slate-400")}>{l.message}</div>
            </div>
          </motion.div>
        ))}
      </AnimatePresence>
      {!items.length && <Empty title="Waiting for agent activity" hint="Agents publish their work here in real time." />}
    </div>
  );
}

export function PositionsTable({ positions, compact }: { positions: Position[]; compact?: boolean }) {
  const user = useLive((s) => s.user);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [form, setForm] = useState({ sl: "", tp: "" });
  const canTrade = !!user && user.role !== "viewer";
  const close = async (sym: string) => {
    if (!confirm(`Close the ${sym} position at market?`)) return;
    setBusy(sym); setErr(null);
    try { await post(`/portfolio/positions/${sym}/close`); } catch (e) { setErr(e); } finally { setBusy(null); }
  };
  const startEdit = (p: Position) => {
    setErr(null);
    setEditing(`${p.broker}-${p.symbol}`);
    setForm({ sl: p.stop_loss != null ? String(p.stop_loss) : "", tp: p.take_profit != null ? String(p.take_profit) : "" });
  };
  const saveEdit = async (p: Position) => {
    const sl = Number(form.sl);
    const tp = form.tp.trim() === "" ? null : Number(form.tp);
    if (!(sl > 0) || (tp !== null && !(tp > 0))) {
      setErr(new Error("Enter a positive stop-loss price. Leave the target empty to remove it."));
      return;
    }
    setBusy(p.symbol); setErr(null);
    try {
      const r = await patch<{ stop_loss: number; take_profit: number | null }>(`/portfolio/positions/${p.symbol}/protection`,
        { stop_loss: sl, take_profit: tp });
      useLive.setState((s) => ({ positions: s.positions.map((x) => (x.symbol === p.symbol && x.broker === p.broker
        ? { ...x, stop_loss: r.stop_loss, take_profit: r.take_profit } : x)) }));
      setEditing(null);
    } catch (e) { setErr(e); } finally { setBusy(null); }
  };
  if (!positions.length) return <Empty icon={<ShieldCheck className="h-7 w-7" />} title="No open positions" hint="Agents open paper positions when a strategy signal passes the evidence gate, risk checks and your approval policy." />;
  return (
    <div className="-mx-4 overflow-x-auto scroll-thin">
      <ErrorNote error={err} />
      <table className="table-x">
        <thead><tr><th>Symbol</th><th>Side</th><th className="text-right">Qty</th><th className="text-right">Entry</th><th className="text-right">Mark</th><th className="text-right">P&amp;L</th>{!compact && <th className="text-right">Stop</th>}{!compact && <th className="text-right">Target</th>}{!compact && <th>Strategy</th>}<th /></tr></thead>
        <tbody>
          {positions.map((p) => (
            <Fragment key={`${p.broker}-${p.symbol}`}>
            <tr>
              <td><Link to={`/markets/${p.symbol}`} className="font-semibold text-slate-100 hover:text-cyan-200">{p.symbol}</Link><div className="text-[10px] text-slate-500">{p.broker}</div></td>
              <td><Badge tone={p.side === "long" ? "green" : "red"}>{p.side}</Badge></td>
              <td className="num text-right">{qty(Math.abs(p.qty))}</td>
              <td className="num text-right">{price(p.avg_price)}</td>
              <td className="num text-right"><LiveNumber value={p.market_price} format={price} /></td>
              <td className={cx("num text-right font-semibold", signColor(p.unrealized_pnl))}>{money(p.unrealized_pnl, { sign: true })}<div className="text-[10px] font-normal">{pct(p.pnl_pct)}</div></td>
              {!compact && <td className="num text-right text-rose-300">{price(p.stop_loss)}</td>}
              {!compact && <td className="num text-right text-emerald-300">{price(p.take_profit)}</td>}
              {!compact && <td className="text-xs text-slate-400">{p.strategy ?? "—"}</td>}
              <td className="whitespace-nowrap text-right">{canTrade && <>
                {!compact && <button className="btn-ghost mr-1 px-2 py-1 text-xs" aria-label={`Edit stop and target for ${p.symbol}`}
                  disabled={busy === p.symbol} onClick={() => (editing === `${p.broker}-${p.symbol}` ? setEditing(null) : startEdit(p))}>
                  <Pencil className="h-3.5 w-3.5" /></button>}
                <button className="btn-ghost px-2 py-1 text-xs" disabled={busy === p.symbol} onClick={() => close(p.symbol)}>Close</button>
              </>}</td>
            </tr>
            {editing === `${p.broker}-${p.symbol}` && (
              <tr className="bg-white/[0.02]">
                <td colSpan={10}>
                  <form className="flex flex-wrap items-end gap-3 py-1" onSubmit={(e) => { e.preventDefault(); void saveEdit(p); }}>
                    <label className="text-xs text-slate-400">Stop-loss
                      <input className="input mt-1 w-32 py-1.5" inputMode="decimal" aria-label="Stop-loss price" value={form.sl}
                        onChange={(e) => setForm({ ...form, sl: e.target.value })} /></label>
                    <label className="text-xs text-slate-400">Target <span className="text-slate-600">(empty = none)</span>
                      <input className="input mt-1 w-32 py-1.5" inputMode="decimal" aria-label="Take-profit price" value={form.tp}
                        onChange={(e) => setForm({ ...form, tp: e.target.value })} /></label>
                    <button type="submit" className="btn-primary py-1.5 text-xs" disabled={busy === p.symbol}>Save</button>
                    <button type="button" className="btn-ghost py-1.5 text-xs" onClick={() => setEditing(null)}>Cancel</button>
                    <span className="text-[11px] text-slate-500">Mark {price(p.market_price)}. The stop can be moved, not removed. Checked against the live price and audited.</span>
                  </form>
                </td>
              </tr>
            )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ApprovalCard({ a, onDone }: { a: Approval; onDone?: () => void }) {
  const user = useLive((s) => s.user);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [result, setResult] = useState<string | null>(null);
  const d = a.decision;
  const decide = async (verdict: "approve" | "reject") => {
    setBusy(true); setErr(null);
    try {
      const r = await post<{ result: { ok: boolean; message: string } }>(`/approvals/${a.id}/${verdict}`, {});
      setResult(verdict === "reject" ? "Rejected" : r.result.ok ? "Executed" : `Not executed: ${r.result.message}`);
      onDone?.();
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const pending = a.status === "pending";
  const side = d?.action === "buy" ? "green" : d?.action === "sell" ? "red" : "amber";
  return (
    <motion.div layout className={cx("rounded-2xl border p-4", pending ? "border-amber-400/30 bg-amber-400/[0.04]" : "border-white/[0.07] bg-white/[0.02]")}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={side}>{d?.action?.toUpperCase()}</Badge>
        <span className="text-base font-semibold text-slate-100">{d?.symbol}</span>
        <Badge tone={statusTone(a.status)}>{a.status}</Badge>
        <span className="ml-auto flex items-center gap-1 text-xs text-slate-500"><Clock className="h-3.5 w-3.5" />{pending ? `expires in ${until(a.expires_at)}` : ago(a.decided_at ?? a.created_at)}</span>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
        <div><div className="text-slate-500">Quantity</div><div className="num text-slate-200">{qty(d?.quantity)}</div></div>
        <div><div className="text-slate-500">Entry ≈</div><div className="num text-slate-200">{price(d?.entry_price)}</div></div>
        <div><div className="text-slate-500">Stop / target</div><div className="num"><span className="text-rose-300">{price(d?.stop_loss)}</span> / <span className="text-emerald-300">{price(d?.take_profit)}</span></div></div>
        <div><div className="text-slate-500">Risk · confidence</div><div className="num text-slate-200">{money(d?.risk_amount)} · {(d?.confidence ?? 0).toFixed(2)}</div></div>
      </div>
      {d?.rationale && <details className="mt-3 text-xs text-slate-400"><summary className="cursor-pointer text-slate-300">Why? (agent rationale)</summary><pre className="mt-2 whitespace-pre-wrap font-sans leading-relaxed">{d.rationale}</pre></details>}
      <ErrorNote error={err} />
      {result && <div className="mt-2 text-sm text-cyan-200">{result}</div>}
      {pending && user?.role !== "viewer" && !result && (
        <div className="mt-3 flex gap-2">
          <button className="btn-success flex-1" disabled={busy} onClick={() => decide("approve")}><Check className="h-4 w-4" /> Approve</button>
          <button className="btn-ghost flex-1" disabled={busy} onClick={() => decide("reject")}><X className="h-4 w-4" /> Reject</button>
        </div>
      )}
      <div className="mt-2 text-right"><Link to={`/decisions/${a.decision_id}`} className="text-[11px] text-slate-500 hover:text-cyan-200">decision #{a.decision_id} →</Link></div>
    </motion.div>
  );
}

export function PendingApprovals({ limit }: { limit?: number }) {
  const version = useLive((s) => s.approvalsVersion);
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({ queryKey: ["approvals", "pending", version], queryFn: () => get<{ approvals: Approval[] }>("/approvals?status=pending") });
  const items = (data?.approvals ?? []).slice(0, limit ?? 50);
  if (isLoading) return <div className="skeleton h-24 rounded-xl" />;
  if (!items.length) return <Empty icon={<ShieldCheck className="h-7 w-7" />} title="Nothing awaiting approval" hint="Trades that need your sign-off appear here and on your phone." />;
  return <div className="space-y-3">{items.map((a) => <ApprovalCard key={a.id} a={a} onDone={() => qc.invalidateQueries({ queryKey: ["approvals"] })} />)}</div>;
}

export function DecisionRows({ decisions, showSymbol = true }: { decisions: Decision[]; showSymbol?: boolean }) {
  if (!decisions.length) return <Empty title="No decisions yet" hint="The Orchestrator evaluates candidates every time a new bar closes." />;
  return (
    <div className="divide-y divide-white/[0.05]">
      {decisions.map((d) => (
        <Link key={d.id} to={`/decisions/${d.id}`} className="flex items-center gap-3 px-1 py-2 text-sm hover:bg-white/[0.03]">
          <StatusDot status={d.status} />
          <span className={cx("w-12 font-semibold", d.action === "buy" ? "text-emerald-300" : d.action === "sell" ? "text-rose-300" : d.action === "close" ? "text-amber-300" : "text-slate-500")}>{d.action.toUpperCase()}</span>
          {showSymbol && <span className="w-24 font-medium text-slate-200">{d.symbol}</span>}
          <span className="flex-1 truncate text-xs text-slate-500">{d.strategy ?? ""}</span>
          <Badge tone={statusTone(d.status)}>{d.status.replace(/_/g, " ")}</Badge>
          <span className="hidden w-16 text-right text-[11px] text-slate-500 sm:block">{ago(d.ts)}</span>
        </Link>
      ))}
    </div>
  );
}

export function SessionGrid() {
  const clock = useLive((s) => s.clock);
  if (!clock) return <div className="skeleton h-24 rounded-xl" />;
  const names: Record<string, string> = { crypto: "Crypto", fx: "Forex", metal: "Metals", nyse: "NYSE" };
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2">
        {Object.entries(clock.sessions).map(([k, s]) => (
          <div key={k} className={cx("rounded-xl border p-2.5", s.is_open ? "border-emerald-400/20 bg-emerald-400/[0.05]" : "border-white/[0.06] bg-white/[0.02]")}>
            <div className="flex items-center justify-between text-xs"><span className="font-semibold text-slate-200">{names[k]}</span><StatusDot status={s.is_open ? "running" : "hold"} /></div>
            <div className="mt-1 truncate text-[11px] text-slate-500" title={s.reason}>{s.reason}</div>
            <div className="num mt-0.5 text-[11px] text-slate-400">{s.is_open ? (s.closes_at ? `closes in ${until(s.closes_at)}` : "always open") : s.opens_at ? `opens in ${until(s.opens_at)}` : ""}</div>
          </div>
        ))}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {clock.fx_sessions.map((f) => (
          <span key={f.name} className={cx("chip", f.active ? "border-cyan-400/30 bg-cyan-400/10 text-cyan-200" : "border-white/10 text-slate-500")}>{f.name} {f.local_time}</span>
        ))}
      </div>
    </div>
  );
}

export function UpcomingEvents({ max = 5 }: { max?: number }) {
  const clock = useLive((s) => s.clock);
  const evs = (clock?.next_events ?? []).slice(0, max);
  if (!evs.length) return <div className="text-xs text-slate-500">No medium/high-impact events on this week's calendar.</div>;
  return (
    <div className="space-y-1.5">
      {evs.map((e, i) => (
        <div key={i} className="flex items-center gap-2 text-xs">
          <Badge tone={e.impact === "High" ? "red" : "amber"}>{e.currency}</Badge>
          <span className="flex-1 truncate text-slate-300" title={e.title}>{e.title}</span>
          <span className="num text-slate-500">{dt(e.time)}</span>
        </div>
      ))}
    </div>
  );
}

export function FearGreedGauge() {
  const mood = useLive((s) => s.mood);
  const fg = mood?.fear_greed;
  const v = fg?.value ?? 50;
  const angle = -90 + (v / 100) * 180;
  const color = v <= 25 ? "#fb7185" : v <= 45 ? "#fb923c" : v <= 55 ? "#facc15" : v <= 75 ? "#a3e635" : "#34d399";
  return (
    <div className="flex items-center gap-4">
      <svg viewBox="0 0 120 70" className="w-32">
        <defs><linearGradient id="fg" x1="0" x2="1"><stop offset="0%" stopColor="#fb7185" /><stop offset="50%" stopColor="#facc15" /><stop offset="100%" stopColor="#34d399" /></linearGradient></defs>
        <path d="M10 62 A50 50 0 0 1 110 62" fill="none" stroke="url(#fg)" strokeWidth="8" strokeLinecap="round" opacity="0.85" />
        <motion.line x1="60" y1="62" x2="60" y2="20" stroke={color} strokeWidth="3" strokeLinecap="round" style={{ originX: "60px", originY: "62px" }}
          initial={{ rotate: -90 }} animate={{ rotate: angle }} transition={{ type: "spring", stiffness: 60, damping: 12 }} />
        <circle cx="60" cy="62" r="4" fill={color} />
      </svg>
      <div>
        <div className="num text-2xl font-semibold" style={{ color }}>{fg ? fg.value : "—"}</div>
        <div className="text-xs text-slate-400">{fg?.label ?? "Fear & Greed unavailable"}</div>
        {mood?.breadth !== null && mood?.breadth !== undefined && <div className="mt-1 text-[11px] text-slate-500">Breadth {(mood.breadth * 100).toFixed(0)}% above EMA50</div>}
      </div>
    </div>
  );
}

export function CancelOrderButton({ id, onDone }: { id: number; onDone?: () => void }) {
  const [busy, setBusy] = useState(false);
  return (
    <button className="text-slate-500 hover:text-rose-300" disabled={busy} title="Cancel order"
      onClick={async () => { setBusy(true); try { await del(`/orders/${id}`); onDone?.(); } finally { setBusy(false); } }}>
      <XCircle className="h-4 w-4" />
    </button>
  );
}
