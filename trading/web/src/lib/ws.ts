import { useLive } from "./store";

let socket: WebSocket | null = null;
let retry = 0;
let timer: number | undefined;
let pingTimer: number | undefined;
let stopped = true;
const candleSubs = new Set<string>();

function url() {
  return `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/ws`;
}

export function connect() {
  stopped = false;
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) return;
  const ws = new WebSocket(url());
  socket = ws;
  ws.onopen = () => {
    retry = 0;
    useLive.getState().setConnected(true);
    candleSubs.forEach((k) => {
      const [symbol, timeframe] = k.split("|");
      ws.send(JSON.stringify({ type: "subscribe_candles", symbol, timeframe }));
    });
    window.clearInterval(pingTimer);
    pingTimer = window.setInterval(() => ws.readyState === WebSocket.OPEN && ws.send('{"type":"ping"}'), 25000);
  };
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      useLive.getState().apply(msg.topic, msg.data);
    } catch { /* ignore malformed frames */ }
  };
  ws.onclose = (ev) => {
    useLive.getState().setConnected(false);
    window.clearInterval(pingTimer);
    socket = null;
    if (stopped || ev.code === 4401) return;
    const delay = Math.min(15000, 500 * 2 ** retry++) + Math.random() * 400;
    timer = window.setTimeout(connect, delay);
  };
  ws.onerror = () => ws.close();
}

export function disconnect() {
  stopped = true;
  window.clearTimeout(timer);
  window.clearInterval(pingTimer);
  socket?.close();
  socket = null;
}

export function subscribeCandles(symbol: string, timeframe: string) {
  const k = `${symbol}|${timeframe}`;
  candleSubs.add(k);
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "subscribe_candles", symbol, timeframe }));
  return () => {
    candleSubs.delete(k);
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "unsubscribe_candles", symbol, timeframe }));
  };
}

// reconnect promptly when a phone comes back from background
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && !stopped && !socket) {
    window.clearTimeout(timer);
    retry = 0;
    connect();
  }
});
