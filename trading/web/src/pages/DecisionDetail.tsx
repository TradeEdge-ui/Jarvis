import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, CircleDashed, FileSearch, XCircle } from "lucide-react";
import { useParams } from "react-router-dom";
import { Crumb, PageHeader } from "../components/Layout";
import { Badge, ErrorNote, Panel, ScoreBar, Stat, cx, statusTone } from "../components/ui";
import { get } from "../lib/api";
import { dt, money, pct, price, qty, signColor } from "../lib/format";

const STAGES = [
  { key: "reports", label: "Analysts" }, { key: "signal", label: "Strategy" }, { key: "allocation", label: "Capital" },
  { key: "risk", label: "Risk" }, { key: "verification", label: "Math" }, { key: "route", label: "Route" }, { key: "order", label: "Execution" },
];

export default function DecisionDetail() {
  const { id } = useParams();
  const { data: d, error, isLoading } = useQuery({ queryKey: ["decision", id], queryFn: () => get<any>(`/decisions/${id}`), refetchInterval: 15_000 });
  if (isLoading) return <div className="skeleton h-80 rounded-2xl" />;
  if (error || !d) return <ErrorNote error={error} />;
  const reached = (k: string) => {
    if (k === "reports") return Object.keys(d.reports ?? {}).length > 0;
    if (k === "signal") return !!d.signal?.action;
    if (k === "allocation") return !!d.allocation?.method;
    if (k === "risk") return d.risk?.approved !== undefined;
    if (k === "verification") return d.verification?.ok !== undefined;
    if (k === "route") return !["hold", "rejected_capital", "rejected_risk", "rejected_verification", "evaluating"].includes(d.status);
    if (k === "order") return !!d.order;
    return false;
  };
  const failed = (k: string) => (k === "risk" && d.risk?.approved === false) || (k === "verification" && d.verification?.ok === false) || (k === "allocation" && d.status === "rejected_capital");
  return (
    <div className="space-y-4">
      <Crumb to="/history" label="History" />
      <PageHeader title={`Decision #${d.id}: ${d.action.toUpperCase()} ${d.symbol}`} icon={<FileSearch className="h-6 w-6 text-cyan-300" />}
        subtitle={<>{dt(d.ts)} · {d.timeframe} · mode {d.mode} · cycle {d.cycle_id}</>} actions={<Badge tone={statusTone(d.status)} className="text-sm">{d.status.replace(/_/g, " ")}</Badge>} />
      <Panel bodyClass="p-3">
        <div className="flex items-center gap-1 overflow-x-auto scroll-thin">
          {STAGES.map((s, i) => {
            const ok = reached(s.key), bad = failed(s.key);
            return (
              <div key={s.key} className="flex items-center gap-1">
                <div className={cx("flex items-center gap-1.5 rounded-xl border px-3 py-2 text-xs", bad ? "border-rose-400/40 bg-rose-500/10 text-rose-200" : ok ? "border-emerald-400/30 bg-emerald-400/[0.07] text-emerald-200" : "border-white/[0.07] text-slate-500")}>
                  {bad ? <XCircle className="h-4 w-4" /> : ok ? <CheckCircle2 className="h-4 w-4" /> : <CircleDashed className="h-4 w-4" />}{s.label}
                </div>
                {i < STAGES.length - 1 && <div className="h-px w-4 bg-white/10" />}
              </div>
            );
          })}
        </div>
      </Panel>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Panel bodyClass="p-3"><Stat label="Confidence" value={d.confidence.toFixed(2)} /></Panel>
        <Panel bodyClass="p-3"><Stat label="Composite" tone={signColor(d.score)} value={d.score.toFixed(2)} /></Panel>
        <Panel bodyClass="p-3"><Stat label="Entry" value={price(d.entry_price)} /></Panel>
        <Panel bodyClass="p-3"><Stat label="Stop / Target" value={<span className="text-base"><span className="text-rose-300">{price(d.stop_loss)}</span> / <span className="text-emerald-300">{price(d.take_profit)}</span></span>} /></Panel>
        <Panel bodyClass="p-3"><Stat label="Quantity" value={qty(d.quantity)} sub={money(d.notional)} /></Panel>
        <Panel bodyClass="p-3"><Stat label="Risk" value={money(d.risk_amount)} sub={d.allocation?.risk_pct ? pct(d.allocation.risk_pct, 3, false) + " of equity" : undefined} /></Panel>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Rationale">
          {d.narrative && <p className="mb-3 rounded-xl border border-violet-400/20 bg-violet-400/[0.05] p-3 text-sm leading-relaxed text-slate-200">{d.narrative} <Badge tone="violet">Claude</Badge></p>}
          <pre className="whitespace-pre-wrap font-sans text-sm leading-relaxed text-slate-300">{d.rationale}</pre>
          {d.signal?.reasons?.length > 0 && <div className="mt-3"><div className="panel-title mb-1">Strategy reasoning</div><ul className="list-disc space-y-1 pl-5 text-xs text-slate-400">{d.signal.reasons.map((r: string, i: number) => <li key={i}>{r}</li>)}</ul></div>}
        </Panel>
        <Panel title="Analyst reports">
          <div className="space-y-3">
            {Object.entries(d.reports ?? {}).map(([k, r]: [string, any]) => (
              <div key={k}>
                <div className="flex items-center justify-between text-xs"><span className="font-semibold uppercase tracking-wider text-slate-400">{k}</span><span className={cx("num", signColor(r.score))}>{(r.score ?? 0).toFixed(2)} · conf {(r.confidence ?? 0).toFixed(2)}</span></div>
                <ScoreBar score={r.score} className="my-1.5" />
                <div className="text-xs text-slate-300">{r.summary}</div>
              </div>
            ))}
          </div>
        </Panel>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title={`Risk checks ${d.risk?.approved === undefined ? "" : d.risk.approved ? "· approved" : "· rejected"}`}>
          {d.risk?.checks ? (
            <div className="space-y-1.5">{d.risk.checks.map((c: any) => (
              <div key={c.name} className="flex items-start gap-2 text-xs">
                {c.passed ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" /> : <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-400" />}
                <span className="w-40 shrink-0 font-medium text-slate-300">{c.name.replace(/_/g, " ")}</span><span className="text-slate-400">{c.detail}</span>
              </div>))}</div>
          ) : <div className="text-sm text-slate-500">This decision did not reach the risk stage.</div>}
        </Panel>
        <Panel title="Independent verification (Math agent)">
          {d.verification?.checks ? (
            <div className="space-y-1.5">{d.verification.checks.map((c: any) => (
              <div key={c.name} className="flex items-start gap-2 text-xs">
                {c.passed ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" /> : <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-400" />}
                <span className="w-32 shrink-0 font-medium text-slate-300">{c.name.replace(/_/g, " ")}</span><span className="text-slate-400">{c.detail}</span>
              </div>))}</div>
          ) : <div className="text-sm text-slate-500">Not verified (did not reach this stage).</div>}
          {d.allocation?.notes && <div className="mt-3 border-t border-white/[0.05] pt-2 text-[11px] text-slate-500">{d.allocation.notes.join(" · ")}{d.allocation.capped_by?.length ? ` · capped by ${d.allocation.capped_by.join(", ")}` : ""}</div>}
        </Panel>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Agent trail (this cycle)" bodyClass="max-h-96 overflow-y-auto p-4 scroll-thin">
          <div className="space-y-1">{(d.trail ?? []).map((t: any, i: number) => <div key={i} className="flex gap-2 text-xs"><span className="num shrink-0 text-slate-600">{dt(t.ts, false)}</span><span className="w-24 shrink-0 font-semibold text-slate-300">{t.agent}</span><span className="text-slate-400">{t.message}</span></div>)}</div>
        </Panel>
        <Panel title={`Inter-agent messages (${d.messages?.length ?? 0})`} bodyClass="max-h-96 overflow-y-auto p-4 scroll-thin">
          <div className="space-y-1">{(d.messages ?? []).map((m: any, i: number) => <div key={i} className="flex gap-2 text-xs"><span className="num shrink-0 text-slate-600">{dt(m.ts, false)}</span><Badge tone={m.kind === "request" ? "cyan" : m.kind === "reply" ? "violet" : "green"}>{m.kind}</Badge><span className="text-slate-300">{m.sender} → {m.recipient ?? "all"}</span><span className="text-slate-500">{m.topic}</span></div>)}</div>
        </Panel>
      </div>
      {d.order && (
        <Panel title="Order">
          <div className="grid grid-cols-2 gap-3 text-sm md:grid-cols-6">
            <Stat label="Venue" value={d.order.broker} /><Stat label="Status" value={d.order.status} /><Stat label="Side" value={d.order.side} />
            <Stat label="Filled" value={qty(d.order.filled_qty)} /><Stat label="Avg price" value={price(d.order.avg_fill_price)} /><Stat label="Fees" value={money(d.order.fees)} />
          </div>
        </Panel>
      )}
    </div>
  );
}
