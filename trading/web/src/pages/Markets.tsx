import { useQuery } from "@tanstack/react-query";
import { CandlestickChart, Info, RefreshCw } from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { PriceChart } from "../components/charts";
import { PageHeader } from "../components/Layout";
import { Badge, ErrorNote, Field, LiveNumber, Panel, ScoreBar, Spinner, Tabs, cx } from "../components/ui";
import { DecisionRows, WatchList } from "../components/widgets";
import { get, post } from "../lib/api";
import { ago, money, num, pct, price, signColor } from "../lib/format";
import { useLive } from "../lib/store";
import type { Decision, Instrument, NewsItem, TradeRow } from "../lib/types";

const TFS = ["5m", "15m", "1h", "6h", "1d"];

function ReportCard({ title, r }: { title: string; r: any }) {
  if (!r) return null;
  if (r.error) return <div className="rounded-xl border border-white/[0.06] p-3 text-xs text-rose-300">{title}: {r.error}</div>;
  return (
    <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
      <div className="flex items-center justify-between"><span className="text-xs font-semibold uppercase tracking-wider text-slate-400">{title}</span>
        <span className={cx("num text-sm font-semibold", signColor(r.score))}>{(r.score ?? 0) >= 0 ? "+" : ""}{(r.score ?? 0).toFixed(2)}</span></div>
      <ScoreBar score={r.score} className="mt-2" />
      <div className="mt-2 text-xs leading-relaxed text-slate-300">{r.summary}</div>
      <div className="mt-1 text-[10px] text-slate-500">confidence {(r.confidence ?? 0).toFixed(2)}</div>
      {r.factors && (
        <div className="mt-2 space-y-0.5">
          {r.factors.map((f: any, i: number) => (
            <div key={i} className="flex justify-between gap-2 text-[11px]"><span className="truncate text-slate-400">{f.factor}</span><span className="num shrink-0 text-slate-300">{String(f.value)} <span className={signColor(f.contribution)}>({f.contribution >= 0 ? "+" : ""}{f.contribution})</span></span></div>
          ))}
        </div>
      )}
      {r.headlines?.length > 0 && (
        <ul className="mt-2 space-y-1">{r.headlines.slice(0, 3).map((h: any, i: number) => <li key={i} className="truncate text-[11px] text-slate-400"><a href={h.url} target="_blank" rel="noreferrer" className="hover:text-cyan-200">{h.title}</a></li>)}</ul>
      )}
    </div>
  );
}

function OrderTicket({ symbol, inst }: { symbol: string; inst?: Instrument }) {
  const q = useLive((s) => s.quotes[symbol]);
  const user = useLive((s) => s.user);
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [type, setType] = useState<"market" | "limit" | "stop">("market");
  const [amount, setAmount] = useState("");
  const [limit, setLimit] = useState("");
  const [sl, setSl] = useState("");
  const [tp, setTp] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [ok, setOk] = useState<string | null>(null);
  const ref = type === "market" ? q?.mid : Number(limit) || undefined;
  const qtyVal = Number(amount) || 0;
  const risk = ref && sl ? Math.abs(ref - Number(sl)) * qtyVal : null;
  if (user?.role === "viewer") return <div className="text-sm text-slate-500">Viewers cannot place orders.</div>;
  const submit = async () => {
    setBusy(true); setErr(null); setOk(null);
    try {
      const r = await post<any>("/orders", { symbol, side, qty: qtyVal, type, limit_price: type === "limit" ? Number(limit) : null, stop_price: type === "stop" ? Number(limit) : null, stop_loss: sl ? Number(sl) : null, take_profit: tp ? Number(tp) : null });
      setOk(r.message || `Order ${r.status}`);
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2">
        {(["buy", "sell"] as const).map((s) => (
          <button key={s} onClick={() => setSide(s)} className={cx("btn", side === s ? (s === "buy" ? "bg-emerald-500/90 text-ink-950" : "bg-rose-500/90 text-white") : "btn-ghost")}>{s === "buy" ? "Buy / long" : "Sell / short"}</button>
        ))}
      </div>
      <Tabs tabs={[{ id: "market", label: "Market" }, { id: "limit", label: "Limit" }, { id: "stop", label: "Stop" }]} value={type} onChange={setType} />
      <div className="grid grid-cols-2 gap-2">
        <Field label={`Quantity (${inst?.base ?? "units"})`} hint={inst ? `step ${inst.size_increment}` : undefined}><input className="input num" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} placeholder="0.00" /></Field>
        {type !== "market" ? <Field label={type === "limit" ? "Limit price" : "Stop trigger"}><input className="input num" inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} /></Field>
          : <Field label="Live price"><div className="input num flex items-center">{price(q?.mid)}</div></Field>}
        <Field label="Stop-loss (required to open)"><input className="input num" inputMode="decimal" value={sl} onChange={(e) => setSl(e.target.value)} /></Field>
        <Field label="Take-profit"><input className="input num" inputMode="decimal" value={tp} onChange={(e) => setTp(e.target.value)} /></Field>
      </div>
      <div className="flex justify-between text-xs text-slate-400"><span>Notional ≈ {money(ref ? ref * qtyVal : null)}</span><span>Risk to stop ≈ {money(risk)}</span></div>
      <ErrorNote error={err} />
      {ok && <div className="rounded-xl border border-emerald-400/30 bg-emerald-400/10 px-3 py-2 text-sm text-emerald-200">{ok}</div>}
      <button className={side === "buy" ? "btn-success w-full" : "btn-danger w-full"} disabled={busy || !qtyVal} onClick={submit}>{busy && <Spinner />} Place paper {side} order</button>
      <p className="text-[11px] text-slate-500"><Info className="mr-1 inline h-3 w-3" />Orders that open or add to a position pass the same risk engine as the agents. Execution is simulated against live prices (or your broker sandbox).</p>
    </div>
  );
}

export default function Markets() {
  const { symbol: param } = useParams();
  const navigate = useNavigate();
  const trading = useLive((s) => s.trading);
  const symbol = param ?? trading?.watchlist?.[0] ?? "BTC-USD";
  const [tf, setTf] = useState(trading?.timeframe ?? "1h");
  const q = useLive((s) => s.quotes[symbol]);
  const research = useLive((s) => s.research?.rows.find((r) => r.symbol === symbol));
  const tech = useLive((s) => s.technical[symbol]);
  const { data: insts } = useQuery({ queryKey: ["instruments"], queryFn: () => get<{ instruments: Instrument[] }>("/market/instruments"), staleTime: 60_000 });
  const inst = insts?.instruments.find((i) => i.symbol === symbol);
  const analysis = useQuery({ queryKey: ["analysis", symbol], queryFn: () => get<any>(`/market/analysis/${symbol}`), staleTime: 60_000 });
  const { data: trades } = useQuery({ queryKey: ["trades", symbol], queryFn: () => get<{ trades: TradeRow[] }>(`/trades?symbol=${symbol}&limit=200`) });
  const { data: decisions } = useQuery({ queryKey: ["decisions", symbol], queryFn: () => get<{ decisions: Decision[] }>(`/decisions?symbol=${symbol}&limit=10`) });
  const { data: news } = useQuery({ queryKey: ["news", symbol], queryFn: () => get<{ items: NewsItem[] }>(`/news?symbol=${symbol}&hours=72&limit=8`) });
  const [tab, setTab] = useState<"analysis" | "order" | "news">("analysis");
  const markers = useMemo(() => (trades?.trades ?? []).flatMap((t) => [
    { time: Math.floor(new Date(t.entry_time).getTime() / 1000) as any, position: t.direction > 0 ? "belowBar" : "aboveBar", color: t.direction > 0 ? "#34d399" : "#fb7185", shape: t.direction > 0 ? "arrowUp" : "arrowDown", text: t.direction > 0 ? "L" : "S" },
    { time: Math.floor(new Date(t.exit_time).getTime() / 1000) as any, position: t.direction > 0 ? "aboveBar" : "belowBar", color: t.pnl >= 0 ? "#22d3ee" : "#f59e0b", shape: "circle", text: `${t.pnl >= 0 ? "+" : ""}${t.pnl.toFixed(0)}` },
  ] as any[]), [trades]);

  return (
    <div className="space-y-4">
      <PageHeader title={inst?.name ?? symbol} icon={<CandlestickChart className="h-6 w-6 text-cyan-300" />}
        subtitle={<>{symbol} · {inst?.asset_class ?? ""} · priced by {inst?.provider ?? "—"}{inst?.note ? ` · ${inst.note}` : ""}</>}
        actions={<div className="text-right"><LiveNumber value={q?.mid} format={price} className="text-2xl font-semibold text-slate-50" /><div className={cx("num text-xs", signColor(research?.change_24h))}>{pct(research?.change_24h)} 24h · {pct(research?.change_7d)} 7d</div></div>} />
      <div className="grid gap-4 xl:grid-cols-4">
        <Panel title="Instruments" className="order-2 xl:order-1" bodyClass="px-3 pb-2 pt-1 max-h-[640px] overflow-y-auto scroll-thin">
          <WatchList selected={symbol} onSelect={(s) => navigate(`/markets/${s}`)} dense />
        </Panel>
        <div className="order-1 space-y-4 xl:order-2 xl:col-span-3">
          <Panel bodyClass="p-2 sm:p-3" title={`${symbol} · ${tf}`} action={<div className="flex gap-1">{TFS.map((t) => <button key={t} onClick={() => setTf(t)} className={cx("chip", t === tf ? "border-cyan-400/40 bg-cyan-400/15 text-cyan-200" : "border-white/10 text-slate-400")}>{t}</button>)}</div>}>
            <PriceChart symbol={symbol} timeframe={tf} height={420} markers={markers} />
            <div className="mt-2 grid grid-cols-2 gap-3 px-2 text-xs sm:grid-cols-6">
              <div><div className="text-slate-500">Bid / Ask</div><div className="num text-slate-200">{price(q?.bid)} / {price(q?.ask)}</div></div>
              <div><div className="text-slate-500">Regime</div><div className="text-slate-200">{research?.regime ?? "—"}</div></div>
              <div><div className="text-slate-500">ATR %</div><div className="num text-slate-200">{num(research?.atr_pct)}%</div></div>
              <div><div className="text-slate-500">ADX</div><div className="num text-slate-200">{num(research?.adx, 1)}</div></div>
              <div><div className="text-slate-500">Volume vs 7d</div><div className="num text-slate-200">{research?.volume_ratio ? `${research.volume_ratio.toFixed(2)}×` : "—"}</div></div>
              <div><div className="text-slate-500">Technical</div><div className={cx("num", signColor(tech?.score))}>{tech ? `${tech.stance} ${tech.score >= 0 ? "+" : ""}${tech.score.toFixed(2)}` : "—"}</div></div>
            </div>
          </Panel>
          <div className="grid gap-4 lg:grid-cols-5">
            <Panel className="lg:col-span-3" title="Intelligence" action={<div className="flex items-center gap-2"><Tabs tabs={[{ id: "analysis", label: "Analysis" }, { id: "order", label: "Order" }, { id: "news", label: "News" }]} value={tab} onChange={setTab} /></div>}>
              {tab === "analysis" && (
                <div>
                  <div className="mb-2 flex items-center justify-between text-xs text-slate-500"><span>Fresh reports from four agents</span>
                    <button onClick={() => analysis.refetch()} className="flex items-center gap-1 hover:text-cyan-200"><RefreshCw className={cx("h-3.5 w-3.5", analysis.isFetching && "animate-spin")} /> refresh</button></div>
                  {analysis.isLoading ? <div className="skeleton h-40 rounded-xl" /> : analysis.error ? <ErrorNote error={analysis.error} /> : (
                    <div className="grid gap-3 sm:grid-cols-2">
                      <ReportCard title="Technical" r={analysis.data?.technical} />
                      <ReportCard title="Fundamental" r={analysis.data?.fundamental} />
                      <ReportCard title="News" r={analysis.data?.news} />
                      <ReportCard title="Sentiment" r={analysis.data?.sentiment} />
                    </div>
                  )}
                  {tech?.levels && (
                    <div className="mt-3 grid grid-cols-2 gap-3 text-xs">
                      <div><div className="mb-1 text-slate-500">Resistance</div>{(tech.levels.resistance ?? []).map((l: any, i: number) => <div key={i} className="num text-rose-300">{price(l.price)} <span className="text-slate-600">×{l.touches}</span></div>)}</div>
                      <div><div className="mb-1 text-slate-500">Support</div>{(tech.levels.support ?? []).map((l: any, i: number) => <div key={i} className="num text-emerald-300">{price(l.price)} <span className="text-slate-600">×{l.touches}</span></div>)}</div>
                    </div>
                  )}
                </div>
              )}
              {tab === "order" && <OrderTicket symbol={symbol} inst={inst} />}
              {tab === "news" && (
                <div className="space-y-2">{(news?.items ?? []).map((n) => (
                  <a key={n.id} href={n.url} target="_blank" rel="noreferrer" className="block rounded-lg p-2 hover:bg-white/[0.03]">
                    <div className="text-sm text-slate-200">{n.title}</div>
                    <div className="mt-0.5 flex gap-2 text-[11px] text-slate-500"><span>{n.source}</span><span>{ago(n.published_at)}</span><span className={signColor(n.sentiment)}>tone {n.sentiment.toFixed(2)}</span></div>
                  </a>))}
                  {!news?.items?.length && <div className="text-sm text-slate-500">No recent stories for {symbol}.</div>}
                </div>
              )}
            </Panel>
            <Panel className="lg:col-span-2" title="Decisions on this market"><DecisionRows decisions={decisions?.decisions ?? []} showSymbol={false} /></Panel>
          </div>
        </div>
      </div>
      {inst && <div className="flex flex-wrap gap-2 text-[11px] text-slate-500"><Badge>{inst.calendar} calendar</Badge><Badge>tick {inst.price_increment}</Badge><Badge>min notional {inst.min_notional}</Badge><Badge>{inst.allow_short ? "shortable" : "long-only (configurable)"}</Badge></div>}
    </div>
  );
}
