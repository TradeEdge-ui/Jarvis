"""Command-line interface: ``jarvis serve | create-user | set-password | verify-audit | migrate | doctor | backtest``."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import sys
import time

from jarvis import __version__
from jarvis.config import Config


def setup_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    for noisy in ("httpx", "websockets", "uvicorn.access", "aiosqlite", "sqlalchemy.engine"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


async def _with_db(fn):
    from jarvis.core.crypto import SecretBox
    from jarvis.db.base import make_engine, make_sessionmaker, run_migrations
    from jarvis.security.auth import AuthService
    cfg = Config()
    engine = make_engine(cfg.resolved_database_url)
    await run_migrations(engine)
    sm = make_sessionmaker(engine)
    try:
        return await fn(cfg, sm, AuthService(sm, SecretBox(cfg.fernet_key)))
    finally:
        await engine.dispose()


def cmd_serve(args) -> int:
    import uvicorn
    from jarvis.api.app import create_app
    cfg = Config()
    setup_logging(cfg.log_level)
    host = args.host or cfg.host
    port = args.port or cfg.port
    if host not in ("127.0.0.1", "localhost", "::1") and not cfg.secure_cookies and not cfg.is_production:
        logging.getLogger("jarvis").warning(
            "binding %s without HTTPS: put JARVIS behind a TLS reverse proxy (Caddy) or a VPN before using it "
            "from your phone", host)
    uvicorn.run(create_app(cfg), host=host, port=port, proxy_headers=True,
                forwarded_allow_ips=cfg.trusted_proxies, log_level=cfg.log_level.lower(), ws_ping_interval=20)
    return 0


def cmd_create_user(args) -> int:
    password = args.password or getpass.getpass("password (min 12 chars): ")

    async def run(cfg, sm, auth):
        from jarvis.core.audit import AuditLog
        u = await auth.create_user(args.username, password, args.role)
        await AuditLog(sm).record("system", "cli", "user.create", target=u.username, details={"role": u.role})
        print(f"created user {u.username} ({u.role})")
    try:
        asyncio.run(_with_db(run))
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_set_password(args) -> int:
    password = args.password or getpass.getpass("new password (min 12 chars): ")

    async def run(cfg, sm, auth):
        from sqlalchemy import select
        from jarvis.db.models import User
        async with sm() as s:
            u = (await s.execute(select(User).where(User.username == args.username))).scalar()
        if u is None:
            raise ValueError("no such user")
        from jarvis.core.audit import AuditLog
        await auth.set_password(u.id, password)
        await AuditLog(sm).record("system", "cli", "user.password_reset", target=u.username)
        print(f"password updated for {u.username}; all their sessions were revoked")
    try:
        asyncio.run(_with_db(run))
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_verify_audit(args) -> int:
    async def run(cfg, sm, auth):
        from jarvis.core.audit import AuditLog
        return await AuditLog(sm).verify()
    r = asyncio.run(_with_db(run))
    print(json.dumps(r, indent=2))
    return 0 if r["ok"] else 2


def cmd_migrate(args) -> int:
    async def run(cfg, sm, auth):
        print(f"database at head: {cfg.resolved_database_url.split('@')[-1]}")
    asyncio.run(_with_db(run))
    return 0


def cmd_doctor(args) -> int:
    """Honest connectivity check of every external dependency."""
    cfg = Config()

    async def run():
        import httpx
        checks = [("Coinbase market data", "https://api.exchange.coinbase.com/products/BTC-USD/ticker"),
                  ("Kraken market data", "https://api.kraken.com/0/public/Time"),
                  ("CoinGecko fundamentals", "https://api.coingecko.com/api/v3/ping"),
                  ("Fear & Greed index", "https://api.alternative.me/fng/?limit=1"),
                  ("Economic calendar", "https://nfs.faireconomy.media/ff_calendar_thisweek.json"),
                  ("News: CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss"),
                  ("News: Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml")]
        ok_all = True
        async with httpx.AsyncClient(timeout=10, headers={"User-Agent": cfg.user_agent}, follow_redirects=True) as c:
            for name, url in checks:
                t0 = time.perf_counter()
                try:
                    r = await c.get(url)
                    ok = r.status_code < 400
                    print(f"  {'OK ' if ok else 'ERR'} {name:28s} HTTP {r.status_code} {1000 * (time.perf_counter() - t0):.0f} ms")
                except Exception as e:
                    ok = False
                    print(f"  ERR {name:28s} {type(e).__name__}: {e}")
                ok_all &= ok
        print(f"  {'OK ' if cfg.oanda_configured else '-- '} OANDA practice: {'configured' if cfg.oanda_configured else 'not configured (OANDA_API_TOKEN, OANDA_ACCOUNT_ID)'}")
        print(f"  {'OK ' if cfg.alpaca_configured else '-- '} Alpaca paper: {'configured' if cfg.alpaca_configured else 'not configured (ALPACA_API_KEY_ID, ALPACA_API_SECRET_KEY)'}")
        print(f"  {'OK ' if cfg.llm_available else '-- '} Language model: {cfg.llm_model if cfg.llm_available else 'not configured (ANTHROPIC_API_KEY) — deterministic assistant'}")
        print(f"  {'OK ' if cfg.sec_user_agent else '-- '} SEC EDGAR: {'configured' if cfg.sec_user_agent else 'not configured (JARVIS_SEC_USER_AGENT)'}")
        for p in cfg.production_problems():
            print(f"  ERR production config: {p}")
            ok_all = False
        return ok_all
    print(f"JARVIS {__version__} doctor ({cfg.env})")
    return 0 if asyncio.run(run()) else 1


def cmd_backtest(args) -> int:
    """Offline backtest from the command line using real exchange history."""
    from jarvis.core.realtime import RealtimeHub
    from jarvis.market.instruments import InstrumentRegistry
    from jarvis.market.providers.coinbase import CoinbaseProvider
    from jarvis.market.service import MarketDataService
    from jarvis.trading.backtest import BacktestConfig, run_backtest

    async def run(cfg, sm, auth):
        reg = InstrumentRegistry()
        mds = MarketDataService(reg, {"coinbase": CoinbaseProvider(cfg.user_agent)}, sm, RealtimeHub())
        end = int(time.time())
        hist = await mds.history(args.symbol, args.timeframe, end - args.days * 86400, end)
        res = run_backtest([c.to_list() for c in hist], args.strategy,
                           config=BacktestConfig(fee_bps=args.fee_bps, slippage_bps=args.slippage_bps,
                                                 allow_short=args.short))
        await mds.stop()
        return res
    res = asyncio.run(_with_db(run))
    print(json.dumps({"bars": res.bars, "benchmark_return_pct": res.benchmark_return_pct, **res.metrics,
                      "warnings": res.warnings}, indent=2, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jarvis", description=f"JARVIS trading command center {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the API, UI and agent runtime")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("create-user", help="create a user")
    s.add_argument("username")
    s.add_argument("--role", default="admin", choices=["admin", "trader", "viewer"])
    s.add_argument("--password", help="omit to be prompted")
    s.set_defaults(fn=cmd_create_user)
    s = sub.add_parser("set-password", help="reset a user's password")
    s.add_argument("username")
    s.add_argument("--password")
    s.set_defaults(fn=cmd_set_password)
    sub.add_parser("verify-audit", help="verify the audit hash chain").set_defaults(fn=cmd_verify_audit)
    sub.add_parser("migrate", help="apply database migrations").set_defaults(fn=cmd_migrate)
    sub.add_parser("doctor", help="check connectivity to every data source").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("backtest", help="offline backtest on real history")
    s.add_argument("symbol")
    s.add_argument("strategy", choices=["ema_trend", "rsi_reversion", "donchian_breakout", "macd_momentum", "ensemble"])
    s.add_argument("--timeframe", default="1h")
    s.add_argument("--days", type=int, default=180)
    s.add_argument("--fee-bps", type=float, default=10.0)
    s.add_argument("--slippage-bps", type=float, default=2.0)
    s.add_argument("--short", action="store_true")
    s.set_defaults(fn=cmd_backtest)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
