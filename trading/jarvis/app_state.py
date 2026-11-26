"""Application container: builds and wires every service, broker and agent; owns startup/shutdown."""
from __future__ import annotations

import asyncio
import logging
import secrets
import time

from jarvis.agents.backtesting import BacktestingAgent
from jarvis.agents.capital import CapitalManagementAgent
from jarvis.agents.clock import MarketClockAgent
from jarvis.agents.execution import SimulatedExecutionAgent
from jarvis.agents.fundamental import FundamentalAnalysisAgent
from jarvis.agents.mathematics import MathematicalCalculationAgent
from jarvis.agents.monitor import SystemMonitoringAgent
from jarvis.agents.news import FinancialNewsAgent
from jarvis.agents.orchestrator import MasterOrchestratorAgent
from jarvis.agents.pnl import ProfitLossAgent
from jarvis.agents.research import MarketResearchAgent
from jarvis.agents.risk import RiskManagementAgent
from jarvis.agents.runtime import Supervisor
from jarvis.agents.sentiment import MarketSentimentAgent
from jarvis.agents.strategy import TradingStrategyAgent
from jarvis.agents.technical import TechnicalAnalysisAgent
from jarvis.assistant.engine import Assistant
from jarvis.config import Config
from jarvis.core.audit import AuditLog
from jarvis.core.bus import MessageBus
from jarvis.core.control import ApprovalService, EmergencyService
from jarvis.core.crypto import SecretBox
from jarvis.core.lease import Lease
from jarvis.core.notifications import Notifier
from jarvis.core.realtime import RealtimeHub
from jarvis.core.recorder import Recorder
from jarvis.core.settings_store import SettingsStore
from jarvis.db.base import make_engine, make_sessionmaker, run_migrations
from jarvis.intel.econ_calendar import EconomicCalendar
from jarvis.intel.fear_greed import FearGreedIndex
from jarvis.intel.fundamentals import FundamentalsService
from jarvis.intel.news import NewsService, parse_feeds
from jarvis.market.calendar import MarketCalendar
from jarvis.market.instruments import InstrumentRegistry
from jarvis.market.providers.base import MarketDataProvider
from jarvis.market.service import MarketDataService
from jarvis.security.auth import AuthService
from jarvis.trading.brokers.paper import PaperBroker
from jarvis.trading.brokers.router import BrokerRouter
from jarvis.trading.portfolio import PortfolioService

log = logging.getLogger("jarvis.app")

AGENT_CLASSES = [MasterOrchestratorAgent, MarketResearchAgent, TechnicalAnalysisAgent, FundamentalAnalysisAgent,
                 FinancialNewsAgent, MarketSentimentAgent, TradingStrategyAgent, SimulatedExecutionAgent,
                 RiskManagementAgent, CapitalManagementAgent, ProfitLossAgent, MathematicalCalculationAgent,
                 MarketClockAgent, BacktestingAgent, SystemMonitoringAgent]


class AppState:
    def __init__(self, config: Config, *, providers: dict[str, MarketDataProvider] | None = None,
                 llm=None, news_feeds=None, econ_urls: list[str] | None = None):
        self.config = config
        self._provider_override = providers
        self._llm_override = llm
        self._news_feeds = news_feeds
        self._econ_urls = econ_urls
        self.started_at: float | None = None
        self.last_health: dict | None = None
        self.runtime_active = False
        self.setup_token: str | None = None
        self._lease_task: asyncio.Task | None = None

    # ------------------------------------------------------------------ build
    async def startup(self) -> None:
        c = self.config
        self.started_at = time.time()
        c.data_dir.mkdir(parents=True, exist_ok=True)
        self.engine = make_engine(c.resolved_database_url)
        await run_migrations(self.engine)
        self.sm = make_sessionmaker(self.engine)
        self.box = SecretBox(c.fernet_key)
        self.bus = MessageBus()
        self.hub = RealtimeHub()
        self.recorder = Recorder(self.sm)
        self.recorder.start()
        self.bus.add_tap(self.recorder.message)
        self.bus.add_tap(self._tap_ui)
        self.audit = AuditLog(self.sm, on_record=lambda e: self.hub.broadcast(
            "audit", {"id": e.id, "ts": e.ts.isoformat(), "actor": e.actor, "action": e.action, "target": e.target}))
        self.settings = SettingsStore(self.sm)
        await self.settings.load()
        self.settings.on_change(self._on_settings_change)
        subject = c.vapid_subject or (c.public_url if c.public_url and c.public_url.startswith("https://")
                                      else "mailto:jarvis@localhost.invalid")
        self.notifier = Notifier(self.sm, self.hub, self.settings, self.box, subject)
        await self.notifier.init_vapid()
        self.auth = AuthService(self.sm, self.box, c.session_ttl_hours)

        self.registry = InstrumentRegistry(oanda=c.oanda_configured, alpaca=c.alpaca_configured)
        providers = self._provider_override if self._provider_override is not None else self._build_providers()
        fallbacks = {}
        if c.crypto_fallback_provider != "none" and c.crypto_fallback_provider in providers \
                and c.crypto_provider != c.crypto_fallback_provider:
            fallbacks[c.crypto_provider] = c.crypto_fallback_provider
        if c.crypto_provider != "coinbase":
            # instruments default to coinbase; route them to the configured provider
            for inst in self.registry.all():
                if inst.provider == "coinbase":
                    self.registry.update_meta(inst.symbol, provider=c.crypto_provider)
        self.market = MarketDataService(self.registry, providers, self.sm, self.hub, fallbacks=fallbacks,
                                        live=c.live_data)
        self.market_calendar = MarketCalendar()
        self.news = NewsService(self.sm, self.registry, c.user_agent, self._news_feeds or parse_feeds(c.news_feeds))
        self.econ = EconomicCalendar(self.sm, c.user_agent, self._econ_urls)
        self.fng = FearGreedIndex(c.user_agent)
        self.fundamentals = FundamentalsService(c.user_agent, c.sec_user_agent)

        ts = self.settings.trading
        self.paper = PaperBroker(self.sm, self.registry, self.market.quote, c.paper_starting_balance,
                                 fee_bps_fn=lambda inst: self.settings.trading.paper_fee_bps.get(inst.asset_class, 0.0),
                                 slippage_bps_fn=lambda: self.settings.trading.paper_slippage_bps,
                                 currency=c.base_currency)
        sandboxes = self._build_sandboxes()
        self.router = BrokerRouter(self.paper, sandboxes, self.settings, self.registry)
        self.portfolio = PortfolioService(self.sm, self.router, self.registry)
        await self.paper.start()
        for b in sandboxes.values():
            await b.start()
        self.market.add_quote_listener(self.paper.on_quote)
        self.emergency = EmergencyService(self)
        self.approvals = ApprovalService(self)
        self.llm = self._llm_override if self._llm_override is not None else self._build_llm()
        self.assistant = Assistant(self)
        self.supervisor = Supervisor(self, [cls(self) for cls in AGENT_CLASSES])
        self.lease = Lease(self.sm)
        await self._bootstrap_users()
        if c.start_agents:
            if await self.lease.acquire():
                await self._start_runtime()
            else:
                log.warning("another JARVIS instance holds the agent-runtime lease; serving the API only")
            self._lease_task = asyncio.create_task(self._lease_loop(), name="lease")
        await self.audit.record("system", "jarvis", "system.start",
                                details={"runtime": self.runtime_active, "env": c.env, "watchlist": ts.watchlist,
                                         "providers": list(providers), "sandboxes": list(sandboxes),
                                         "llm": bool(self.llm)})

    def _build_providers(self) -> dict[str, MarketDataProvider]:
        from jarvis.market.providers.coinbase import CoinbaseProvider
        from jarvis.market.providers.kraken import KrakenProvider
        c = self.config
        out: dict[str, MarketDataProvider] = {"coinbase": CoinbaseProvider(c.user_agent),
                                              "kraken": KrakenProvider(c.user_agent)}
        if c.oanda_configured:
            from jarvis.market.providers.oanda import OandaProvider
            out["oanda"] = OandaProvider(c.user_agent, c.oanda_api_token.get_secret_value(), c.oanda_account_id)
        if c.alpaca_configured:
            from jarvis.market.providers.alpaca import AlpacaDataProvider
            out["alpaca"] = AlpacaDataProvider(c.user_agent, c.alpaca_api_key_id, c.alpaca_api_secret_key.get_secret_value(),
                                               feed=c.alpaca_data_feed)
        return out

    def _build_sandboxes(self) -> dict:
        c = self.config
        out = {}
        if self._provider_override is not None:
            return out
        if c.oanda_configured:
            from jarvis.trading.brokers.oanda import OandaPracticeBroker
            out["oanda"] = OandaPracticeBroker(self.sm, self.registry, c.user_agent, c.oanda_api_token.get_secret_value(),
                                               c.oanda_account_id)
        if c.alpaca_configured:
            from jarvis.trading.brokers.alpaca import AlpacaPaperBroker
            out["alpaca"] = AlpacaPaperBroker(self.sm, self.registry, c.user_agent, c.alpaca_api_key_id,
                                              c.alpaca_api_secret_key.get_secret_value())
        return out

    def _build_llm(self):
        c = self.config
        if not c.llm_available:
            return None
        try:
            from jarvis.assistant.llm import AnthropicLLM
            return AnthropicLLM(c.anthropic_api_key.get_secret_value(), c.llm_model, c.llm_effort, c.llm_timeout_seconds)
        except ImportError:
            log.warning("ANTHROPIC_API_KEY is set but the 'anthropic' package is not installed (pip install .[llm])")
            return None

    async def _bootstrap_users(self) -> None:
        c = self.config
        if await self.auth.user_count() > 0:
            return
        if c.admin_username and c.admin_password:
            await self.auth.create_user(c.admin_username, c.admin_password.get_secret_value(), "admin")
            await self.audit.record("system", "jarvis", "user.bootstrap", target=c.admin_username)
            log.info("created admin user '%s' from environment", c.admin_username)
            return
        self.setup_token = c.setup_token.get_secret_value() if c.setup_token else secrets.token_urlsafe(18)
        path = c.data_dir / "setup-token.txt"
        path.write_text(self.setup_token + "\n")
        try:
            path.chmod(0o600)
        except OSError:
            pass
        log.warning("No users yet. Open the web UI and create the admin account with setup token %s "
                    "(also written to %s).", self.setup_token, path)

    async def _start_runtime(self) -> None:
        ts = self.settings.trading
        tfs = {ts.timeframe, ts.trend_timeframe, "1h"}
        await self.market.start(ts.watchlist, tfs)
        await self.supervisor.start()
        self.runtime_active = True
        log.info("agent runtime started: %d agents, watchlist %s", len(self.supervisor.agents), ts.watchlist)

    async def _lease_loop(self) -> None:
        while True:
            await asyncio.sleep(15)
            try:
                held = await self.lease.acquire()
                if held and not self.runtime_active:
                    log.warning("acquired the agent-runtime lease; starting agents")
                    await self._start_runtime()
                elif not held and self.runtime_active:
                    log.error("lost the agent-runtime lease to another instance; stopping agents")
                    await self.supervisor.stop()
                    await self.market.stop()
                    self.runtime_active = False
            except Exception:
                log.exception("lease renewal failed")

    def _tap_ui(self, msg) -> None:
        if msg.topic in ("pnl.update",):
            return
        self.hub.broadcast("agent.message", {"id": msg.id, "ts": msg.ts, "sender": msg.sender,
                                             "recipient": msg.recipient, "topic": msg.topic, "kind": msg.kind,
                                             "correlation_id": msg.correlation_id})

    async def _on_settings_change(self, key, value, changed, actor) -> None:
        await self.bus.publish("settings.updated", {"key": key, "changed": list(changed)}, sender=actor)
        self.hub.broadcast("settings", {"key": key, "value": value.model_dump()}, key=key)
        if key == "trading" and self.runtime_active and ({"watchlist", "timeframe", "trend_timeframe"} & set(changed)):
            ts = self.settings.trading
            self.market.active_timeframes = {ts.timeframe, ts.trend_timeframe, "1h"}
            await self.market.set_symbols(ts.watchlist)

    # ------------------------------------------------------------------ teardown
    async def shutdown(self) -> None:
        if self._lease_task:
            self._lease_task.cancel()
        try:
            await self.audit.record("system", "jarvis", "system.stop")
        except Exception:
            pass
        if self.runtime_active:
            await self.supervisor.stop()
        await self.market.stop()
        for closer in (self.news.close, self.econ.close, self.fng.close, self.fundamentals.close, self.router.close):
            try:
                await closer()
            except Exception:
                pass
        await self.recorder.stop()
        try:
            if self.lease.held:
                await self.lease.release()
        except Exception:
            pass
        await self.engine.dispose()
