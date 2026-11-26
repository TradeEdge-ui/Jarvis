import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Save, Settings as SettingsIcon, ShieldCheck, Trash2, UserPlus } from "lucide-react";
import { ReactNode, useEffect, useState } from "react";
import { PageHeader } from "../components/Layout";
import { Badge, ErrorNote, Field, Panel, Spinner, Tabs, cx } from "../components/ui";
import { del, get, patch, post, put } from "../lib/api";
import { ago } from "../lib/format";
import { useLive } from "../lib/store";
import { PushSettings } from "./Approvals";

type FieldDef = { key: string; label: string; type: "number" | "select" | "toggle"; options?: string[]; step?: number; min?: number; max?: number; help?: ReactNode };

const TRADING: FieldDef[] = [
  { key: "mode", label: "Trading mode", type: "select", options: ["observe", "supervised", "hybrid", "autonomous"], help: "observe: signals only · supervised: every trade needs approval · hybrid: auto within the band below · autonomous: auto (paper/sandbox)" },
  { key: "trading_enabled", label: "Automated trading enabled", type: "toggle" },
  { key: "timeframe", label: "Trading timeframe", type: "select", options: ["5m", "15m", "1h", "6h"] },
  { key: "trend_timeframe", label: "Trend timeframe", type: "select", options: ["15m", "1h", "6h", "1d"] },
  { key: "min_score", label: "Minimum composite score", type: "number", step: 0.05, min: 0.05, max: 1 },
  { key: "hybrid_auto_confidence", label: "Hybrid: auto-execute at confidence ≥", type: "number", step: 0.05, min: 0, max: 1 },
  { key: "hybrid_auto_max_risk_pct", label: "Hybrid: auto-execute when risk ≤ (%)", type: "number", step: 0.1, min: 0, max: 5 },
  { key: "approval_ttl_minutes", label: "Approval expiry (minutes)", type: "number", min: 1, max: 240 },
  { key: "evidence_gate_pf", label: "Evidence gate: min out-of-sample profit factor", type: "number", step: 0.05, min: 0, max: 5, help: "0 disables the gate (all enabled strategies may trade) — useful to watch the full pipeline in paper trading." },
  { key: "evidence_min_trades", label: "Evidence gate: min out-of-sample trades", type: "number", min: 0, max: 200 },
  { key: "evaluation_days", label: "Walk-forward window (days)", type: "number", min: 30, max: 730 },
  { key: "analysis_symbols_per_cycle", label: "Candidates evaluated per cycle", type: "number", min: 1, max: 30 },
  { key: "allow_short", label: "Allow short entries on crypto (simulated)", type: "toggle" },
  { key: "execution_venue", label: "Execution venue", type: "select", options: ["internal", "sandbox"], help: "sandbox routes FX/metals to OANDA practice and US equities to Alpaca paper when configured." },
  { key: "paper_slippage_bps", label: "Paper slippage (bps)", type: "number", step: 0.5, min: 0, max: 100 },
];
const RISK: FieldDef[] = [
  { key: "risk_per_trade_pct", label: "Risk per trade (% equity)", type: "number", step: 0.1, min: 0.05, max: 5 },
  { key: "max_position_pct", label: "Max position (% equity)", type: "number", step: 1, min: 1, max: 100 },
  { key: "max_gross_exposure_pct", label: "Max gross exposure (%)", type: "number", step: 5, min: 5, max: 300 },
  { key: "max_open_positions", label: "Max open positions", type: "number", min: 1, max: 50 },
  { key: "daily_loss_limit_pct", label: "Daily loss limit (%) — halts entries", type: "number", step: 0.5, min: 0.5, max: 50 },
  { key: "max_drawdown_pct", label: "Max drawdown (%) — emergency stop", type: "number", step: 0.5, min: 1, max: 90 },
  { key: "drawdown_action", label: "On max drawdown", type: "select", options: ["flatten", "halt"] },
  { key: "min_reward_risk", label: "Min reward:risk", type: "number", step: 0.1, min: 0.5, max: 10 },
  { key: "min_stop_atr", label: "Min stop distance (× ATR)", type: "number", step: 0.1, min: 0.1, max: 5 },
  { key: "max_stop_atr", label: "Max stop distance (× ATR)", type: "number", step: 0.5, min: 0.5, max: 20 },
  { key: "max_atr_pct", label: "Volatility filter: max ATR %", type: "number", step: 0.5, min: 0.5, max: 50 },
  { key: "correlation_limit", label: "Correlation limit |ρ|", type: "number", step: 0.05, min: 0.3, max: 1 },
  { key: "max_correlated_positions", label: "Max correlated same-side positions", type: "number", min: 1, max: 20 },
  { key: "max_trades_per_day", label: "Max entries per day", type: "number", min: 1, max: 500 },
  { key: "loss_cooldown_minutes", label: "Cooldown after a loss (minutes)", type: "number", min: 0, max: 1440 },
  { key: "news_blackout_minutes", label: "High-impact event blackout (± minutes)", type: "number", min: 0, max: 240 },
  { key: "stale_data_seconds", label: "Max price age (seconds)", type: "number", min: 5, max: 600 },
  { key: "cash_reserve_pct", label: "Cash reserve (%)", type: "number", step: 1, min: 0, max: 90 },
  { key: "sizing_method", label: "Position sizing", type: "select", options: ["fixed_fractional", "volatility", "kelly"] },
  { key: "kelly_fraction", label: "Kelly fraction", type: "number", step: 0.05, min: 0.05, max: 1 },
  { key: "use_trailing_stop", label: "Trailing stops", type: "toggle" },
  { key: "trailing_atr_multiple", label: "Trailing distance (× ATR)", type: "number", step: 0.5, min: 0.5, max: 10 },
];

function SettingsForm({ group, defs, values, readOnly }: { group: string; defs: FieldDef[]; values: Record<string, any>; readOnly: boolean }) {
  const [draft, setDraft] = useState<Record<string, any>>(values);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const qc = useQueryClient();
  useEffect(() => { setDraft(values); }, [values]);
  const changed = defs.filter((d) => JSON.stringify(draft[d.key]) !== JSON.stringify(values[d.key]));
  const save = async () => {
    setBusy(true); setErr(null); setSaved(null);
    try {
      const body = Object.fromEntries(changed.map((d) => [d.key, draft[d.key]]));
      const r = await put<{ changed: string[] }>(`/settings/${group}`, body);
      setSaved(r.changed.length ? `Saved: ${r.changed.join(", ")}` : "No changes");
      qc.invalidateQueries({ queryKey: ["settings"] });
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-4">
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {defs.map((d) => (
          <Field key={d.key} label={d.label} hint={d.help}>
            {d.type === "select" ? (
              <select className="input" disabled={readOnly} value={draft[d.key] ?? ""} onChange={(e) => setDraft({ ...draft, [d.key]: e.target.value })}>{d.options!.map((o) => <option key={o}>{o}</option>)}</select>
            ) : d.type === "toggle" ? (
              <button type="button" disabled={readOnly} onClick={() => setDraft({ ...draft, [d.key]: !draft[d.key] })} className={cx("relative h-7 w-12 rounded-full transition", draft[d.key] ? "bg-cyan-400" : "bg-white/10")}>
                <span className={cx("absolute top-1 h-5 w-5 rounded-full bg-white shadow transition", draft[d.key] ? "left-6" : "left-1")} />
              </button>
            ) : (
              <input className="input num" type="number" disabled={readOnly} step={d.step ?? 1} min={d.min} max={d.max} value={draft[d.key] ?? ""} onChange={(e) => setDraft({ ...draft, [d.key]: e.target.value === "" ? "" : Number(e.target.value) })} />
            )}
          </Field>
        ))}
      </div>
      <ErrorNote error={err} />
      {saved && <div className="text-sm text-emerald-300">{saved}</div>}
      {!readOnly && <button className="btn-primary" disabled={busy || !changed.length} onClick={save}>{busy ? <Spinner /> : <Save className="h-4 w-4" />} Save {changed.length ? `(${changed.length})` : ""}</button>}
      {readOnly && <div className="text-xs text-slate-500">Only admins can change settings.</div>}
    </div>
  );
}

function WatchlistEditor({ value, readOnly }: { value: string[]; readOnly: boolean }) {
  const { data } = useQuery({ queryKey: ["instruments"], queryFn: () => get<{ instruments: any[] }>("/market/instruments") });
  const [sel, setSel] = useState<string[]>(value);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  useEffect(() => { setSel(value); }, [value]);
  const save = async () => { setBusy(true); setErr(null); try { await put("/settings/trading", { watchlist: sel }); } catch (e) { setErr(e); } finally { setBusy(false); } };
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        {(data?.instruments ?? []).map((i) => {
          const on = sel.includes(i.symbol);
          return <button key={i.symbol} disabled={readOnly} onClick={() => setSel(on ? sel.filter((s) => s !== i.symbol) : [...sel, i.symbol])}
            className={cx("chip px-3 py-1", on ? "border-cyan-400/40 bg-cyan-400/15 text-cyan-200" : "border-white/10 text-slate-400")} title={i.name}>{i.symbol} <span className="text-[10px] opacity-60">{i.asset_class}</span></button>;
        })}
      </div>
      <p className="text-xs text-slate-500">FX, metals (XAU_USD) and US equities appear when OANDA practice / Alpaca paper credentials are configured.</p>
      <ErrorNote error={err} />
      {!readOnly && <button className="btn-primary" disabled={busy || JSON.stringify(sel) === JSON.stringify(value)} onClick={save}><Save className="h-4 w-4" /> Save watchlist</button>}
    </div>
  );
}

function Security() {
  const user = useLive((s) => s.user);
  const setUser = useLive((s) => s.setUser);
  const [pw, setPw] = useState({ current_password: "", new_password: "" });
  const [setup, setSetup] = useState<{ qr_svg: string; secret: string } | null>(null);
  const [code, setCode] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const sessions = useQuery({ queryKey: ["sessions"], queryFn: () => get<{ sessions: any[] }>("/auth/sessions") });
  const run = async (fn: () => Promise<any>, ok: string) => { setErr(null); setMsg(null); try { await fn(); setMsg(ok); } catch (e) { setErr(e); } };
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Panel title="Password">
        <div className="space-y-3">
          <Field label="Current password"><input className="input" type="password" autoComplete="current-password" value={pw.current_password} onChange={(e) => setPw({ ...pw, current_password: e.target.value })} /></Field>
          <Field label="New password" hint="At least 12 characters. Other sessions are signed out."><input className="input" type="password" autoComplete="new-password" value={pw.new_password} onChange={(e) => setPw({ ...pw, new_password: e.target.value })} /></Field>
          <button className="btn-primary" onClick={() => run(() => post("/auth/password", pw), "Password changed.")}>Change password</button>
        </div>
      </Panel>
      <Panel title="Two-factor authentication">
        {user?.totp_enabled ? (
          <div className="space-y-3">
            <Badge tone="green" dot>enabled</Badge>
            <Field label="Password"><input className="input" type="password" value={pw.current_password} onChange={(e) => setPw({ ...pw, current_password: e.target.value })} /></Field>
            <Field label="Current code"><input className="input" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} /></Field>
            <button className="btn-ghost" onClick={() => run(async () => { await post("/auth/2fa/disable", { password: pw.current_password, code }); setUser({ ...user, totp_enabled: false }); }, "Two-factor disabled.")}>Disable 2FA</button>
          </div>
        ) : setup ? (
          <div className="space-y-3">
            <div className="mx-auto w-48 rounded-xl bg-white/[0.03] p-2" dangerouslySetInnerHTML={{ __html: setup.qr_svg }} />
            <div className="text-center text-xs text-slate-400">Scan with an authenticator app, or enter <code className="text-cyan-200">{setup.secret}</code></div>
            <Field label="6-digit code"><input className="input tracking-[0.3em]" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} /></Field>
            <button className="btn-primary" onClick={() => run(async () => { await post("/auth/2fa/enable", { code }); setUser({ ...user!, totp_enabled: true }); setSetup(null); }, "Two-factor enabled.")}>Verify & enable</button>
          </div>
        ) : (
          <div className="space-y-3"><p className="text-sm text-slate-400">Protect remote access from your phone with a time-based one-time code (TOTP).</p>
            <button className="btn-primary" onClick={() => run(async () => setSetup(await post("/auth/2fa/setup")), "")}><ShieldCheck className="h-4 w-4" /> Set up 2FA</button></div>
        )}
      </Panel>
      <Panel title="Active sessions" className="lg:col-span-2" action={<button className="text-xs text-slate-400 hover:text-cyan-200" onClick={() => run(async () => { await post("/auth/sessions/revoke-others"); sessions.refetch(); }, "Other sessions revoked.")}>sign out other devices</button>}>
        <div className="divide-y divide-white/[0.05]">{(sessions.data?.sessions ?? []).map((s) => (
          <div key={s.id} className="flex items-center gap-3 py-2 text-xs">
            <span className="flex-1 truncate text-slate-300">{s.user_agent || "unknown device"}</span><span className="text-slate-500">{s.ip}</span><span className="text-slate-500">{ago(s.last_seen_at)}</span>
            {s.current ? <Badge tone="cyan">this device</Badge> : <button className="text-rose-300" onClick={() => run(async () => { await del(`/auth/sessions/${s.id}`); sessions.refetch(); }, "Session revoked.")}>revoke</button>}
          </div>))}</div>
      </Panel>
      <Panel title="Push notifications" className="lg:col-span-2"><PushSettings /></Panel>
      <div className="lg:col-span-2"><ErrorNote error={err} />{msg && <div className="text-sm text-emerald-300">{msg}</div>}</div>
    </div>
  );
}

function Users() {
  const users = useQuery({ queryKey: ["users"], queryFn: () => get<{ users: any[] }>("/users") });
  const [form, setForm] = useState({ username: "", password: "", role: "viewer" });
  const [err, setErr] = useState<unknown>(null);
  const create = async () => { setErr(null); try { await post("/users", form); setForm({ username: "", password: "", role: "viewer" }); users.refetch(); } catch (e) { setErr(e); } };
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <Panel title="Users" className="lg:col-span-2">
        <table className="table-x -mx-4"><thead><tr><th>User</th><th>Role</th><th>2FA</th><th>Last login</th><th /></tr></thead>
          <tbody>{(users.data?.users ?? []).map((u) => (
            <tr key={u.id}><td className="text-slate-200">{u.username}{u.disabled && <Badge tone="red" className="ml-2">disabled</Badge>}</td>
              <td><select className="input py-1 text-xs" value={u.role} onChange={async (e) => { try { await patch(`/users/${u.id}`, { role: e.target.value }); users.refetch(); } catch (x) { setErr(x); } }}>{["admin", "trader", "viewer"].map((r) => <option key={r}>{r}</option>)}</select></td>
              <td>{u.totp_enabled ? <Badge tone="green">on</Badge> : <Badge>off</Badge>}</td><td className="text-xs text-slate-500">{u.last_login_at ? ago(u.last_login_at) : "never"}</td>
              <td className="text-right"><button className="text-slate-500 hover:text-rose-300" onClick={async () => { if (confirm(`Delete ${u.username}?`)) { try { await del(`/users/${u.id}`); users.refetch(); } catch (x) { setErr(x); } } }}><Trash2 className="h-4 w-4" /></button></td></tr>))}</tbody></table>
      </Panel>
      <Panel title="Add user">
        <div className="space-y-3">
          <Field label="Username"><input className="input" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} /></Field>
          <Field label="Password"><input className="input" type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /></Field>
          <Field label="Role" hint="viewer: read-only · trader: approvals, orders, e-stop · admin: settings, users"><select className="input" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>{["viewer", "trader", "admin"].map((r) => <option key={r}>{r}</option>)}</select></Field>
          <ErrorNote error={err} />
          <button className="btn-primary w-full" onClick={create}><UserPlus className="h-4 w-4" /> Create user</button>
        </div>
      </Panel>
    </div>
  );
}

function PaperAccount() {
  const [pw, setPw] = useState("");
  const [bal, setBal] = useState(100000);
  const [err, setErr] = useState<unknown>(null);
  const [ok, setOk] = useState<string | null>(null);
  return (
    <Panel title="Reset paper account">
      <div className="max-w-md space-y-3">
        <p className="text-sm text-slate-400">Closes the internal paper ledger (positions removed, resting orders cancelled) and starts again with a fresh balance. History is kept.</p>
        <Field label="Starting balance (USD)"><input className="input num" type="number" value={bal} onChange={(e) => setBal(Number(e.target.value))} /></Field>
        <Field label="Your password"><input className="input" type="password" value={pw} onChange={(e) => setPw(e.target.value)} /></Field>
        <ErrorNote error={err} />{ok && <div className="text-sm text-emerald-300">{ok}</div>}
        <button className="btn-danger" onClick={async () => { setErr(null); setOk(null); if (!confirm("Reset the paper account?")) return; try { await post("/system/paper-reset", { password: pw, starting_balance: bal }); setOk("Paper account reset."); } catch (e) { setErr(e); } }}>Reset paper account</button>
      </div>
    </Panel>
  );
}

export default function SettingsPage() {
  const user = useLive((s) => s.user);
  const [tab, setTab] = useState<"trading" | "risk" | "watchlist" | "notifications" | "security" | "users" | "account">("trading");
  const { data } = useQuery({ queryKey: ["settings"], queryFn: () => get<any>("/settings") });
  const readOnly = user?.role !== "admin";
  return (
    <div className="space-y-4">
      <PageHeader title="Settings" icon={<SettingsIcon className="h-6 w-6 text-cyan-300" />} subtitle="Every change is validated, applied live, broadcast to the agents and recorded in the audit log." />
      <Tabs tabs={[{ id: "trading", label: "Trading" }, { id: "risk", label: "Risk" }, { id: "watchlist", label: "Watchlist" }, { id: "notifications", label: "Notifications" }, { id: "security", label: "Security" },
        ...(user?.role === "admin" ? [{ id: "users" as const, label: "Users" }, { id: "account" as const, label: "Paper account" }] : [])]} value={tab} onChange={setTab} />
      {!data ? <div className="skeleton h-64 rounded-2xl" /> : (
        <>
          {tab === "trading" && <Panel title="Trading policy"><SettingsForm group="trading" defs={TRADING} values={data.trading} readOnly={readOnly} /></Panel>}
          {tab === "risk" && <Panel title="Risk limits & protections"><SettingsForm group="risk" defs={RISK} values={data.risk} readOnly={readOnly} /></Panel>}
          {tab === "watchlist" && <Panel title="Watchlist"><WatchlistEditor value={data.trading.watchlist} readOnly={readOnly} /></Panel>}
          {tab === "notifications" && (
            <Panel title="Push categories">
              <NotificationPrefs values={data.notifications} readOnly={readOnly} />
            </Panel>
          )}
          {tab === "security" && <Security />}
          {tab === "users" && <Users />}
          {tab === "account" && <PaperAccount />}
        </>
      )}
    </div>
  );
}

function NotificationPrefs({ values, readOnly }: { values: any; readOnly: boolean }) {
  const [cats, setCats] = useState<string[]>(values.push_categories);
  const [sev, setSev] = useState<string>(values.min_push_severity);
  const [err, setErr] = useState<unknown>(null);
  const [ok, setOk] = useState(false);
  const all = ["approval", "risk", "trade", "system", "news", "market"];
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">{all.map((c) => <button key={c} disabled={readOnly} onClick={() => setCats(cats.includes(c) ? cats.filter((x) => x !== c) : [...cats, c])} className={cx("chip px-3 py-1", cats.includes(c) ? "border-cyan-400/40 bg-cyan-400/15 text-cyan-200" : "border-white/10 text-slate-400")}>{c}</button>)}</div>
      <Field label="Minimum severity to push"><select className="input max-w-xs" disabled={readOnly} value={sev} onChange={(e) => setSev(e.target.value)}>{["info", "warning", "critical"].map((s) => <option key={s}>{s}</option>)}</select></Field>
      <ErrorNote error={err} />{ok && <div className="text-sm text-emerald-300">Saved.</div>}
      {!readOnly && <button className="btn-primary" onClick={async () => { setErr(null); setOk(false); try { await put("/settings/notifications", { push_categories: cats, min_push_severity: sev }); setOk(true); } catch (e) { setErr(e); } }}><Save className="h-4 w-4" /> Save</button>}
    </div>
  );
}
