import clsx from "clsx";
import { AnimatePresence, motion } from "framer-motion";
import { Loader2, X } from "lucide-react";
import { ReactNode, useEffect, useRef, useState } from "react";

export const cx = clsx;

export function Panel({ title, action, children, className, bodyClass, glow }: {
  title?: ReactNode; action?: ReactNode; children: ReactNode; className?: string; bodyClass?: string; glow?: string;
}) {
  return (
    <motion.section layout="position" initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.35, ease: [0.2, 0.7, 0.2, 1] }} className={cx("panel", className)}>
      {glow && <div className="pointer-events-none absolute -inset-px rounded-2xl opacity-60" style={{ boxShadow: `0 0 40px -18px ${glow}` }} />}
      {(title || action) && (
        <header className="flex items-center justify-between gap-3 px-4 pt-3.5">
          <h2 className="panel-title">{title}</h2>
          {action}
        </header>
      )}
      <div className={cx("p-4", bodyClass)}>{children}</div>
    </motion.section>
  );
}

export function Stat({ label, value, sub, tone, icon, big }: {
  label: string; value: ReactNode; sub?: ReactNode; tone?: string; icon?: ReactNode; big?: boolean;
}) {
  return (
    <div className="min-w-0">
      <div className="flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-[0.12em] text-slate-500">
        {icon}{label}
      </div>
      <div className={cx("num mt-1 truncate font-semibold", big ? "text-2xl sm:text-3xl" : "text-lg", tone ?? "text-slate-100")}>{value}</div>
      {sub && <div className="mt-0.5 truncate text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

const TONES: Record<string, string> = {
  cyan: "border-cyan-400/30 bg-cyan-400/10 text-cyan-300",
  green: "border-emerald-400/30 bg-emerald-400/10 text-emerald-300",
  red: "border-rose-400/30 bg-rose-500/10 text-rose-300",
  amber: "border-amber-400/30 bg-amber-400/10 text-amber-300",
  violet: "border-violet-400/30 bg-violet-400/10 text-violet-300",
  slate: "border-white/10 bg-white/[0.04] text-slate-300",
};
export function Badge({ tone = "slate", children, dot, className }: { tone?: keyof typeof TONES | string; children: ReactNode; dot?: boolean; className?: string }) {
  return (
    <span className={cx("chip", TONES[tone] ?? TONES.slate, className)}>
      {dot && <span className="h-1.5 w-1.5 rounded-full bg-current" />}
      {children}
    </span>
  );
}

export function statusTone(status: string): string {
  if (["executed", "filled", "ok", "approved", "done", "streaming", "idle", "running", "processing", "closed"].includes(status)) return "green";
  if (["awaiting_approval", "pending", "submitted", "queued", "accepted", "degraded", "polling", "reconnecting", "open", "signal_only"].includes(status)) return "amber";
  if (status.startsWith("rejected") || ["failed", "execution_failed", "error", "critical", "expired", "cancelled", "approval_invalidated", "paused"].includes(status)) return "red";
  if (status === "hold") return "slate";
  return "cyan";
}

export function StatusDot({ status, size = 8 }: { status: string; size?: number }) {
  const color = { green: "#34d399", amber: "#fbbf24", red: "#fb7185", slate: "#64748b", cyan: "#22d3ee" }[statusTone(status)] ?? "#64748b";
  const active = ["running", "processing", "streaming"].includes(status);
  return (
    <span className="relative inline-flex" style={{ width: size, height: size }}>
      {active && <span className="absolute inset-0 rounded-full animate-pulse-ring" style={{ background: color }} />}
      <span className="relative rounded-full" style={{ width: size, height: size, background: color, boxShadow: `0 0 10px ${color}` }} />
    </span>
  );
}

export function Spinner({ className }: { className?: string }) {
  return <Loader2 className={cx("h-4 w-4 animate-spin", className)} />;
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cx("skeleton rounded-lg", className)} />;
}

export function Empty({ icon, title, hint }: { icon?: ReactNode; title: string; hint?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 py-10 text-center">
      {icon && <div className="text-slate-600">{icon}</div>}
      <div className="text-sm font-medium text-slate-300">{title}</div>
      {hint && <div className="max-w-sm text-xs text-slate-500">{hint}</div>}
    </div>
  );
}

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { id: T; label: ReactNode }[]; value: T; onChange: (v: T) => void }) {
  return (
    <div className="flex gap-1 overflow-x-auto rounded-xl border border-white/[0.07] bg-ink-900/70 p-1 scroll-thin">
      {tabs.map((t) => (
        <button key={t.id} onClick={() => onChange(t.id)}
          className={cx("relative whitespace-nowrap rounded-lg px-3 py-1.5 text-sm transition",
            value === t.id ? "text-ink-950" : "text-slate-400 hover:text-slate-200")}>
          {value === t.id && <motion.span layoutId={`tab-${tabs.map((x) => x.id).join()}`} className="absolute inset-0 rounded-lg bg-cyan-400" transition={{ type: "spring", stiffness: 420, damping: 34 }} />}
          <span className="relative">{t.label}</span>
        </button>
      ))}
    </div>
  );
}

export function Modal({ open, onClose, title, children, wide }: { open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    if (open) window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [open, onClose]);
  return (
    <AnimatePresence>
      {open && (
        <motion.div className="fixed inset-0 z-50 flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4"
          initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onClick={onClose}>
          <motion.div role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}
            initial={{ y: 40, opacity: 0, scale: 0.98 }} animate={{ y: 0, opacity: 1, scale: 1 }} exit={{ y: 30, opacity: 0 }}
            transition={{ type: "spring", stiffness: 380, damping: 32 }}
            className={cx("panel max-h-[92vh] w-full overflow-y-auto rounded-b-none sm:rounded-2xl scroll-thin", wide ? "sm:max-w-3xl" : "sm:max-w-md")}>
            <div className="flex items-center justify-between border-b border-white/[0.06] px-5 py-3.5">
              <h3 className="text-base font-semibold text-slate-100">{title}</h3>
              <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-white/5 hover:text-slate-200" aria-label="Close"><X className="h-5 w-5" /></button>
            </div>
            <div className="p-5 pb-[calc(1.25rem+var(--safe-bottom))]">{children}</div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/** Number that flashes green/red when it changes. */
export function LiveNumber({ value, format, className }: { value: number | null | undefined; format: (v: number | null | undefined) => string; className?: string }) {
  const prev = useRef<number | null | undefined>(value);
  const [flash, setFlash] = useState<"" | "up" | "down">("");
  useEffect(() => {
    if (prev.current !== undefined && prev.current !== null && value !== null && value !== undefined && value !== prev.current) {
      setFlash(value > prev.current ? "up" : "down");
      const t = setTimeout(() => setFlash(""), 900);
      prev.current = value;
      return () => clearTimeout(t);
    }
    prev.current = value;
  }, [value]);
  return <span className={cx("num rounded px-0.5", flash === "up" && "animate-flash-up", flash === "down" && "animate-flash-down", className)}>{format(value)}</span>;
}

export function Bar({ value, max = 1, tone = "#22d3ee", className }: { value: number; max?: number; tone?: string; className?: string }) {
  const w = Math.max(0, Math.min(100, (value / max) * 100));
  return (
    <div className={cx("h-1.5 w-full overflow-hidden rounded-full bg-white/[0.06]", className)}>
      <motion.div className="h-full rounded-full" style={{ background: tone, boxShadow: `0 0 12px ${tone}` }} initial={{ width: 0 }} animate={{ width: `${w}%` }} transition={{ duration: 0.6 }} />
    </div>
  );
}

/** Score in [-1,1] as a centred bar. */
export function ScoreBar({ score, className }: { score: number | null | undefined; className?: string }) {
  const s = Math.max(-1, Math.min(1, score ?? 0));
  const color = s > 0.05 ? "#34d399" : s < -0.05 ? "#fb7185" : "#64748b";
  return (
    <div className={cx("relative h-1.5 w-full rounded-full bg-white/[0.06]", className)}>
      <div className="absolute left-1/2 top-[-2px] h-[10px] w-px bg-white/20" />
      <motion.div className="absolute top-0 h-full rounded-full" style={{ background: color, left: s >= 0 ? "50%" : undefined, right: s < 0 ? "50%" : undefined }}
        initial={{ width: 0 }} animate={{ width: `${Math.abs(s) * 50}%` }} transition={{ duration: 0.5 }} />
    </div>
  );
}

export function Sparkline({ values, width = 96, height = 28, color }: { values: number[]; width?: number; height?: number; color?: string }) {
  if (!values || values.length < 2) return <svg width={width} height={height} />;
  const min = Math.min(...values), max = Math.max(...values);
  const r = max - min || 1;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * width},${height - ((v - min) / r) * (height - 4) - 2}`).join(" ");
  const c = color ?? (values[values.length - 1] >= values[0] ? "#34d399" : "#fb7185");
  const id = `sg${Math.round(values[0] * 1000) % 100000}${values.length}`;
  return (
    <svg width={width} height={height} className="overflow-visible">
      <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={c} stopOpacity="0.35" /><stop offset="100%" stopColor={c} stopOpacity="0" /></linearGradient></defs>
      <polygon points={`0,${height} ${pts} ${width},${height}`} fill={`url(#${id})`} />
      <polyline points={pts} fill="none" stroke={c} strokeWidth="1.5" strokeLinejoin="round" />
    </svg>
  );
}

export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  return <div className="rounded-xl border border-rose-400/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-200">{(error as Error).message ?? String(error)}</div>;
}

export function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: ReactNode }) {
  return (
    <label className="block">
      <span className="label">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-[11px] text-slate-500">{hint}</span>}
    </label>
  );
}
