import { Mic } from "lucide-react";
import { PageHeader } from "../components/Layout";
import { Badge, Panel } from "../components/ui";
import { MessageList, VoiceInput, VoiceOrb, useVoiceAssistant } from "../components/Voice";
import { useLive } from "../lib/store";

const SUGGESTIONS = ["Status report", "What's my P&L today?", "Show open positions", "Analyse bitcoin", "Why did you make the last decision?",
  "Any pending approvals?", "What's the economic calendar?", "Is the stock market open?", "What is the risk agent doing?", "Backtest EMA trend on ethereum"];

export default function VoicePage() {
  const v = useVoiceAssistant();
  const llm = useLive((s) => s.llm);
  return (
    <div className="space-y-4">
      <PageHeader title="Voice assistant" icon={<Mic className="h-6 w-6 text-cyan-300" />}
        subtitle={<>Talk to JARVIS. {llm ? <Badge tone="violet">Claude connected</Badge> : <Badge>deterministic mode — set ANTHROPIC_API_KEY for free-form conversation</Badge>}</>} />
      <div className="grid gap-4 xl:grid-cols-5">
        <Panel className="xl:col-span-2" bodyClass="flex flex-col items-center gap-5 py-8">
          <VoiceOrb level={v.level} listening={v.listening} busy={v.busy} speaking={v.speaking} size={220} onClick={v.listening ? v.stopListening : v.startListening} />
          <div className="min-h-[3rem] max-w-sm text-center">
            <div className="text-sm font-medium text-slate-200">{v.listening ? "Listening…" : v.busy ? "Thinking…" : v.speaking ? "Speaking…" : "Tap the orb and speak"}</div>
            {v.interim && <div className="mt-1 text-sm text-cyan-200">“{v.interim}”</div>}
            {v.error && <div className="mt-1 text-xs text-rose-300">{v.error}</div>}
            {!v.supported && <div className="mt-1 text-xs text-amber-300">Voice input needs Chrome, Edge or Safari. You can still type below.</div>}
          </div>
          <div className="flex flex-wrap justify-center gap-2">
            {SUGGESTIONS.map((s) => <button key={s} onClick={() => v.send(s)} className="chip border-white/10 bg-white/[0.03] text-slate-300 hover:border-cyan-400/40 hover:text-cyan-200">{s}</button>)}
          </div>
          <p className="max-w-sm text-center text-[11px] text-slate-500">Commands that change the system (emergency stop, approvals, mode, agents, closing positions) always ask you to confirm. Releasing the emergency stop is only possible in the Command Center with your password.</p>
        </Panel>
        <Panel className="xl:col-span-3" title="Conversation" bodyClass="flex h-[640px] flex-col gap-3 p-4">
          <div className="flex-1 overflow-y-auto scroll-thin"><MessageList messages={v.messages} onConfirm={v.confirm} busy={v.busy} /></div>
          <VoiceInput v={v} />
        </Panel>
      </div>
    </div>
  );
}
