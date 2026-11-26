import { get, post } from "./api";

// ---------------------------------------------------------------------------- service worker & push
export async function registerServiceWorker(): Promise<ServiceWorkerRegistration | null> {
  if (!("serviceWorker" in navigator)) return null;
  try {
    return await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  } catch {
    return null;
  }
}

function urlBase64ToUint8Array(base64: string): Uint8Array {
  const padding = "=".repeat((4 - (base64.length % 4)) % 4);
  const raw = atob((base64 + padding).replace(/-/g, "+").replace(/_/g, "/"));
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

export function pushSupport(): { supported: boolean; reason?: string } {
  if (!("serviceWorker" in navigator)) return { supported: false, reason: "Service workers are not available in this browser." };
  if (!("PushManager" in window)) return { supported: false, reason: "Push is not supported here. On iPhone, add JARVIS to the Home Screen first (iOS 16.4+)." };
  if (!window.isSecureContext) return { supported: false, reason: "Push requires HTTPS (or localhost)." };
  return { supported: true };
}

export async function currentSubscription(): Promise<PushSubscription | null> {
  if (!pushSupport().supported) return null;
  const reg = await navigator.serviceWorker.ready;
  return reg.pushManager.getSubscription();
}

export async function enablePush(): Promise<void> {
  const s = pushSupport();
  if (!s.supported) throw new Error(s.reason);
  const perm = await Notification.requestPermission();
  if (perm !== "granted") throw new Error("Notification permission was not granted.");
  const { public_key } = await get<{ public_key: string }>("/push/public-key");
  const reg = await navigator.serviceWorker.ready;
  let sub = await reg.pushManager.getSubscription();
  if (!sub) {
    sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlBase64ToUint8Array(public_key) as BufferSource });
  }
  const json = sub.toJSON();
  await post("/push/subscribe", { endpoint: json.endpoint, keys: json.keys });
}

export async function disablePush(): Promise<void> {
  const sub = await currentSubscription();
  if (sub) {
    await post("/push/unsubscribe", { endpoint: sub.endpoint });
    await sub.unsubscribe();
  }
}

// ---------------------------------------------------------------------------- speech
type Rec = any;
export function speechRecognitionAvailable(): boolean {
  return !!((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition);
}

export function createRecognition(lang = "en-US"): Rec | null {
  const Ctor = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
  if (!Ctor) return null;
  const r = new Ctor();
  r.lang = lang;
  r.interimResults = true;
  r.continuous = false;
  r.maxAlternatives = 1;
  return r;
}

let voicesCache: SpeechSynthesisVoice[] = [];
function pickVoice(): SpeechSynthesisVoice | undefined {
  if (!("speechSynthesis" in window)) return undefined;
  if (!voicesCache.length) voicesCache = window.speechSynthesis.getVoices();
  const prefs = ["Google UK English Male", "Daniel", "Microsoft Ryan", "Google US English", "Samantha", "Alex"];
  for (const p of prefs) {
    const v = voicesCache.find((x) => x.name.includes(p));
    if (v) return v;
  }
  return voicesCache.find((v) => v.lang.startsWith("en"));
}
if ("speechSynthesis" in window) window.speechSynthesis.onvoiceschanged = () => { voicesCache = window.speechSynthesis.getVoices(); };

export function speak(text: string, onEnd?: () => void): boolean {
  if (!("speechSynthesis" in window) || !text) return false;
  window.speechSynthesis.cancel();
  const clean = text.replace(/[|*_#>`]/g, " ").replace(/\s+/g, " ").slice(0, 900);
  const u = new SpeechSynthesisUtterance(clean);
  const v = pickVoice();
  if (v) u.voice = v;
  u.rate = 1.03;
  u.pitch = 0.95;
  u.onend = () => onEnd?.();
  u.onerror = () => onEnd?.();
  window.speechSynthesis.speak(u);
  return true;
}

export function stopSpeaking() {
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
}

/** Live microphone level (0..1) for the voice orb, using the Web Audio API. */
export async function micLevelStream(onLevel: (v: number) => void): Promise<() => void> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  const AC = (window as any).AudioContext || (window as any).webkitAudioContext;
  const ctx: AudioContext = new AC();
  const src = ctx.createMediaStreamSource(stream);
  const an = ctx.createAnalyser();
  an.fftSize = 512;
  src.connect(an);
  const buf = new Uint8Array(an.fftSize);
  let raf = 0;
  const tick = () => {
    an.getByteTimeDomainData(buf);
    let sum = 0;
    for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; sum += v * v; }
    onLevel(Math.min(1, Math.sqrt(sum / buf.length) * 4));
    raf = requestAnimationFrame(tick);
  };
  tick();
  return () => {
    cancelAnimationFrame(raf);
    stream.getTracks().forEach((t) => t.stop());
    ctx.close();
  };
}
