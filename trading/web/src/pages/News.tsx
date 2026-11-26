import { useQuery } from "@tanstack/react-query";
import { CalendarDays, ExternalLink, Newspaper } from "lucide-react";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { PageHeader } from "../components/Layout";
import { Badge, Empty, Panel, ScoreBar, Tabs, cx } from "../components/ui";
import { get } from "../lib/api";
import { ago, dt, until } from "../lib/format";
import type { EconEvent, NewsItem } from "../lib/types";

export default function News() {
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as "news" | "calendar") ?? "news";
  const [filter, setFilter] = useState("");
  const [impact, setImpact] = useState("Low");
  const news = useQuery({ queryKey: ["news-all"], queryFn: () => get<{ items: NewsItem[]; feeds: Record<string, any> }>("/news?hours=72&limit=200"), refetchInterval: 60_000, enabled: tab === "news" });
  const cal = useQuery({ queryKey: ["calendar", impact], queryFn: () => get<{ events: EconEvent[]; status: any; note: string }>(`/calendar?hours=168&min_impact=${impact}`), refetchInterval: 300_000, enabled: tab === "calendar" });
  const items = useMemo(() => (news.data?.items ?? []).filter((n) => !filter || n.symbols.includes(filter) || n.title.toLowerCase().includes(filter.toLowerCase())), [news.data, filter]);
  const days = useMemo(() => {
    const g: Record<string, EconEvent[]> = {};
    for (const e of cal.data?.events ?? []) { const k = new Date(e.time).toDateString(); (g[k] ??= []).push(e); }
    return Object.entries(g);
  }, [cal.data]);
  return (
    <div className="space-y-4">
      <PageHeader title="News & economic calendar" icon={<Newspaper className="h-6 w-6 text-cyan-300" />} subtitle="Stories are tagged to instruments and scored for tone and impact by the Financial News agent."
        actions={<Tabs tabs={[{ id: "news", label: "News" }, { id: "calendar", label: "Calendar" }]} value={tab} onChange={(t) => setParams({ tab: t })} />} />
      {tab === "news" && (
        <div className="grid gap-4 xl:grid-cols-4">
          <Panel className="xl:col-span-3" title={`${items.length} stories · last 72h`} action={<input className="input w-44 py-1.5 text-xs" placeholder="Filter: BTC-USD or text" value={filter} onChange={(e) => setFilter(e.target.value)} />}>
            {news.isLoading ? <div className="skeleton h-60 rounded-xl" /> : !items.length ? <Empty title="No stories" /> : (
              <div className="divide-y divide-white/[0.05]">
                {items.map((n) => (
                  <article key={n.id} className="flex gap-4 py-3">
                    <div className="w-14 shrink-0 pt-1"><ScoreBar score={n.sentiment} /><div className={cx("num mt-1 text-center text-[10px]", n.sentiment > 0.15 ? "text-emerald-300" : n.sentiment < -0.15 ? "text-rose-300" : "text-slate-500")}>{n.sentiment >= 0 ? "+" : ""}{n.sentiment.toFixed(2)}</div></div>
                    <div className="min-w-0 flex-1">
                      <a href={n.url} target="_blank" rel="noreferrer" className="group text-sm font-medium text-slate-100 hover:text-cyan-200">{n.title} <ExternalLink className="inline h-3 w-3 opacity-0 group-hover:opacity-100" /></a>
                      {n.summary && <p className="mt-1 line-clamp-2 text-xs text-slate-500">{n.summary}</p>}
                      <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
                        <span>{n.source}</span><span>·</span><span>{ago(n.published_at)}</span>
                        <Badge tone={n.impact >= 0.7 ? "red" : n.impact >= 0.5 ? "amber" : "slate"}>impact {n.impact.toFixed(2)}</Badge>
                        {n.symbols.map((s) => <button key={s} onClick={() => setFilter(s)}><Badge tone="cyan">{s}</Badge></button>)}
                        {n.tags.map((t) => <Badge key={t} tone="violet">{t}</Badge>)}
                      </div>
                    </div>
                  </article>
                ))}
              </div>
            )}
          </Panel>
          <Panel title="Feeds">
            <div className="space-y-2">{Object.entries(news.data?.feeds ?? {}).map(([k, v]: [string, any]) => (
              <div key={k} className="flex items-center justify-between text-xs"><span className="text-slate-300">{k}</span><Badge tone={v.ok ? "green" : v.ok === false ? "red" : "slate"} dot>{v.ok ? `${v.items} items` : v.ok === false ? "error" : "pending"}</Badge></div>
            ))}</div>
            <p className="mt-3 text-[11px] text-slate-500">Sentiment: VADER with a finance lexicon (−1 … +1). Impact: source weight plus event keywords (regulation, hacks, rates, CPI…).</p>
          </Panel>
        </div>
      )}
      {tab === "calendar" && (
        <Panel title={<span className="flex items-center gap-2"><CalendarDays className="h-3.5 w-3.5" /> This week</span>}
          action={<Tabs tabs={[{ id: "Low", label: "All" }, { id: "Medium", label: "Medium+" }, { id: "High", label: "High" }]} value={impact} onChange={setImpact} />}>
          {cal.isLoading ? <div className="skeleton h-60 rounded-xl" /> : !days.length ? <Empty title="No events" hint={cal.data?.note} /> : (
            <div className="space-y-5">
              {days.map(([day, evs]) => (
                <div key={day}>
                  <div className="panel-title mb-2">{day}</div>
                  <div className="divide-y divide-white/[0.05]">
                    {evs.map((e, i) => {
                      const past = new Date(e.time).getTime() < Date.now();
                      return (
                        <div key={i} className={cx("flex items-center gap-3 py-2 text-sm", past && "opacity-50")}>
                          <span className="num w-14 text-xs text-slate-400">{dt(e.time, false)}</span>
                          <Badge tone={e.impact === "High" ? "red" : e.impact === "Medium" ? "amber" : e.impact === "Holiday" ? "violet" : "slate"}>{e.currency}</Badge>
                          <span className="flex-1 text-slate-200">{e.title}</span>
                          <span className="hidden text-xs text-slate-500 sm:block">fcst {e.forecast || "—"} · prev {e.previous || "—"}</span>
                          {!past && <span className="num w-16 text-right text-[11px] text-cyan-300">{until(e.time)}</span>}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))}
              <p className="text-[11px] text-slate-500">{cal.data?.note} High-impact releases create a ±N-minute entry blackout on affected instruments (Settings → Risk).</p>
            </div>
          )}
        </Panel>
      )}
    </div>
  );
}
