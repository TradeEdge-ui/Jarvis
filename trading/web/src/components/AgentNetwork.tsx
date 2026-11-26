import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLive } from "../lib/store";
import { StatusDot } from "./ui";

const RING = ["research", "technical", "fundamental", "news", "sentiment", "strategy", "capital", "risk", "math",
  "execution", "pnl", "clock", "backtest", "monitor"];
const SHORT: Record<string, string> = {
  orchestrator: "ORCH", research: "RSCH", technical: "TECH", fundamental: "FUND", news: "NEWS", sentiment: "SENT",
  strategy: "STRAT", capital: "CAP", risk: "RISK", math: "MATH", execution: "EXEC", pnl: "P&L", clock: "CLOCK",
  backtest: "TEST", monitor: "MON",
};

interface Pulse { id: string; from: [number, number]; to: [number, number]; color: string }

export function AgentNetwork({ size = 420 }: { size?: number }) {
  const agents = useLive((s) => s.agents);
  const messages = useLive((s) => s.messages);
  const navigate = useNavigate();
  const [pulses, setPulses] = useState<Pulse[]>([]);
  const [hover, setHover] = useState<string | null>(null);
  const c = size / 2;
  const R = size * 0.38;
  const pos = useMemo(() => {
    const p: Record<string, [number, number]> = { orchestrator: [c, c] };
    RING.forEach((name, i) => {
      const a = (i / RING.length) * Math.PI * 2 - Math.PI / 2;
      p[name] = [c + R * Math.cos(a), c + R * Math.sin(a)];
    });
    return p;
  }, [c, R]);

  useEffect(() => {
    const m = messages[0];
    if (!m) return;
    const sender = m.sender.startsWith("user:") || m.sender === "assistant" ? null : m.sender;
    const from = sender && pos[sender] ? pos[sender] : [c, 6] as [number, number];
    const target = m.recipient && pos[m.recipient] ? pos[m.recipient] : m.kind === "event" ? pos.orchestrator : [c, 6] as [number, number];
    if (from[0] === target[0] && from[1] === target[1]) return;
    const color = m.kind === "request" ? "#22d3ee" : m.kind === "reply" ? "#a78bfa" : "#34d399";
    const p = { id: m.id, from, to: target, color };
    setPulses((ps) => [...ps.slice(-30), p]);
    const t = setTimeout(() => setPulses((ps) => ps.filter((x) => x.id !== p.id)), 1400);
    return () => clearTimeout(t);
  }, [messages, pos, c]);

  const nodes = ["orchestrator", ...RING];
  return (
    <div className="relative mx-auto w-full" style={{ maxWidth: size }}>
      <svg viewBox={`0 0 ${size} ${size}`} className="w-full">
        <defs>
          <radialGradient id="core" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#e879f9" stopOpacity="0.55" /><stop offset="100%" stopColor="#e879f9" stopOpacity="0" />
          </radialGradient>
        </defs>
        <circle cx={c} cy={c} r={R} fill="none" stroke="rgba(148,163,184,0.10)" strokeDasharray="2 6" />
        <circle cx={c} cy={c} r={R * 0.55} fill="none" stroke="rgba(34,211,238,0.06)" />
        <g className="origin-center animate-spin-slow" style={{ transformOrigin: `${c}px ${c}px` }}>
          <circle cx={c} cy={c} r={R * 0.75} fill="none" stroke="rgba(167,139,250,0.10)" strokeDasharray="1 12" />
        </g>
        {RING.map((n) => (
          <line key={n} x1={c} y1={c} x2={pos[n][0]} y2={pos[n][1]}
            stroke={hover === n ? (agents[n]?.color ?? "#22d3ee") : "rgba(148,163,184,0.09)"} strokeWidth={hover === n ? 1.4 : 1} />
        ))}
        <circle cx={c} cy={c} r={size * 0.16} fill="url(#core)" />
        <AnimatePresence>
          {pulses.map((p) => (
            <motion.circle key={p.id} r={3.2} fill={p.color} style={{ filter: `drop-shadow(0 0 6px ${p.color})` }}
              initial={{ cx: p.from[0], cy: p.from[1], opacity: 0 }} animate={{ cx: p.to[0], cy: p.to[1], opacity: [0, 1, 1, 0] }}
              exit={{ opacity: 0 }} transition={{ duration: 1.2, ease: "easeInOut" }} />
          ))}
        </AnimatePresence>
        {nodes.map((n) => {
          const a = agents[n];
          const [x, y] = pos[n];
          const r = n === "orchestrator" ? size * 0.075 : size * 0.05;
          const color = a?.color ?? "#64748b";
          const err = a?.status === "error";
          const busy = a?.status === "running" || a?.status === "processing";
          return (
            <g key={n} className="cursor-pointer" onClick={() => navigate(`/agents/${n}`)} onMouseEnter={() => setHover(n)} onMouseLeave={() => setHover(null)}>
              {busy && <circle cx={x} cy={y} r={r + 6} fill="none" stroke={color} strokeOpacity={0.5}><animate attributeName="r" from={r + 2} to={r + 12} dur="1.4s" repeatCount="indefinite" /><animate attributeName="stroke-opacity" from="0.6" to="0" dur="1.4s" repeatCount="indefinite" /></circle>}
              <circle cx={x} cy={y} r={r} fill="#0a0f1c" stroke={err ? "#fb7185" : color} strokeWidth={hover === n ? 2.4 : 1.6}
                style={{ filter: `drop-shadow(0 0 ${hover === n ? 12 : 6}px ${err ? "#fb7185" : color}55)` }} />
              <text x={x} y={y + 3.5} textAnchor="middle" fontSize={n === "orchestrator" ? 11 : 9} fontWeight={700} fill={err ? "#fda4af" : color} fontFamily="JetBrains Mono, monospace">{SHORT[n]}</text>
              {a?.paused && <text x={x} y={y + r + 12} textAnchor="middle" fontSize={8} fill="#fbbf24">PAUSED</text>}
            </g>
          );
        })}
      </svg>
      {hover && agents[hover] && (
        <div className="pointer-events-none absolute left-1/2 top-2 w-64 -translate-x-1/2 rounded-xl border border-white/10 bg-ink-900/95 p-3 text-xs shadow-xl">
          <div className="flex items-center gap-2 font-semibold text-slate-100"><StatusDot status={agents[hover].status} /> {agents[hover].title}</div>
          <div className="mt-1 line-clamp-3 text-slate-400">{agents[hover].last_activity ?? agents[hover].role}</div>
        </div>
      )}
    </div>
  );
}
