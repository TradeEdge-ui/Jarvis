import {
  ColorType, CrosshairMode, IChartApi, ISeriesApi, LineStyle, SeriesMarker, Time, UTCTimestamp, createChart,
} from "lightweight-charts";
import { useEffect, useMemo, useRef, useState } from "react";
import { get } from "../lib/api";
import { onCandle } from "../lib/store";
import { subscribeCandles } from "../lib/ws";
import { Skeleton } from "./ui";

type Candle = [number, number, number, number, number, number];

const baseOptions = {
  layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#8a9ab5", fontFamily: "Inter, system-ui, sans-serif", fontSize: 11 },
  grid: { vertLines: { color: "rgba(148,163,184,0.05)" }, horzLines: { color: "rgba(148,163,184,0.05)" } },
  rightPriceScale: { borderColor: "rgba(148,163,184,0.12)" },
  timeScale: { borderColor: "rgba(148,163,184,0.12)", timeVisible: true, secondsVisible: false },
  crosshair: { mode: CrosshairMode.Normal, vertLine: { color: "rgba(34,211,238,0.35)", labelBackgroundColor: "#0e7490" }, horzLine: { color: "rgba(34,211,238,0.35)", labelBackgroundColor: "#0e7490" } },
  autoSize: true,
};

function ema(values: number[], n: number): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  if (values.length < n) return out;
  let prev = values.slice(0, n).reduce((a, b) => a + b, 0) / n;
  out[n - 1] = prev;
  const k = 2 / (n + 1);
  for (let i = n; i < values.length; i++) { prev = prev + k * (values[i] - prev); out[i] = prev; }
  return out;
}

export interface PriceLineSpec { price: number; color: string; title: string }

export function PriceChart({ symbol, timeframe, height = 360, markers, lines, showEma = true }: {
  symbol: string; timeframe: string; height?: number; markers?: SeriesMarker<Time>[]; lines?: PriceLineSpec[]; showEma?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<{ c?: ISeriesApi<"Candlestick">; v?: ISeriesApi<"Histogram">; e20?: ISeriesApi<"Line">; e50?: ISeriesApi<"Line"> }>({});
  const dataRef = useRef<Candle[]>([]);
  const linesRef = useRef<any[]>([]);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [err, setErr] = useState<string>("");
  const [source, setSource] = useState<string | null>(null);

  useEffect(() => {
    if (!ref.current) return;
    const chart = createChart(ref.current, baseOptions as any);
    chartRef.current = chart;
    const c = chart.addCandlestickSeries({ upColor: "#34d399", downColor: "#fb7185", borderVisible: false, wickUpColor: "#34d399", wickDownColor: "#fb7185" });
    const v = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", color: "rgba(34,211,238,0.25)", lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    const e20 = chart.addLineSeries({ color: "rgba(34,211,238,0.85)", lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    const e50 = chart.addLineSeries({ color: "rgba(167,139,250,0.85)", lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    seriesRef.current = { c, v, e20, e50 };
    return () => { chart.remove(); chartRef.current = null; };
  }, []);

  const redraw = (rows: Candle[], fit: boolean) => {
    const s = seriesRef.current;
    if (!s.c) return;
    s.c.setData(rows.map((r) => ({ time: r[0] as UTCTimestamp, open: r[1], high: r[2], low: r[3], close: r[4] })));
    s.v!.setData(rows.map((r) => ({ time: r[0] as UTCTimestamp, value: r[5], color: r[4] >= r[1] ? "rgba(52,211,153,0.28)" : "rgba(251,113,133,0.28)" })));
    const closes = rows.map((r) => r[4]);
    const e20 = ema(closes, 20), e50 = ema(closes, 50);
    const toLine = (arr: (number | null)[]) => arr.map((v, i) => (v === null ? null : { time: rows[i][0] as UTCTimestamp, value: v })).filter(Boolean) as any[];
    s.e20!.setData(showEma ? toLine(e20) : []);
    s.e50!.setData(showEma ? toLine(e50) : []);
    if (fit) chartRef.current?.timeScale().fitContent();
  };

  useEffect(() => {
    let cancelled = false;
    setState("loading");
    get<{ candles: Candle[]; source: string | null }>(`/market/candles?symbol=${encodeURIComponent(symbol)}&tf=${timeframe}&limit=500`)
      .then((d) => {
        if (cancelled) return;
        dataRef.current = d.candles;
        setSource(d.source);
        redraw(d.candles, true);
        setState("ready");
      })
      .catch((e) => { if (!cancelled) { setErr(e.message); setState("error"); } });
    const unsub = subscribeCandles(symbol, timeframe);
    const off = onCandle(symbol, timeframe, (c) => {
      const rows = dataRef.current;
      if (!rows.length) return;
      const last = rows[rows.length - 1];
      if (c[0] === last[0]) rows[rows.length - 1] = [c[0], last[1], Math.max(last[2], c[2]), Math.min(last[3], c[3]), c[4], Math.max(last[5], c[5])];
      else if (c[0] > last[0]) rows.push(c);
      else return;
      const r = rows[rows.length - 1];
      seriesRef.current.c?.update({ time: r[0] as UTCTimestamp, open: r[1], high: r[2], low: r[3], close: r[4] });
    });
    return () => { cancelled = true; unsub(); off(); };
  }, [symbol, timeframe, showEma]);

  useEffect(() => {
    const c = seriesRef.current.c;
    if (!c) return;
    c.setMarkers((markers ?? []).slice().sort((a, b) => (a.time as number) - (b.time as number)));
  }, [markers, state]);

  useEffect(() => {
    const c = seriesRef.current.c;
    if (!c) return;
    linesRef.current.forEach((l) => c.removePriceLine(l));
    linesRef.current = (lines ?? []).map((l) => c.createPriceLine({ price: l.price, color: l.color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: l.title }));
  }, [lines, state]);

  return (
    <div className="relative" style={{ height }}>
      <div ref={ref} className="absolute inset-0" />
      {state === "loading" && <Skeleton className="absolute inset-0" />}
      {state === "error" && <div className="absolute inset-0 flex items-center justify-center text-sm text-rose-300">Chart unavailable: {err}</div>}
      {state === "ready" && (
        <div className="pointer-events-none absolute left-2 top-1 flex gap-3 text-[10px] text-slate-500">
          {showEma && <><span className="text-cyan-300">EMA 20</span><span className="text-violet-300">EMA 50</span></>}
          {source && <span>source: {source}</span>}
        </div>
      )}
    </div>
  );
}

export function EquityChart({ points, height = 240, baseline }: { points: [number, number, number?][]; height?: number; baseline?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const seriesRef = useRef<ISeriesApi<"Area"> | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const up = useMemo(() => (points.length > 1 ? points[points.length - 1][1] >= points[0][1] : true), [points]);
  useEffect(() => {
    if (!ref.current) return;
    const chart = createChart(ref.current, { ...(baseOptions as any), rightPriceScale: { borderColor: "rgba(148,163,184,0.12)" } });
    chartRef.current = chart;
    seriesRef.current = chart.addAreaSeries({ lineWidth: 2, priceLineVisible: false });
    return () => chart.remove();
  }, []);
  useEffect(() => {
    const s = seriesRef.current;
    if (!s) return;
    const color = up ? "#34d399" : "#fb7185";
    s.applyOptions({ lineColor: color, topColor: up ? "rgba(52,211,153,0.28)" : "rgba(251,113,133,0.28)", bottomColor: "rgba(0,0,0,0)" });
    const seen = new Set<number>();
    const data = points.map((p) => ({ time: Math.floor(p[0]) as UTCTimestamp, value: p[1] }))
      .filter((p) => (seen.has(p.time as number) ? false : (seen.add(p.time as number), true)));
    s.setData(data);
    if (baseline) s.createPriceLine({ price: baseline, color: "rgba(148,163,184,0.5)", lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: true, title: "start" });
    chartRef.current?.timeScale().fitContent();
  }, [points, up, baseline]);
  return <div ref={ref} style={{ height }} className="w-full" />;
}
