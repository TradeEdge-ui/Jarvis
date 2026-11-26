import { AnimatePresence, motion } from "framer-motion";
import { Check, Mic, MicOff, Send, Volume2, VolumeX, X } from "lucide-react";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { get, post } from "../lib/api";
import { createRecognition, micLevelStream, speak, speechRecognitionAvailable, stopSpeaking } from "../lib/device";
import { useLive } from "../lib/store";
import { Badge, cx } from "./ui";

export interface VoiceMsg { role: "user" | "assistant"; text: string; ts: number; intent?: string; source?: string; confirm?: { id: string; description: string; expires_in: number } | null }

const SPEAK_KEY = "jarvis.voice.speak";

export function useVoiceAssistant() {
  const [messages, setMessages] = useState<VoiceMsg[]>([]);
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [busy, setBusy] = useState(false);
  const [level, setLevel] = useState(0);
  const [speaking, setSpeaking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [voiceOut, setVoiceOut] = useState(() => { try { return localStorage.getItem(SPEAK_KEY) !== "0"; } catch { return true; } });
  const recRef = useRef<any>(null);
  const stopLevel = useRef<(() => void) | null>(null);
  const supported = speechRecognitionAvailable();

  useEffect(() => {
    get<{ messages: { role: "user" | "assistant"; text: string; ts: string; intent: string }[] }>("/voice/history?limit=30")
      .then((d) => setMessages(d.messages.map((m) => ({ ...m, ts: new Date(m.ts).getTime() }))))
      .catch(() => {});
  }, []);

  useEffect(() => { try { localStorage.setItem(SPEAK_KEY, voiceOut ? "1" : "0"); } catch { /* private mode */ } }, [voiceOut]);

  const say = useCallback((text: string) => {
    if (!voiceOut) return;
    setSpeaking(true);
    if (!speak(text, () => setSpeaking(false))) setSpeaking(false);
  }, [voiceOut]);

  const send = useCallback(async (text: string, channel: "voice" | "text" = "text") => {
    const t = text.trim();
    if (!t) return;
    setError(null);
    setMessages((m) => [...m, { role: "user", text: t, ts: Date.now() }]);
    setBusy(true);
    try {
      const r = await post<{ text: string; speak: string; intent: string; source: string; confirm?: VoiceMsg["confirm"] }>("/voice/command", { text: t, channel });
      setMessages((m) => [...m, { role: "assistant", text: r.text, ts: Date.now(), intent: r.intent, source: r.source, confirm: r.confirm ?? null }]);
      say(r.speak || r.text);
    } catch (e: any) {
      setMessages((m) => [...m, { role: "assistant", text: `Error: ${e.message}`, ts: Date.now() }]);
    } finally { setBusy(false); }
  }, [say]);

  const confirm = useCallback(async (id: string, accept: boolean) => {
    setBusy(true);
    try {
      const r = await post<{ text: string; speak: string; intent: string }>("/voice/confirm", { id, accept });
      setMessages((m) => [...m.map((x) => (x.confirm?.id === id ? { ...x, confirm: null } : x)), { role: "assistant", text: r.text, ts: Date.now(), intent: r.intent }]);
      say(r.speak || r.text);
    } catch (e: any) { setError(e.message); } finally { setBusy(false); }
  }, [say]);

  const stopListening = useCallback(() => {
    recRef.current?.stop?.();
    stopLevel.current?.();
    stopLevel.current = null;
    setLevel(0);
    setListening(false);
  }, []);

  const startListening = useCallback(async () => {
    setError(null);
    stopSpeaking();
    const rec = createRecognition();
    if (!rec) { setError("Speech recognition is not available in this browser — type instead (Chrome, Edge and Safari support voice)."); return; }
    recRef.current = rec;
    let finalText = "";
    rec.onresult = (e: any) => {
      let interimText = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) finalText += r[0].transcript; else interimText += r[0].transcript;
      }
      setInterim(finalText + interimText);
    };
    rec.onerror = (e: any) => { if (e.error !== "no-speech" && e.error !== "aborted") setError(`Microphone: ${e.error}`); };
    rec.onend = () => {
      stopLevel.current?.(); stopLevel.current = null; setLevel(0); setListening(false);
      const t = finalText.trim();
      setInterim("");
      if (t) send(t, "voice");
    };
    try {
      rec.start();
      setListening(true);
      try { stopLevel.current = await micLevelStream(setLevel); } catch { /* level meter is optional */ }
    } catch (e: any) { setError(e.message); setListening(false); }
  }, [send]);

  return { messages, listening, interim, busy, level, speaking, error, supported, voiceOut, setVoiceOut, send, confirm, startListening, stopListening };
}

export function VoiceOrb({ level, listening, busy, speaking, size = 180, onClick }: { level: number; listening: boolean; busy: boolean; speaking: boolean; size?: number; onClick?: () => void }) {
  const scale = 1 + (listening ? level * 0.35 : 0);
  const hue = listening ? "#22d3ee" : speaking ? "#a78bfa" : busy ? "#e879f9" : "#38bdf8";
  return (
    <button onClick={onClick} className="relative grid place-items-center rounded-full outline-none" style={{ width: size, height: size }} aria-label={listening ? "Stop listening" : "Start listening"}>
      <motion.div className="absolute inset-0 rounded-full" animate={{ scale: listening || speaking || busy ? [1, 1.08, 1] : 1, opacity: 0.6 }}
        transition={{ duration: 2.2, repeat: Infinity }} style={{ background: `radial-gradient(circle, ${hue}55 0%, transparent 65%)` }} />
      <motion.div className="absolute rounded-full border" style={{ inset: size * 0.12, borderColor: `${hue}66` }} animate={{ rotate: 360 }} transition={{ duration: busy ? 3 : 18, repeat: Infinity, ease: "linear" }}>
        <div className="absolute -top-1 left-1/2 h-2 w-2 -translate-x-1/2 rounded-full" style={{ background: hue, boxShadow: `0 0 12px ${hue}` }} />
      </motion.div>
      <motion.div className="relative grid place-items-center rounded-full" animate={{ scale }} transition={{ type: "spring", stiffness: 300, damping: 18 }}
        style={{ width: size * 0.5, height: size * 0.5, background: `radial-gradient(circle at 35% 30%, #ffffff40, ${hue}cc 45%, #0a0f1c 100%)`, boxShadow: `0 0 50px ${hue}88, inset 0 0 20px #ffffff30` }}>
        {listening ? <Mic className="h-8 w-8 text-white" /> : <Mic className="h-8 w-8 text-white/80" />}
      </motion.div>
    </button>
  );
}

export function MessageList({ messages, onConfirm, busy, compact }: { messages: VoiceMsg[]; onConfirm: (id: string, accept: boolean) => void; busy: boolean; compact?: boolean }) {
  const end = useRef<HTMLDivElement>(null);
  // block body: in current Chromium scrollIntoView returns a Promise, which React would treat as a cleanup
  useEffect(() => { void end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [messages.length]);
  return (
    <div className={cx("space-y-2.5 overflow-y-auto scroll-thin", compact ? "max-h-72" : "")}>
      {messages.length === 0 && <div className="py-6 text-center text-sm text-slate-500">Try “status report”, “what's my P&amp;L”, “analyse ethereum”, or “why did you buy bitcoin”.</div>}
      {messages.map((m, i) => (
        <motion.div key={i} initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} className={cx("flex", m.role === "user" ? "justify-end" : "justify-start")}>
          <div className={cx("max-w-[88%] rounded-2xl px-3.5 py-2 text-sm leading-relaxed", m.role === "user" ? "bg-cyan-400/15 text-cyan-50" : "border border-white/[0.07] bg-white/[0.03] text-slate-200")}>
            <div className="whitespace-pre-wrap">{m.text}</div>
            {m.role === "assistant" && m.source === "llm" && <div className="mt-1"><Badge tone="violet">Claude</Badge></div>}
            {m.confirm && (
              <div className="mt-2 flex gap-2">
                <button disabled={busy} onClick={() => onConfirm(m.confirm!.id, true)} className="btn-success py-1.5 text-xs"><Check className="h-3.5 w-3.5" /> Confirm</button>
                <button disabled={busy} onClick={() => onConfirm(m.confirm!.id, false)} className="btn-ghost py-1.5 text-xs"><X className="h-3.5 w-3.5" /> Cancel</button>
              </div>
            )}
          </div>
        </motion.div>
      ))}
      <div ref={end} />
    </div>
  );
}

export function VoiceInput({ v, placeholder }: { v: ReturnType<typeof useVoiceAssistant>; placeholder?: string }) {
  const [text, setText] = useState("");
  const submit = (e: FormEvent) => { e.preventDefault(); v.send(text); setText(""); };
  return (
    <form onSubmit={submit} className="flex items-center gap-2">
      <button type="button" onClick={v.listening ? v.stopListening : v.startListening}
        className={cx("grid h-10 w-10 shrink-0 place-items-center rounded-xl border transition", v.listening ? "border-cyan-300 bg-cyan-400/20 text-cyan-200 shadow-glow" : "border-white/10 bg-white/[0.03] text-slate-300 hover:text-cyan-200")}
        aria-label="Push to talk" title={v.supported ? "Push to talk" : "Voice input not supported in this browser"}>
        {v.listening ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
      </button>
      <input className="input h-10" value={v.listening ? v.interim || "Listening…" : text} onChange={(e) => setText(e.target.value)} placeholder={placeholder ?? "Ask JARVIS or give a command…"} disabled={v.listening} />
      <button type="submit" className="btn-primary h-10 shrink-0 px-3" disabled={v.busy || !text.trim()} aria-label="Send"><Send className="h-4 w-4" /></button>
      <button type="button" onClick={() => v.setVoiceOut(!v.voiceOut)} className="grid h-10 w-10 shrink-0 place-items-center rounded-xl border border-white/10 text-slate-400 hover:text-slate-200" aria-label="Toggle spoken replies">
        {v.voiceOut ? <Volume2 className="h-4 w-4" /> : <VolumeX className="h-4 w-4" />}
      </button>
    </form>
  );
}

/** Floating assistant available on every page (hidden on the full Voice page). */
export function VoiceDock() {
  const [open, setOpen] = useState(false);
  const loc = useLocation();
  const pending = useLive((s) => s.pendingApprovals);
  const v = useVoiceAssistant();
  if (loc.pathname === "/voice") return null;
  return (
    <>
      <motion.button onClick={() => setOpen((o) => !o)} whileTap={{ scale: 0.92 }}
        className="fixed bottom-[calc(4.5rem+var(--safe-bottom))] right-4 z-40 grid h-14 w-14 place-items-center rounded-full border border-cyan-300/40 bg-gradient-to-br from-cyan-400/90 to-violet-500/90 text-white shadow-glow lg:bottom-6 lg:right-6"
        aria-label="Open voice assistant">
        <span className="absolute inset-0 rounded-full animate-pulse-ring bg-cyan-400/30" />
        <Mic className="relative h-6 w-6" />
        {pending > 0 && <span className="absolute -right-0.5 -top-0.5 grid h-5 w-5 place-items-center rounded-full bg-amber-400 text-[10px] font-bold text-ink-950">{pending}</span>}
      </motion.button>
      <AnimatePresence>
        {open && (
          <motion.div initial={{ opacity: 0, y: 20, scale: 0.97 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 16 }}
            className="panel fixed bottom-[calc(9rem+var(--safe-bottom))] right-3 z-40 w-[min(420px,calc(100vw-24px))] p-3 lg:bottom-24 lg:right-6">
            <div className="mb-2 flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-100"><span className="h-2 w-2 rounded-full bg-cyan-400 shadow-glow" /> JARVIS assistant</div>
              <button onClick={() => setOpen(false)} className="text-slate-500 hover:text-slate-200" aria-label="Close"><X className="h-4 w-4" /></button>
            </div>
            <MessageList messages={v.messages.slice(-12)} onConfirm={v.confirm} busy={v.busy} compact />
            {v.error && <div className="mt-2 text-xs text-rose-300">{v.error}</div>}
            <div className="mt-2"><VoiceInput v={v} /></div>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  );
}
