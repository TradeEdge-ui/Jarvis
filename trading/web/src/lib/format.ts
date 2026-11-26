export function price(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  const a = Math.abs(x);
  const d = a >= 100 ? 2 : a >= 1 ? 4 : a >= 0.01 ? 6 : 8;
  return x.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}

export function money(x: number | null | undefined, opts: { sign?: boolean; compact?: boolean; currency?: string } = {}): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  const cur = opts.currency ?? "USD";
  const s = new Intl.NumberFormat("en-US", {
    style: "currency", currency: cur, notation: opts.compact && Math.abs(x) >= 1e5 ? "compact" : "standard",
    minimumFractionDigits: opts.compact && Math.abs(x) >= 1e5 ? 1 : 2, maximumFractionDigits: 2,
  }).format(Math.abs(x));
  if (opts.sign) return (x > 0 ? "+" : x < 0 ? "−" : "") + s;
  return x < 0 ? "−" + s : s;
}

export function pct(x: number | null | undefined, digits = 2, sign = true): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  return `${sign && x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(digits)}%`;
}

export function num(x: number | null | undefined, digits = 2): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  return x.toLocaleString("en-US", { maximumFractionDigits: digits });
}

export function qty(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  return Math.abs(x) >= 1000 ? x.toLocaleString("en-US", { maximumFractionDigits: 2 }) : `${+x.toPrecision(8)}`;
}

export function toDate(t: number | string | null | undefined): Date | null {
  if (t === null || t === undefined || t === "") return null;
  if (typeof t === "number") return new Date(t < 1e12 ? t * 1000 : t);
  const d = new Date(t);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function ago(t: number | string | null | undefined): string {
  const d = toDate(t);
  if (!d) return "—";
  const s = Math.round((Date.now() - d.getTime()) / 1000);
  if (s < 5) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function until(t: string | number | null | undefined): string {
  const d = toDate(t);
  if (!d) return "—";
  let s = Math.round((d.getTime() - Date.now()) / 1000);
  if (s <= 0) return "now";
  const days = Math.floor(s / 86400); s -= days * 86400;
  const h = Math.floor(s / 3600); s -= h * 3600;
  const m = Math.floor(s / 60);
  return days ? `${days}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

let displayTz: string | undefined;
export const setDisplayTimezone = (tz?: string) => { displayTz = tz && tz !== "UTC" ? tz : undefined; };

export function dt(t: number | string | null | undefined, withDate = true): string {
  const d = toDate(t);
  if (!d) return "—";
  return d.toLocaleString(undefined, {
    timeZone: displayTz, hour: "2-digit", minute: "2-digit", ...(withDate ? { month: "short", day: "numeric" } : {}),
  });
}

export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  if (seconds < 86400) return `${(seconds / 3600).toFixed(1)}h`;
  return `${(seconds / 86400).toFixed(1)}d`;
}

export const signColor = (x: number | null | undefined) =>
  x === null || x === undefined || x === 0 ? "text-slate-300" : x > 0 ? "text-emerald-400" : "text-rose-400";
