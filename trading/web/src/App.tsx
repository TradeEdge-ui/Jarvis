import { lazy, Suspense, useEffect, useState } from "react";
import { Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { Layout } from "./components/Layout";
import { Spinner } from "./components/ui";
import { get, onUnauthorized } from "./lib/api";
import { setDisplayTimezone } from "./lib/format";
import { useLive } from "./lib/store";
import type { User } from "./lib/types";
import { connect, disconnect } from "./lib/ws";
import Login from "./pages/Login";

const CommandCenter = lazy(() => import("./pages/CommandCenter"));
const Markets = lazy(() => import("./pages/Markets"));
const Agents = lazy(() => import("./pages/Agents"));
const AgentDetail = lazy(() => import("./pages/AgentDetail"));
const Portfolio = lazy(() => import("./pages/Portfolio"));
const HistoryPage = lazy(() => import("./pages/History"));
const DecisionDetail = lazy(() => import("./pages/DecisionDetail"));
const Analytics = lazy(() => import("./pages/Analytics"));
const Backtests = lazy(() => import("./pages/Backtests"));
const BacktestDetail = lazy(() => import("./pages/BacktestDetail"));
const News = lazy(() => import("./pages/News"));
const Approvals = lazy(() => import("./pages/Approvals"));
const VoicePage = lazy(() => import("./pages/VoicePage"));
const SettingsPage = lazy(() => import("./pages/Settings"));
const SystemPage = lazy(() => import("./pages/System"));

function Loading() {
  return <div className="flex h-[60vh] items-center justify-center text-slate-500"><Spinner className="h-6 w-6" /></div>;
}

export default function App() {
  const user = useLive((s) => s.user);
  const setUser = useLive((s) => s.setUser);
  const [checked, setChecked] = useState(false);
  const navigate = useNavigate();
  const loc = useLocation();

  useEffect(() => {
    get<{ user: User | null; timezone: string }>("/auth/session")
      .then((d) => { setUser(d.user); setDisplayTimezone(d.timezone); })
      .catch(() => setUser(null))
      .finally(() => setChecked(true));
    return onUnauthorized(() => { setUser(null); disconnect(); navigate("/login"); });
  }, [setUser, navigate]);

  useEffect(() => {
    if (user) connect();
    return () => { if (!user) disconnect(); };
  }, [user]);

  if (!checked) return <div className="app-bg flex h-full items-center justify-center"><Spinner className="h-6 w-6 text-cyan-300" /></div>;
  if (!user) {
    if (loc.pathname !== "/login") return <Navigate to={`/login?next=${encodeURIComponent(loc.pathname + loc.search)}`} replace />;
    return <Login onLogin={(u) => { setUser(u); const next = new URLSearchParams(loc.search).get("next"); navigate(next && next.startsWith("/") ? next : "/"); }} />;
  }
  return (
    <Layout>
      <Suspense fallback={<Loading />}>
        <Routes>
          <Route path="/" element={<CommandCenter />} />
          <Route path="/markets" element={<Markets />} />
          <Route path="/markets/:symbol" element={<Markets />} />
          <Route path="/agents" element={<Agents />} />
          <Route path="/agents/:name" element={<AgentDetail />} />
          <Route path="/portfolio" element={<Portfolio />} />
          <Route path="/history" element={<HistoryPage />} />
          <Route path="/decisions/:id" element={<DecisionDetail />} />
          <Route path="/analytics" element={<Analytics />} />
          <Route path="/backtests" element={<Backtests />} />
          <Route path="/backtests/:id" element={<BacktestDetail />} />
          <Route path="/news" element={<News />} />
          <Route path="/approvals" element={<Approvals />} />
          <Route path="/voice" element={<VoicePage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/system" element={<SystemPage />} />
          <Route path="/login" element={<Navigate to="/" replace />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Suspense>
    </Layout>
  );
}
