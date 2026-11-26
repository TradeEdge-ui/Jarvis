import { AnimatePresence, motion } from "framer-motion";
import {
  Activity, Bell, Bot, BrainCircuit, CandlestickChart, ChevronRight, FlaskConical, History, LayoutDashboard,
  LogOut, Menu, Mic, Newspaper, Octagon, PieChart, Settings, ShieldAlert, ShieldCheck, Wallet, Wifi, WifiOff, X,
} from "lucide-react";
import { ReactNode, useEffect, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { post } from "../lib/api";
import { money, pct, signColor, until } from "../lib/format";
import { useLive } from "../lib/store";
import { VoiceDock } from "./Voice";
import { Badge, ErrorNote, Field, LiveNumber, Modal, cx } from "./ui";

const NAV = [
  { to: "/", label: "Command Center", icon: LayoutDashboard, end: true },
  { to: "/markets", label: "Markets", icon: CandlestickChart },
  { to: "/agents", label: "Agents", icon: Bot },
  { to: "/portfolio", label: "Portfolio", icon: Wallet },
  { to: "/history", label: "History", icon: History },
  { to: "/analytics", label: "Analytics", icon: PieChart },
  { to: "/backtests", label: "Backtesting", icon: FlaskConical },
  { to: "/news", label: "News & Calendar", icon: Newspaper },
  { to: "/approvals", label: "Approvals", icon: ShieldCheck, badge: "approvals" as const },
  { to: "/voice", label: "Voice Assistant", icon: Mic },
  { to: "/system", label: "System", icon: Activity },
  { to: "/settings", label: "Settings", icon: Settings },
];
const MOBILE = ["/", "/markets", "/agents", "/portfolio"];

function Logo({ compact }: { compact?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <div className="relative grid h-9 w-9 place-items-center rounded-xl border border-cyan-400/30 bg-cyan-400/10 shadow-glow">
        <BrainCircuit className="h-5 w-5 text-cyan-300" />
      </div>
      <div className="leading-tight">
        <div className="text-sm font-bold tracking-[0.25em] text-slate-100 glow-text">JARVIS</div>
        <div className={cx("text-[10px] uppercase tracking-[0.18em] text-slate-500", compact && "hidden sm:block")}>AI trading command</div>
      </div>
    </div>
  );
}

function NavItems({ onNavigate }: { onNavigate?: () => void }) {
  const pending = useLive((s) => s.pendingApprovals);
  return (
    <nav className="flex flex-col gap-0.5">
      {NAV.map((n) => (
        <NavLink key={n.to} to={n.to} end={n.end} onClick={onNavigate}
          className={({ isActive }) => cx("group relative flex items-center gap-3 rounded-xl px-3 py-2 text-sm transition",
            isActive ? "bg-cyan-400/10 text-cyan-200" : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200")}>
          {({ isActive }) => (
            <>
              {isActive && <motion.span layoutId="nav-active" className="absolute left-0 top-1.5 h-[calc(100%-12px)] w-0.5 rounded-full bg-cyan-300" />}
              <n.icon className="h-4 w-4" />
              <span className="flex-1">{n.label}</span>
              {n.badge === "approvals" && pending > 0 && <span className="rounded-full bg-amber-400 px-1.5 text-[10px] font-bold text-ink-950">{pending}</span>}
            </>
          )}
        </NavLink>
      ))}
    </nav>
  );
}

function SessionChips() {
  const clock = useLive((s) => s.clock);
  if (!clock) return null;
  const names: Record<string, string> = { crypto: "Crypto", fx: "FX", metal: "Metals", nyse: "NYSE" };
  return (
    <div className="hidden items-center gap-1.5 lg:flex">
      {Object.entries(clock.sessions).map(([k, s]) => (
        <span key={k} title={s.reason} className={cx("chip", s.is_open ? "border-emerald-400/25 bg-emerald-400/[0.07] text-emerald-300" : "border-white/10 bg-white/[0.03] text-slate-500")}>
          <span className={cx("h-1.5 w-1.5 rounded-full", s.is_open ? "bg-emerald-400" : "bg-slate-600")} />
          {names[k]}{!s.is_open && s.opens_at ? ` · ${until(s.opens_at)}` : ""}
        </span>
      ))}
    </div>
  );
}

export function EmergencyControl({ compact }: { compact?: boolean }) {
  const emergency = useLive((s) => s.emergency);
  const user = useLive((s) => s.user);
  const [open, setOpen] = useState(false);
  const [flatten, setFlatten] = useState(false);
  const [reason, setReason] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const canAct = user && user.role !== "viewer";
  const engage = async () => {
    setBusy(true); setErr(null);
    try { await post("/system/emergency-stop", { reason: reason || "manual emergency stop", flatten }); setOpen(false); }
    catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const release = async () => {
    setBusy(true); setErr(null);
    try { await post("/system/emergency-release", { password, totp_code: code || null }); setOpen(false); setPassword(""); setCode(""); }
    catch (e) { setErr(e); } finally { setBusy(false); }
  };
  return (
    <>
      <button onClick={() => setOpen(true)} disabled={!canAct}
        className={cx("btn relative overflow-hidden font-semibold", emergency.engaged ? "bg-rose-500 text-white shadow-glow-rose" : "border border-rose-400/40 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20",
          compact ? "px-2.5" : "")} aria-label="Emergency stop">
        {emergency.engaged && <span className="absolute inset-0 animate-pulse bg-rose-400/30" />}
        <Octagon className="relative h-4 w-4" />
        <span className={cx("relative", compact && "hidden sm:inline")}>{emergency.engaged ? "STOPPED" : "E-STOP"}</span>
      </button>
      <Modal open={open} onClose={() => setOpen(false)} title={emergency.engaged ? "Emergency stop is engaged" : "Engage emergency stop"}>
        {emergency.engaged ? (
          <div className="space-y-4">
            <div className="rounded-xl border border-rose-400/30 bg-rose-500/10 p-3 text-sm text-rose-100">
              <div className="font-semibold">{emergency.reason}</div>
              <div className="mt-1 text-rose-200/80">by {emergency.engaged_by} · {emergency.engaged_at && new Date(emergency.engaged_at).toLocaleString()}</div>
            </div>
            {user?.role === "admin" ? (
              <>
                <p className="text-sm text-slate-400">Releasing re-enables automated trading and resets the drawdown high-water mark to current equity. Re-enter your password to confirm.</p>
                <Field label="Password"><input className="input" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
                {user.totp_enabled && <Field label="Two-factor code"><input className="input" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} /></Field>}
                <ErrorNote error={err} />
                <button className="btn-success w-full" disabled={busy || !password} onClick={release}>Release emergency stop</button>
              </>
            ) : <p className="text-sm text-slate-400">Only an admin can release the emergency stop.</p>}
          </div>
        ) : (
          <div className="space-y-4">
            <p className="text-sm text-slate-400">Immediately halts every agent from placing new orders, cancels resting orders and pending approvals. Survives restarts until an admin releases it.</p>
            <Field label="Reason"><input className="input" value={reason} placeholder="e.g. unexpected volatility" onChange={(e) => setReason(e.target.value)} /></Field>
            <label className="flex items-center gap-3 rounded-xl border border-white/10 bg-white/[0.02] p-3 text-sm">
              <input type="checkbox" className="h-4 w-4 accent-rose-500" checked={flatten} onChange={(e) => setFlatten(e.target.checked)} />
              <span>Also <b>close all open positions</b> at market (flatten)</span>
            </label>
            <ErrorNote error={err} />
            <button className="btn-danger w-full py-3 text-base" disabled={busy} onClick={engage}><Octagon className="h-5 w-5" /> Engage emergency stop</button>
          </div>
        )}
      </Modal>
    </>
  );
}

function TopBar({ onMenu }: { onMenu: () => void }) {
  const connected = useLive((s) => s.connected);
  const account = useLive((s) => s.account);
  const health = useLive((s) => s.health);
  const unread = useLive((s) => s.unread);
  const trading = useLive((s) => s.trading);
  const navigate = useNavigate();
  const hTone = health?.status === "ok" ? "green" : health?.status === "critical" ? "red" : "amber";
  return (
    <header className="sticky top-0 z-30 border-b border-white/[0.06] bg-ink-950/75 pt-[var(--safe-top)] backdrop-blur-xl">
      <div className="flex h-14 items-center gap-2 px-3 sm:px-5">
        <button className="rounded-lg p-2 text-slate-300 hover:bg-white/5 lg:hidden" onClick={onMenu} aria-label="Menu"><Menu className="h-5 w-5" /></button>
        <div className="lg:hidden"><Logo compact /></div>
        <div className="hidden items-center gap-4 lg:flex">
          <div className="flex items-baseline gap-2">
            <span className="text-[11px] uppercase tracking-wider text-slate-500">Equity</span>
            <LiveNumber value={account?.equity} format={(v) => money(v)} className="text-base font-semibold text-slate-100" />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="text-[11px] uppercase tracking-wider text-slate-500">Today</span>
            <span className={cx("num text-sm font-semibold", signColor(account?.day_pnl))}>{money(account?.day_pnl, { sign: true })} <span className="text-xs">({pct(account?.day_pnl_pct)})</span></span>
          </div>
          {trading && <Badge tone={trading.mode === "autonomous" ? "violet" : trading.mode === "observe" ? "slate" : "cyan"}>mode: {trading.mode}</Badge>}
        </div>
        <div className="flex-1" />
        <SessionChips />
        <button onClick={() => navigate("/system")} className="hidden sm:inline-flex" title={health?.issues?.map((i) => `${i.component}: ${i.message}`).join("\n") || "healthy"}>
          <Badge tone={health ? hTone : "slate"} dot>{health ? health.status : "…"}</Badge>
        </button>
        <span title={connected ? "live stream connected" : "reconnecting…"} className={cx("rounded-lg p-2", connected ? "text-emerald-400" : "text-amber-400")}>
          {connected ? <Wifi className="h-4 w-4" /> : <WifiOff className="h-4 w-4 animate-pulse" />}
        </span>
        <button onClick={() => navigate("/approvals?tab=notifications")} className="relative rounded-lg p-2 text-slate-300 hover:bg-white/5" aria-label="Notifications">
          <Bell className="h-5 w-5" />
          {unread > 0 && <span className="absolute right-1 top-1 grid h-4 min-w-4 place-items-center rounded-full bg-cyan-400 px-1 text-[9px] font-bold text-ink-950">{unread > 99 ? "99+" : unread}</span>}
        </button>
        <EmergencyControl compact />
      </div>
    </header>
  );
}

function Toasts() {
  const toasts = useLive((s) => s.toasts);
  const dismiss = useLive((s) => s.dismissToast);
  const navigate = useNavigate();
  useEffect(() => {
    if (!toasts.length) return;
    const t = setTimeout(() => dismiss(toasts[toasts.length - 1].id), 7000);
    return () => clearTimeout(t);
  }, [toasts, dismiss]);
  return (
    <div className="pointer-events-none fixed right-3 top-[calc(4rem+var(--safe-top))] z-40 flex w-[min(360px,calc(100vw-24px))] flex-col gap-2">
      <AnimatePresence>
        {toasts.map((t) => (
          <motion.div key={t.id} layout initial={{ opacity: 0, x: 40 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: 40 }}
            className={cx("pointer-events-auto panel cursor-pointer p-3", t.severity === "critical" ? "border-rose-400/40" : t.severity === "warning" ? "border-amber-400/30" : "border-cyan-400/20")}
            onClick={() => { dismiss(t.id); if (t.data?.url) navigate(t.data.url); }}>
            <div className="flex items-start gap-2">
              {t.severity === "critical" ? <ShieldAlert className="mt-0.5 h-4 w-4 text-rose-400" /> : <Bell className="mt-0.5 h-4 w-4 text-cyan-300" />}
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-semibold text-slate-100">{t.title}</div>
                <div className="line-clamp-2 text-xs text-slate-400">{t.body}</div>
              </div>
              <button className="text-slate-500 hover:text-slate-200" onClick={(e) => { e.stopPropagation(); dismiss(t.id); }}><X className="h-4 w-4" /></button>
            </div>
          </motion.div>
        ))}
      </AnimatePresence>
    </div>
  );
}

function MobileNav() {
  const loc = useLocation();
  const pending = useLive((s) => s.pendingApprovals);
  const items = NAV.filter((n) => MOBILE.includes(n.to));
  return (
    <nav className="fixed inset-x-0 bottom-0 z-30 border-t border-white/[0.07] bg-ink-950/90 pb-[var(--safe-bottom)] backdrop-blur-xl lg:hidden">
      <div className="grid grid-cols-5">
        {items.map((n) => {
          const active = n.end ? loc.pathname === n.to : loc.pathname.startsWith(n.to);
          return (
            <NavLink key={n.to} to={n.to} end={n.end} className={cx("flex flex-col items-center gap-0.5 py-2 text-[10px]", active ? "text-cyan-300" : "text-slate-500")}>
              <n.icon className="h-5 w-5" />{n.label.split(" ")[0]}
            </NavLink>
          );
        })}
        <NavLink to="/approvals" className={({ isActive }) => cx("relative flex flex-col items-center gap-0.5 py-2 text-[10px]", isActive ? "text-cyan-300" : "text-slate-500")}>
          <ShieldCheck className="h-5 w-5" />Approvals
          {pending > 0 && <span className="absolute right-[30%] top-1 h-2 w-2 rounded-full bg-amber-400" />}
        </NavLink>
      </div>
    </nav>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  const [drawer, setDrawer] = useState(false);
  const user = useLive((s) => s.user);
  const emergency = useLive((s) => s.emergency);
  const runtime = useLive((s) => s.runtimeActive);
  const loc = useLocation();
  const logout = async () => { try { await post("/auth/logout"); } finally { location.href = "/login"; } };
  useEffect(() => { setDrawer(false); }, [loc.pathname]);
  return (
    <div className="app-bg app-grid min-h-full">
      <aside className="fixed inset-y-0 left-0 z-20 hidden w-60 flex-col border-r border-white/[0.06] bg-ink-950/60 p-4 backdrop-blur-xl lg:flex">
        <Logo />
        <div className="mt-6 flex-1 overflow-y-auto scroll-thin"><NavItems /></div>
        <div className="mt-4 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3 text-xs">
          <div className="flex items-center justify-between"><span className="text-slate-300">{user?.username}</span><Badge tone="cyan">{user?.role}</Badge></div>
          <div className="mt-1 text-slate-500">Paper &amp; sandbox only</div>
          <button onClick={logout} className="mt-2 flex items-center gap-1.5 text-slate-400 hover:text-slate-200"><LogOut className="h-3.5 w-3.5" /> Sign out</button>
        </div>
      </aside>
      <AnimatePresence>
        {drawer && (
          <motion.div className="fixed inset-0 z-40 bg-black/60 lg:hidden" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onClick={() => setDrawer(false)}>
            <motion.aside initial={{ x: -300 }} animate={{ x: 0 }} exit={{ x: -300 }} transition={{ type: "spring", stiffness: 380, damping: 36 }}
              className="h-full w-72 overflow-y-auto border-r border-white/10 bg-ink-900 p-4 pt-[calc(1rem+var(--safe-top))]" onClick={(e) => e.stopPropagation()}>
              <div className="mb-5 flex items-center justify-between"><Logo /><button onClick={() => setDrawer(false)} className="p-1 text-slate-400"><X className="h-5 w-5" /></button></div>
              <NavItems onNavigate={() => setDrawer(false)} />
              <button onClick={logout} className="btn-ghost mt-5 w-full"><LogOut className="h-4 w-4" /> Sign out ({user?.username})</button>
            </motion.aside>
          </motion.div>
        )}
      </AnimatePresence>
      <div className="relative z-10 lg:pl-60">
        <TopBar onMenu={() => setDrawer(true)} />
        {emergency.engaged && (
          <div className="border-b border-rose-400/30 bg-rose-500/15 px-4 py-2 text-center text-sm text-rose-100">
            <Octagon className="mr-1.5 inline h-4 w-4" /> Emergency stop engaged — {emergency.reason}. No new orders will be placed.
          </div>
        )}
        {!runtime && (
          <div className="border-b border-amber-400/30 bg-amber-500/10 px-4 py-2 text-center text-xs text-amber-200">
            Agent runtime is not active on this instance (another instance holds the runner lease, or agents are disabled).
          </div>
        )}
        <main className="mx-auto max-w-[1600px] px-3 pb-28 pt-4 sm:px-5 lg:pb-10">
          <AnimatePresence mode="wait">
            <motion.div key={loc.pathname} initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} transition={{ duration: 0.22 }}>
              {children}
            </motion.div>
          </AnimatePresence>
        </main>
      </div>
      <Toasts />
      <MobileNav />
      <VoiceDock />
    </div>
  );
}

export function PageHeader({ title, subtitle, actions, icon }: { title: string; subtitle?: ReactNode; actions?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold text-slate-50 sm:text-2xl">{icon}{title}</h1>
        {subtitle && <p className="mt-0.5 text-sm text-slate-500">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export const Crumb = ({ to, label }: { to: string; label: string }) => (
  <NavLink to={to} className="inline-flex items-center gap-1 text-xs text-slate-500 hover:text-slate-300">{label} <ChevronRight className="h-3 w-3" /></NavLink>
);

