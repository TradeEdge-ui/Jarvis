import { useQuery } from "@tanstack/react-query";
import { Activity, CheckCircle2, Fingerprint, ShieldAlert, XCircle } from "lucide-react";
import { useState } from "react";
import { PageHeader } from "../components/Layout";
import { Badge, Empty, ErrorNote, Panel, Stat, StatusDot, Tabs, cx } from "../components/ui";
import { get } from "../lib/api";
import { ago, dt, duration } from "../lib/format";
import { useLive } from "../lib/store";

export default function SystemPage() {
  const health = useLive((s) => s.health);
  const user = useLive((s) => s.user);
  const [tab, setTab] = useState<"health" | "audit">("health");
  const status = useQuery({ queryKey: ["status"], queryFn: () => get<any>("/system/status"), refetchInterval: 15_000 });
  const audit = useQuery({ queryKey: ["audit"], queryFn: () => get<{ entries: any[]; total: number }>("/audit?limit=200"), enabled: tab === "audit" && user?.role === "admin" });
  const [verify, setVerify] = useState<any>(null);
  const [verr, setVerr] = useState<unknown>(null);
  const runVerify = async () => { setVerr(null); try { setVerify(await get("/audit/verify")); } catch (e) { setVerr(e); } };
  const integ = status.data?.integrations ?? {};
  return (
    <div className="space-y-4">
      <PageHeader title="System" icon={<Activity className="h-6 w-6 text-cyan-300" />} subtitle={`Version ${status.data?.version ?? "…"} · ${status.data?.env ?? ""} · up ${duration(status.data?.uptime_s)}`}
        actions={<Tabs tabs={[{ id: "health", label: "Health" }, ...(user?.role === "admin" ? [{ id: "audit" as const, label: "Audit log" }] : [])]} value={tab} onChange={setTab} />} />
      {(status.data?.config_warnings ?? []).map((w: string) => <div key={w} className="rounded-xl border border-rose-400/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-200"><ShieldAlert className="mr-1 inline h-4 w-4" />{w}</div>)}
      {tab === "health" && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-8">
            <Panel bodyClass="p-3"><Stat label="Status" tone={health?.status === "ok" ? "text-emerald-300" : health?.status === "critical" ? "text-rose-300" : "text-amber-300"} value={health?.status ?? "…"} /></Panel>
            <Panel bodyClass="p-3"><Stat label="DB latency" value={health?.db_latency_ms !== undefined && health?.db_latency_ms !== null ? `${health.db_latency_ms} ms` : "—"} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Loop lag" value={health ? `${health.event_loop_lag_ms} ms` : "—"} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Memory" value={health ? `${health.rss_mb} MB` : "—"} sub={health ? `CPU ${health.cpu_pct}%` : ""} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Disk free" value={health?.disk_free_pct !== null && health?.disk_free_pct !== undefined ? `${health.disk_free_pct}%` : "—"} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Bus" value={health?.bus?.requests ?? 0} sub={`${health?.bus?.timeouts ?? 0} timeouts · ${health?.bus?.dropped ?? 0} dropped`} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Records" value={health?.recorder?.written ?? 0} sub={`${health?.recorder?.dropped ?? 0} dropped`} /></Panel>
            <Panel bodyClass="p-3"><Stat label="Devices" value={health?.ws_clients ?? 0} sub="live connections" /></Panel>
          </div>
          <div className="grid gap-4 lg:grid-cols-3">
            <Panel title="Issues">
              {!health?.issues?.length ? <div className="flex items-center gap-2 text-sm text-emerald-300"><CheckCircle2 className="h-4 w-4" /> All systems nominal</div> : (
                <div className="space-y-2">{health.issues.map((i, k) => <div key={k} className="flex gap-2 text-xs"><StatusDot status={i.severity === "critical" ? "error" : "degraded"} /><span className="font-semibold text-slate-200">{i.component}</span><span className="text-slate-400">{i.message}</span></div>)}</div>
              )}
            </Panel>
            <Panel title="Market data feeds">
              <div className="space-y-2">{Object.entries(health?.feeds ?? {}).map(([k, f]) => (
                <div key={k} className="flex items-center justify-between text-sm"><span className="capitalize text-slate-200">{k}</span><span className="flex items-center gap-2"><Badge tone={f.mode === "streaming" ? "green" : f.mode === "idle" ? "slate" : "amber"} dot>{f.mode}</Badge><span className="text-[11px] text-slate-500">{f.reconnects} reconnects</span></span></div>
              ))}</div>
              {health?.stale_quotes?.length ? <div className="mt-2 text-xs text-amber-300">Stale: {health.stale_quotes.join(", ")}</div> : null}
            </Panel>
            <Panel title="Integrations">
              <div className="space-y-2 text-sm">
                {[["OANDA practice", integ.oanda_practice], ["Alpaca paper", integ.alpaca_paper], ["Claude (LLM)", integ.llm?.available], ["SEC EDGAR", integ.sec_edgar], ["Web push (VAPID)", integ.push?.vapid_public_key]].map(([k, v]) => (
                  <div key={k as string} className="flex items-center justify-between"><span className="text-slate-300">{k as string}</span>{v ? <Badge tone="green" dot>configured</Badge> : <Badge dot>not configured</Badge>}</div>
                ))}
                <div className="flex items-center justify-between"><span className="text-slate-300">Economic calendar</span><Badge tone={integ.economic_calendar?.last_error ? "red" : "green"}>{integ.economic_calendar?.events ?? 0} events</Badge></div>
                <div className="flex items-center justify-between"><span className="text-slate-300">Fear &amp; Greed</span><Badge tone={integ.fear_greed?.error ? "red" : "green"}>{integ.fear_greed?.latest?.value ?? "—"}</Badge></div>
                <div className="flex items-center justify-between"><span className="text-slate-300">Runner lease</span><Badge tone={status.data?.lease?.is_me ? "green" : "amber"}>{status.data?.lease?.is_me ? "this instance" : status.data?.lease ? "other instance" : "none"}</Badge></div>
              </div>
            </Panel>
          </div>
          <Panel title="Agent heartbeats">
            <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-5">{(health?.agents ?? []).map((a) => (
              <div key={a.name} className="flex items-center gap-2 rounded-xl border border-white/[0.06] px-3 py-2 text-xs"><StatusDot status={a.status} /><span className="flex-1 text-slate-200">{a.name}</span><span className="num text-slate-500">{a.heartbeat_age !== null ? `${a.heartbeat_age}s` : "—"}</span>{a.errors > 0 && <Badge tone="red">{a.errors}</Badge>}</div>
            ))}</div>
          </Panel>
        </>
      )}
      {tab === "audit" && (
        <Panel title={`Audit log (${audit.data?.total ?? 0} entries, hash-chained)`} action={<button className="btn-ghost py-1.5 text-xs" onClick={runVerify}><Fingerprint className="h-4 w-4" /> Verify chain</button>}>
          <ErrorNote error={verr} />
          {verify && <div className={cx("mb-3 rounded-xl border px-3 py-2 text-sm", verify.ok ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-200" : "border-rose-400/30 bg-rose-500/10 text-rose-200")}>{verify.ok ? <><CheckCircle2 className="mr-1 inline h-4 w-4" />Chain intact: {verify.entries} entries verified.</> : <><XCircle className="mr-1 inline h-4 w-4" />Tampering detected at entry #{verify.first_bad_id}: {verify.reason}</>}</div>}
          {!audit.data?.entries?.length ? <Empty title="No audit entries" /> : (
            <div className="-mx-4 overflow-x-auto scroll-thin">
              <table className="table-x"><thead><tr><th>#</th><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Details</th><th>Hash</th></tr></thead>
                <tbody>{audit.data.entries.map((e) => (
                  <tr key={e.id}><td className="text-slate-500">{e.id}</td><td className="num text-xs text-slate-400">{dt(e.ts)}</td><td className="text-xs"><Badge tone={e.actor_type === "user" ? "cyan" : e.actor_type === "agent" ? "violet" : "slate"}>{e.actor_type}</Badge> {e.actor}</td>
                    <td className="text-xs text-slate-200">{e.action}</td><td className="text-xs text-slate-400">{e.target ?? ""}</td>
                    <td className="max-w-sm truncate text-[11px] text-slate-500" title={JSON.stringify(e.details)}>{JSON.stringify(e.details).slice(0, 140)}</td>
                    <td className="num text-[10px] text-slate-600">{e.hash.slice(0, 10)}…</td></tr>))}</tbody></table>
            </div>
          )}
          <div className="mt-2 text-[11px] text-slate-500">Each entry stores SHA-256(entry + previous hash). Editing or deleting any row breaks verification. Last refresh {ago(Date.now())}.</div>
        </Panel>
      )}
    </div>
  );
}
