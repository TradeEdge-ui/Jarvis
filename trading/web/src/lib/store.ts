import { create } from "zustand";
import type {
  Account, AgentInfo, AgentLogEvent, AgentMessageEvent, ClockData, Emergency, Health, Mood, NotificationItem, Position,
  Quote, ResearchScan, TechSnapshot, User,
} from "./types";

type CandleListener = (c: [number, number, number, number, number, number]) => void;

interface DecisionEvent { id: number; ts: string; symbol: string; action: string; status: string; strategy: string | null; confidence: number; score: number; entry_price: number | null; stop_loss: number | null; take_profit: number | null; quantity: number | null; approval_id: number | null; mode: string }

export interface LiveState {
  user: User | null;
  connected: boolean;
  lastMessageAt: number;
  account: Account | null;
  positions: Position[];
  agents: Record<string, AgentInfo>;
  quotes: Record<string, Quote>;
  quoteDir: Record<string, 1 | -1 | 0>;
  health: Health | null;
  emergency: Emergency;
  trading: { mode: string; trading_enabled: boolean; watchlist: string[]; timeframe: string; trend_timeframe: string; execution_venue: string } | null;
  clock: ClockData | null;
  research: ResearchScan | null;
  technical: Record<string, TechSnapshot>;
  mood: Mood | null;
  briefing: { text: string; narrated: string | null; ts: string } | null;
  logs: AgentLogEvent[];
  messages: AgentMessageEvent[];
  decisions: DecisionEvent[];
  notifications: NotificationItem[];
  toasts: NotificationItem[];
  unread: number;
  pendingApprovals: number;
  llm: boolean;
  runtimeActive: boolean;
  approvalsVersion: number;
  ordersVersion: number;
  setUser: (u: User | null) => void;
  setConnected: (c: boolean) => void;
  dismissToast: (id: number) => void;
  markAllRead: () => void;
  apply: (topic: string, data: any) => void;
}

const candleListeners = new Map<string, Set<CandleListener>>();
export function onCandle(symbol: string, tf: string, fn: CandleListener) {
  const k = `${symbol}:${tf}`;
  if (!candleListeners.has(k)) candleListeners.set(k, new Set());
  candleListeners.get(k)!.add(fn);
  return () => { candleListeners.get(k)?.delete(fn); };
}

const ring = <T,>(arr: T[], item: T, max: number) => {
  const out = [item, ...arr];
  return out.length > max ? out.slice(0, max) : out;
};

export const useLive = create<LiveState>((set, get) => ({
  user: null, connected: false, lastMessageAt: 0, account: null, positions: [], agents: {}, quotes: {}, quoteDir: {},
  health: null, emergency: { engaged: false, reason: null, engaged_by: null, engaged_at: null, flatten: false },
  trading: null, clock: null, research: null, technical: {}, mood: null, briefing: null, logs: [], messages: [],
  decisions: [], notifications: [], toasts: [], unread: 0, pendingApprovals: 0, llm: false, runtimeActive: false,
  approvalsVersion: 0, ordersVersion: 0,
  setUser: (u) => set({ user: u }),
  setConnected: (c) => set({ connected: c }),
  dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
  markAllRead: () => set({ unread: 0 }),
  apply: (topic, data) => {
    const s = get();
    const patch: Partial<LiveState> = { lastMessageAt: Date.now() };
    switch (topic) {
      case "snapshot": {
        const agents: Record<string, AgentInfo> = {};
        for (const a of data.agents ?? []) agents[a.name] = a;
        Object.assign(patch, {
          account: data.account, positions: data.positions ?? [], agents, quotes: data.quotes ?? {}, health: data.health,
          emergency: data.emergency, trading: data.trading, clock: data.clock, research: data.research,
          technical: data.technical ?? {}, mood: data.mood, briefing: data.briefing, unread: data.unread_notifications ?? 0,
          pendingApprovals: data.pending_approvals ?? 0, llm: !!data.llm, runtimeActive: !!data.runtime_active,
          logs: s.logs.length ? s.logs : (data.logs ?? []),
        });
        break;
      }
      case "quote": {
        const prev = s.quotes[data.symbol];
        const dir = prev ? (data.mid > prev.mid ? 1 : data.mid < prev.mid ? -1 : s.quoteDir[data.symbol] ?? 0) : 0;
        patch.quotes = { ...s.quotes, [data.symbol]: data };
        patch.quoteDir = { ...s.quoteDir, [data.symbol]: dir as 1 | -1 | 0 };
        break;
      }
      case "candle": {
        candleListeners.get(`${data.symbol}:${data.timeframe}`)?.forEach((fn) => fn(data.candle));
        return;
      }
      case "account": patch.account = { ...(s.account ?? {}), ...data } as Account; break;
      case "positions": patch.positions = data.positions ?? []; break;
      case "agent.status": {
        const agents = { ...s.agents };
        for (const a of data.agents ?? []) agents[a.name] = { ...(agents[a.name] ?? {}), ...a };
        patch.agents = agents;
        break;
      }
      case "agent.log": {
        patch.logs = ring(s.logs, data, 300);
        const a = s.agents[data.agent];
        if (a) patch.agents = { ...s.agents, [data.agent]: { ...a, last_activity: data.message, last_heartbeat: Date.now() / 1000 } };
        break;
      }
      case "agent.message": patch.messages = ring(s.messages, data, 200); break;
      case "system.health": patch.health = data; break;
      case "emergency": patch.emergency = data; break;
      case "clock": patch.clock = data; break;
      case "research": patch.research = data; break;
      case "technical": patch.technical = data.latest ?? {}; break;
      case "sentiment": patch.mood = data; break;
      case "briefing": patch.briefing = data; break;
      case "decision": patch.decisions = ring(s.decisions.filter((d) => d.id !== data.id), data, 60); break;
      case "notification":
        patch.notifications = ring(s.notifications, data, 80);
        patch.unread = s.unread + 1;
        if (data.severity !== "info" || data.category === "approval" || data.category === "trade")
          patch.toasts = ring(s.toasts, data, 4);
        break;
      case "approval":
        patch.approvalsVersion = s.approvalsVersion + 1;
        if (data.status === "pending") patch.pendingApprovals = s.pendingApprovals + 1;
        else if (data.status) patch.pendingApprovals = Math.max(0, s.pendingApprovals - (data.status !== "pending" ? 1 : 0));
        break;
      case "order": case "fill": patch.ordersVersion = s.ordersVersion + 1; break;
      case "settings":
        if (data.key === "trading" && data.value) {
          const v = data.value;
          patch.trading = { mode: v.mode, trading_enabled: v.trading_enabled, watchlist: v.watchlist, timeframe: v.timeframe, trend_timeframe: v.trend_timeframe, execution_venue: v.execution_venue };
        }
        break;
      default: return;
    }
    set(patch);
  },
}));
