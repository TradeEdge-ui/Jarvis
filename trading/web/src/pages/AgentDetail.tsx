import { useQuery } from "@tanstack/react-query";
import { Brain, Pause, Play, RotateCcw, Zap } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { Crumb, PageHeader } from "../components/Layout";
import { Badge, ErrorNote, Panel, Stat, StatusDot, Tabs, cx } from "../components/ui";
import { ActivityFeed } from "../components/widgets";
import { get, post } from "../lib/api";
import { ago, dt, duration } from "../lib/format";
import { useLive } from "../lib/store";

const LEVEL: Record<string, string> = { decision: "text-cyan-300", warning: "text-amber-300", error: "text-rose-300", info: "text-slate-300" };

function JsonView({ value }: { value: unknown }) {
  return <pre className="max-h-80 overflow-auto rounded-lg bg-black/30 p-2 text-[11px] leading-relaxed text-slate-400 scroll-thin">{JSON.stringify(value, null, 2)}</pre>;
}

export default function AgentDetail() {
  const { name = "" } = useParams();
  const live = useLive((s) => s.agents[name]);
  const user = useLive((s) => s.user);
  const [tab, setTab] = useState<"activity" | "log" | "messages" | "memory">("activity");
  const [err, setErr] = useState<unknown>(null);
  const detail = useQuery({ queryKey: ["agent", name], queryFn: () => get<any>(`/agents/${name}`), refetchInterval: 15_000 });
  const msgs = useQuery({ queryKey: ["agent-msgs", name], queryFn: () => get<{ messages: any[] }>(`/agents/${name}/messages?limit=80`), enabled: tab === "messages", refetchInterval: 10_000 });
  const a = { ...(detail.data ?? {}), ...(live ?? {}) } as any;
  const act = async (action: string) => {
    setErr(null);
    try { await post(`/agents/${name}/${action}`); detail.refetch(); } catch (e) { setErr(e); }
  };
  if (detail.isLoading && !live) return <div className="skeleton h-64 rounded-2xl" />;
  if (!a.name) return <ErrorNote error={detail.error ?? new Error("unknown agent")} />;
  return (
    <div className="space-y-4">
      <Crumb to="/agents" label="Agents" />
      <PageHeader title={a.title} icon={<span className="grid h-9 w-9 place-items-center rounded-xl border" style={{ borderColor: `${a.color}66`, background: `${a.color}18` }}><Brain className="h-5 w-5" style={{ color: a.color }} /></span>}
        subtitle={a.role}
        actions={user?.role === "admin" && (
          <>
            {a.interval && <button className="btn-ghost" onClick={() => act("run")}><Zap className="h-4 w-4" /> Run now</button>}
            {a.paused ? <button className="btn-success" onClick={() => act("resume")}><Play className="h-4 w-4" /> Resume</button>
              : <button className="btn-ghost" onClick={() => act("pause")}><Pause className="h-4 w-4" /> Pause</button>}
            <button className="btn-ghost" onClick={() => act("restart")}><RotateCcw className="h-4 w-4" /> Restart</button>
          </>
        )} />
      <ErrorNote error={err} />
      <div className="grid gap-4 lg:grid-cols-3">
        <Panel title="Status" className="lg:col-span-1">
          <div className="mb-4 flex items-center gap-2"><StatusDot status={a.paused ? "paused" : a.status} size={10} /><span className="text-lg font-semibold capitalize text-slate-100">{a.paused ? "paused" : a.status}</span></div>
          <div className="grid grid-cols-2 gap-4">
            <Stat label="Cycles" value={a.run_count} sub={a.interval ? `every ${duration(a.interval)}` : "message-driven"} />
            <Stat label="Messages handled" value={a.handled} sub={`inbox ${a.inbox ?? 0}`} />
            <Stat label="Last cycle" value={a.last_duration_ms ? `${Math.round(a.last_duration_ms)} ms` : "—"} sub={a.last_run_at ? ago(a.last_run_at) : "—"} />
            <Stat label="Heartbeat" value={a.heartbeat_age !== null && a.heartbeat_age !== undefined ? `${a.heartbeat_age}s` : "—"} sub={`uptime ${duration(a.uptime)}`} />
            <Stat label="Errors" tone={a.error_count ? "text-rose-300" : undefined} value={a.error_count} sub={`${a.restarts} restarts`} />
          </div>
          {a.last_error && <div className="mt-4 rounded-xl border border-rose-400/25 bg-rose-500/[0.06] p-3 text-xs text-rose-200"><div className="mb-1 font-semibold">Last error {a.last_error_at && `· ${ago(a.last_error_at)}`}</div><div className="break-words">{a.last_error}</div></div>}
          {a.metrics && Object.keys(a.metrics).length > 0 && (
            <div className="mt-4"><div className="panel-title mb-2">Metrics</div>
              <div className="space-y-1">{Object.entries(a.metrics).map(([k, v]) => <div key={k} className="flex justify-between gap-3 text-xs"><span className="text-slate-500">{k}</span><span className="num truncate text-right text-slate-300">{typeof v === "object" ? JSON.stringify(v) : String(v)}</span></div>)}</div>
            </div>
          )}
        </Panel>
        <Panel title="Profile" className="lg:col-span-2">
          <div className="grid gap-4 md:grid-cols-2">
            <div><div className="panel-title mb-2">Responsibilities</div><ul className="space-y-1.5 text-sm text-slate-300">{(a.responsibilities ?? []).map((r: string, i: number) => <li key={i} className="flex gap-2"><span className="mt-2 h-1 w-1 shrink-0 rounded-full" style={{ background: a.color }} />{r}</li>)}</ul></div>
            <div className="space-y-3">
              <div><div className="panel-title mb-1.5">Inputs</div><div className="flex flex-wrap gap-1.5">{(a.inputs ?? []).map((x: string) => <Badge key={x}>{x}</Badge>)}</div></div>
              <div><div className="panel-title mb-1.5">Outputs</div><div className="flex flex-wrap gap-1.5">{(a.outputs ?? []).map((x: string) => <Badge key={x} tone="cyan">{x}</Badge>)}</div></div>
              {a.subscriptions?.length > 0 && <div><div className="panel-title mb-1.5">Subscribes to</div><div className="flex flex-wrap gap-1.5">{a.subscriptions.map((x: string) => <Badge key={x} tone="violet">{x}</Badge>)}</div></div>}
              <div className="text-xs text-slate-500">Last activity: <span className="text-slate-300">{a.last_activity ?? "—"}</span></div>
            </div>
          </div>
        </Panel>
      </div>
      <Panel title="Transparency" action={<Tabs tabs={[{ id: "activity", label: "Live" }, { id: "log", label: "Log" }, { id: "messages", label: "Messages" }, { id: "memory", label: "Memory" }]} value={tab} onChange={setTab} />}>
        {tab === "activity" && <ActivityFeed agent={name} max={80} />}
        {tab === "log" && (
          <div className="space-y-1">{(detail.data?.logs ?? []).map((l: any) => (
            <details key={l.id} className="rounded-lg px-2 py-1 hover:bg-white/[0.02]">
              <summary className="flex cursor-pointer gap-3 text-xs"><span className="num shrink-0 text-slate-500">{dt(l.ts)}</span><Badge tone={l.level === "error" ? "red" : l.level === "warning" ? "amber" : l.level === "decision" ? "cyan" : "slate"}>{l.level}</Badge><span className={cx("break-words", LEVEL[l.level] ?? "text-slate-300")}>{l.message}</span></summary>
              {l.data && <div className="mt-2"><JsonView value={l.data} /></div>}
              {l.correlation_id && <div className="mt-1 text-[10px] text-slate-600">correlation {l.correlation_id}</div>}
            </details>))}
          </div>
        )}
        {tab === "messages" && (
          <div className="-mx-4 overflow-x-auto scroll-thin">
            <table className="table-x"><thead><tr><th>Time</th><th>Kind</th><th>From</th><th>To</th><th>Topic</th><th>Payload</th></tr></thead>
              <tbody>{(msgs.data?.messages ?? []).map((m) => (
                <tr key={m.id}><td className="num text-xs text-slate-500">{dt(m.ts)}</td><td><Badge tone={m.kind === "request" ? "cyan" : m.kind === "reply" ? "violet" : "green"}>{m.kind}</Badge></td>
                  <td className="text-xs"><Link to={`/agents/${m.sender}`} className="hover:text-cyan-200">{m.sender}</Link></td><td className="text-xs">{m.recipient ?? "broadcast"}</td><td className="text-xs text-slate-300">{m.topic}</td>
                  <td className="max-w-md truncate text-[11px] text-slate-500">{JSON.stringify(m.payload).slice(0, 160)}</td></tr>))}</tbody></table>
          </div>
        )}
        {tab === "memory" && (
          <div className="space-y-2">
            {(detail.data?.memory ?? []).length === 0 && <div className="text-sm text-slate-500">No persistent memory written yet.</div>}
            {(detail.data?.memory ?? []).map((m: any) => (
              <details key={m.key} className="rounded-xl border border-white/[0.06] p-2.5"><summary className="cursor-pointer text-sm text-slate-200">{m.key} <span className="text-[11px] text-slate-500">· updated {m.updated_at ? ago(m.updated_at) : "—"}</span></summary><div className="mt-2"><JsonView value={m.value} /></div></details>
            ))}
          </div>
        )}
      </Panel>
    </div>
  );
}
