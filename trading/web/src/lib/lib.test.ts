import { describe, expect, it } from "vitest";
import { ago, duration, money, pct, price, qty } from "./format";
import { useLive } from "./store";

describe("format", () => {
  it("formats prices with magnitude-aware precision", () => {
    expect(price(60558.035)).toBe("60,558.04");
    expect(price(1.08734)).toBe("1.0873");
    expect(price(0.0612341)).toBe("0.061234");
    expect(price(null)).toBe("—");
  });
  it("formats money and percentages with explicit signs", () => {
    expect(money(1234.5)).toBe("$1,234.50");
    expect(money(-12.3)).toBe("−$12.30");
    expect(money(12.3, { sign: true })).toBe("+$12.30");
    expect(pct(1.234)).toBe("+1.23%");
    expect(pct(-0.5, 1)).toBe("−0.5%");
    expect(qty(0.123456789)).toBe("0.12345679");
  });
  it("formats durations and relative times", () => {
    expect(duration(45)).toBe("45s");
    expect(duration(5400)).toBe("1.5h");
    expect(ago(Date.now() / 1000 - 120)).toBe("2m ago");
  });
});

describe("live store", () => {
  it("applies the snapshot then streams quotes with direction", () => {
    const s = useLive.getState();
    s.apply("snapshot", {
      account: { equity: 100000 }, positions: [], agents: [{ name: "risk", title: "Risk", status: "idle" }],
      quotes: { "BTC-USD": { symbol: "BTC-USD", mid: 60000, bid: 59999, ask: 60001, last: 60000, ts: 1, source: "coinbase" } },
      emergency: { engaged: false }, logs: [{ agent: "risk", level: "info", message: "hello", ts: 1 }],
      pending_approvals: 2, unread_notifications: 3, llm: false, runtime_active: true,
    });
    expect(useLive.getState().pendingApprovals).toBe(2);
    expect(useLive.getState().logs[0].message).toBe("hello");
    s.apply("quote", { symbol: "BTC-USD", mid: 60100, bid: 60099, ask: 60101, last: 60100, ts: 2, source: "coinbase" });
    expect(useLive.getState().quoteDir["BTC-USD"]).toBe(1);
    s.apply("quote", { symbol: "BTC-USD", mid: 59900, bid: 59899, ask: 59901, last: 59900, ts: 3, source: "coinbase" });
    expect(useLive.getState().quoteDir["BTC-USD"]).toBe(-1);
  });
  it("tracks approvals, notifications and toasts", () => {
    const s = useLive.getState();
    const before = useLive.getState().pendingApprovals;
    s.apply("approval", { id: 9, status: "pending" });
    expect(useLive.getState().pendingApprovals).toBe(before + 1);
    s.apply("approval", { id: 9, status: "executed" });
    expect(useLive.getState().pendingApprovals).toBe(before);
    s.apply("notification", { id: 1, severity: "critical", category: "risk", title: "Drawdown", body: "x", data: {}, read: false, ts: "" });
    expect(useLive.getState().toasts[0].title).toBe("Drawdown");
    s.apply("emergency", { engaged: true, reason: "test" });
    expect(useLive.getState().emergency.engaged).toBe(true);
  });
});
