import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BellRing, CheckCheck, ShieldCheck, Smartphone } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { PageHeader } from "../components/Layout";
import { Badge, Empty, ErrorNote, Panel, Tabs, cx } from "../components/ui";
import { ApprovalCard, PendingApprovals } from "../components/widgets";
import { get, post } from "../lib/api";
import { currentSubscription, disablePush, enablePush, pushSupport } from "../lib/device";
import { ago } from "../lib/format";
import { useLive } from "../lib/store";
import type { Approval, NotificationItem } from "../lib/types";

export function PushSettings() {
  const [subscribed, setSubscribed] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const support = pushSupport();
  useEffect(() => { currentSubscription().then((s) => setSubscribed(!!s)).catch(() => setSubscribed(false)); }, []);
  const toggle = async () => {
    setBusy(true); setErr(null); setMsg(null);
    try {
      if (subscribed) { await disablePush(); setSubscribed(false); }
      else { await enablePush(); setSubscribed(true); setMsg("This device will now receive push notifications."); }
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const test = async () => {
    setBusy(true); setErr(null);
    try { const r = await post<{ sent: number; devices: number; last_error: string | null }>("/push/test"); setMsg(`Test sent to ${r.sent}/${r.devices} device(s).${r.last_error ? ` Last error: ${r.last_error}` : ""}`); }
    catch (e) { setErr(e); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-3">
      <div className="flex items-start gap-3"><Smartphone className="mt-0.5 h-5 w-5 text-cyan-300" />
        <div className="text-sm text-slate-300">Get approval requests, risk alerts and fills on this device, even when JARVIS is closed.
          {!support.supported && <div className="mt-1 text-xs text-amber-300">{support.reason}</div>}</div></div>
      <div className="flex flex-wrap gap-2">
        <button className={subscribed ? "btn-ghost" : "btn-primary"} disabled={busy || !support.supported || subscribed === null} onClick={toggle}><BellRing className="h-4 w-4" />{subscribed ? "Disable on this device" : "Enable push on this device"}</button>
        {subscribed && <button className="btn-ghost" disabled={busy} onClick={test}>Send test</button>}
      </div>
      {msg && <div className="text-xs text-emerald-300">{msg}</div>}
      <ErrorNote error={err} />
    </div>
  );
}

export default function Approvals() {
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as "approvals" | "history" | "notifications") ?? "approvals";
  const markAll = useLive((s) => s.markAllRead);
  const liveNotes = useLive((s) => s.notifications);
  const version = useLive((s) => s.approvalsVersion);
  const qc = useQueryClient();
  const history = useQuery({ queryKey: ["approvals", "all", version], queryFn: () => get<{ approvals: Approval[] }>("/approvals"), enabled: tab === "history" });
  const notes = useQuery({ queryKey: ["notifications", liveNotes[0]?.id], queryFn: () => get<{ notifications: NotificationItem[]; unread: number }>("/notifications?limit=150"), enabled: tab === "notifications" });
  const focus = params.get("id");
  const readAll = async () => { await post("/notifications/read", { all: true }); markAll(); qc.invalidateQueries({ queryKey: ["notifications"] }); };
  useEffect(() => { if (tab === "notifications") { post("/notifications/read", { all: true }).then(() => markAll()).catch(() => {}); } }, [tab, markAll]);
  return (
    <div className="space-y-4">
      <PageHeader title="Approvals & notifications" icon={<ShieldCheck className="h-6 w-6 text-cyan-300" />}
        subtitle="Trades outside your auto-execute policy wait here. Approved trades are re-validated against live prices before execution."
        actions={<Tabs tabs={[{ id: "approvals", label: "Pending" }, { id: "history", label: "History" }, { id: "notifications", label: "Notifications" }]} value={tab} onChange={(t) => setParams({ tab: t })} />} />
      {tab === "approvals" && (
        <div className="grid gap-4 xl:grid-cols-3">
          <div className="xl:col-span-2">{focus && <div className="mb-2 text-xs text-cyan-300">Opened from notification for approval #{focus}</div>}<PendingApprovals /></div>
          <Panel title="Push notifications"><PushSettings /></Panel>
        </div>
      )}
      {tab === "history" && (
        <div className="grid gap-3 lg:grid-cols-2">
          {(history.data?.approvals ?? []).map((a) => <ApprovalCard key={a.id} a={a} />)}
          {!history.isLoading && !history.data?.approvals?.length && <Empty title="No approval requests yet" />}
        </div>
      )}
      {tab === "notifications" && (
        <Panel title="Notifications" action={<button className="flex items-center gap-1 text-xs text-slate-400 hover:text-cyan-200" onClick={readAll}><CheckCheck className="h-4 w-4" /> mark all read</button>}>
          <div className="divide-y divide-white/[0.05]">
            {(notes.data?.notifications ?? []).map((n) => (
              <div key={n.id} className="flex gap-3 py-2.5">
                <span className={cx("mt-1.5 h-2 w-2 shrink-0 rounded-full", n.severity === "critical" ? "bg-rose-400" : n.severity === "warning" ? "bg-amber-400" : "bg-cyan-400")} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2"><span className="text-sm font-medium text-slate-100">{n.title}</span><Badge>{n.category}</Badge>{!n.read && <Badge tone="cyan">new</Badge>}</div>
                  <div className="text-xs text-slate-400">{n.body}</div>
                  <div className="mt-0.5 text-[11px] text-slate-600">{ago(n.ts)}{n.data?.url && <Link to={n.data.url} className="ml-2 text-cyan-300">open →</Link>}</div>
                </div>
              </div>
            ))}
            {!notes.isLoading && !notes.data?.notifications?.length && <Empty title="No notifications" />}
          </div>
        </Panel>
      )}
    </div>
  );
}
