import { motion } from "framer-motion";
import { Bot } from "lucide-react";
import { Link } from "react-router-dom";
import { AgentNetwork } from "../components/AgentNetwork";
import { PageHeader } from "../components/Layout";
import { Badge, Panel, StatusDot, cx } from "../components/ui";
import { ago, duration } from "../lib/format";
import { useLive } from "../lib/store";

const ORDER = ["orchestrator", "research", "technical", "fundamental", "news", "sentiment", "strategy", "execution", "risk",
  "capital", "pnl", "math", "clock", "backtest", "monitor"];

export default function Agents() {
  const agents = useLive((s) => s.agents);
  const list = ORDER.map((n) => agents[n]).filter(Boolean);
  return (
    <div className="space-y-4">
      <PageHeader title="Agents" icon={<Bot className="h-6 w-6 text-cyan-300" />}
        subtitle="Fifteen specialised agents, each with its own loop, inbox, persistent memory and activity log." />
      <div className="grid gap-4 xl:grid-cols-3">
        <Panel title="Communication network" className="xl:row-span-2"><AgentNetwork size={420} /></Panel>
        <div className="grid gap-3 sm:grid-cols-2 xl:col-span-2">
          {list.map((a, i) => (
            <motion.div key={a.name} initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * 0.02 }}>
              <Link to={`/agents/${a.name}`} className="panel panel-hover block p-4">
                <div className="flex items-start gap-3">
                  <div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl border" style={{ borderColor: `${a.color}55`, background: `${a.color}14`, boxShadow: `0 0 18px -6px ${a.color}` }}>
                    <span className="font-mono text-[11px] font-bold" style={{ color: a.color }}>{a.name.slice(0, 4).toUpperCase()}</span>
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate font-semibold text-slate-100">{a.title}</span>
                      <StatusDot status={a.paused ? "paused" : a.status} />
                    </div>
                    <div className="mt-0.5 line-clamp-2 text-xs text-slate-500">{a.role}</div>
                  </div>
                </div>
                <div className="mt-3 line-clamp-2 min-h-[2.5em] text-xs text-slate-300">{a.last_activity ?? "No activity yet."}</div>
                <div className="mt-3 flex flex-wrap items-center gap-1.5 text-[10px]">
                  <Badge tone={a.paused ? "amber" : a.status === "error" ? "red" : "green"}>{a.paused ? "paused" : a.status}</Badge>
                  <Badge>{a.interval ? `every ${duration(a.interval)}` : "on demand"}</Badge>
                  <Badge>{a.run_count} cycles · {a.handled} msgs</Badge>
                  {a.error_count > 0 && <Badge tone="red">{a.error_count} errors</Badge>}
                  <span className={cx("ml-auto text-slate-500")}>♥ {a.last_heartbeat ? ago(a.last_heartbeat) : "—"}</span>
                </div>
              </Link>
            </motion.div>
          ))}
        </div>
      </div>
    </div>
  );
}
