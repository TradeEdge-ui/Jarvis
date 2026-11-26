import { motion } from "framer-motion";
import { BrainCircuit, KeyRound, ShieldCheck } from "lucide-react";
import { FormEvent, useEffect, useState } from "react";
import { ErrorNote, Field, Spinner } from "../components/ui";
import { ApiError, get, post } from "../lib/api";
import type { User } from "../lib/types";

export default function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [needsSetup, setNeedsSetup] = useState<boolean | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [token, setToken] = useState("");
  const [code, setCode] = useState("");
  const [needCode, setNeedCode] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);

  useEffect(() => { get<{ needs_setup: boolean }>("/auth/setup-status").then((d) => setNeedsSetup(d.needs_setup)).catch(() => setNeedsSetup(false)); }, []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(null);
    try {
      if (needsSetup) {
        const r = await post<{ user: User }>("/auth/setup", { setup_token: token, username, password });
        onLogin(r.user);
      } else {
        const r = await post<{ user: User }>("/auth/login", { username, password, totp_code: code || null });
        onLogin(r.user);
      }
    } catch (e) {
      if (e instanceof ApiError && e.message.includes("two-factor code required")) { setNeedCode(true); setErr(null); }
      else setErr(e);
    } finally { setBusy(false); }
  };

  return (
    <div className="app-bg app-grid flex min-h-full items-center justify-center p-4">
      <motion.div initial={{ opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} className="panel relative z-10 w-full max-w-sm p-6">
        <div className="mb-6 flex flex-col items-center text-center">
          <div className="relative mb-3 grid h-16 w-16 place-items-center rounded-2xl border border-cyan-400/30 bg-cyan-400/10 shadow-glow">
            <span className="absolute inset-0 rounded-2xl animate-pulse-ring bg-cyan-400/20" />
            <BrainCircuit className="relative h-8 w-8 text-cyan-300" />
          </div>
          <h1 className="text-lg font-bold tracking-[0.3em] text-slate-50 glow-text">JARVIS</h1>
          <p className="mt-1 text-xs uppercase tracking-[0.18em] text-slate-500">Multi-agent trading command center</p>
        </div>
        {needsSetup === null ? <div className="flex justify-center py-6"><Spinner /></div> : (
          <form onSubmit={submit} className="space-y-3.5">
            {needsSetup && (
              <div className="rounded-xl border border-cyan-400/25 bg-cyan-400/[0.06] p-3 text-xs text-cyan-100">
                <KeyRound className="mb-1 h-4 w-4" />
                First run: create the admin account. The one-time setup token is printed in the server log and saved to <code>data/setup-token.txt</code>.
              </div>
            )}
            {needsSetup && <Field label="Setup token"><input className="input" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" required /></Field>}
            <Field label="Username"><input className="input" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required autoFocus /></Field>
            <Field label="Password" hint={needsSetup ? "At least 12 characters." : undefined}>
              <input className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete={needsSetup ? "new-password" : "current-password"} required />
            </Field>
            {needCode && (
              <Field label="Two-factor code"><input className="input tracking-[0.4em]" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="one-time-code" autoFocus /></Field>
            )}
            <ErrorNote error={err} />
            <button className="btn-primary w-full py-2.5" disabled={busy}>{busy ? <Spinner /> : <ShieldCheck className="h-4 w-4" />}{needsSetup ? "Create admin & sign in" : "Sign in"}</button>
            <p className="pt-1 text-center text-[11px] text-slate-600">Paper trading and broker sandboxes only — no real money is ever at risk.</p>
          </form>
        )}
      </motion.div>
    </div>
  );
}
