"""Instrument registry: canonical symbols, which provider prices them, trading calendar, increments, news aliases."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

TIMEFRAMES: dict[str, int] = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "6h": 21600, "1d": 86400}


def fmt_price(x: float | None) -> str:
    """Human price with precision that fits its magnitude (60,558.04 · 1.08734 · 0.061234)."""
    if x is None:
        return "n/a"
    a = abs(x)
    d = 2 if a >= 100 else 4 if a >= 1 else 6 if a >= 0.01 else 8
    return f"{x:,.{d}f}"


def tf_seconds(tf: str) -> int:
    try:
        return TIMEFRAMES[tf]
    except KeyError:
        raise ValueError(f"unsupported timeframe '{tf}' (use one of {', '.join(TIMEFRAMES)})") from None


@dataclass(frozen=True)
class Instrument:
    symbol: str                 # canonical id used everywhere in JARVIS
    name: str
    asset_class: str            # crypto | fx | metal | equity
    provider: str               # coinbase | kraken | oanda | alpaca
    base: str
    quote: str
    calendar: str               # crypto | fx | metal | nyse
    price_increment: float = 0.01
    size_increment: float = 1e-8
    min_size: float = 0.0
    min_notional: float = 1.0
    aliases: tuple[str, ...] = field(default_factory=tuple)
    coingecko_id: str | None = None
    kraken_pair: str | None = None
    sec_ticker: str | None = None
    allow_short: bool = False
    note: str | None = None

    def round_price(self, price: float) -> float:
        inc = self.price_increment
        if inc <= 0:
            return price
        decimals = max(0, -int(math.floor(math.log10(inc)))) if inc < 1 else 0
        return round(round(price / inc) * inc, decimals + 2)

    def round_qty(self, qty: float) -> float:
        """Round DOWN to the size increment (never size up past what risk allowed)."""
        inc = self.size_increment
        if inc <= 0:
            return qty
        sign = -1 if qty < 0 else 1
        steps = math.floor(abs(qty) / inc + 1e-9)
        decimals = max(0, -int(math.floor(math.log10(inc)))) if inc < 1 else 0
        return sign * round(steps * inc, decimals)

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "name": self.name, "asset_class": self.asset_class, "provider": self.provider,
                "base": self.base, "quote": self.quote, "calendar": self.calendar,
                "price_increment": self.price_increment, "size_increment": self.size_increment,
                "min_size": self.min_size, "min_notional": self.min_notional, "allow_short": self.allow_short,
                "note": self.note}


def _crypto(sym: str, name: str, gecko: str, kraken: str, aliases: tuple[str, ...], note: str | None = None) -> Instrument:
    base, quote = sym.split("-")
    return Instrument(symbol=sym, name=name, asset_class="crypto", provider="coinbase", base=base, quote=quote,
                      calendar="crypto", aliases=aliases, coingecko_id=gecko, kraken_pair=kraken, note=note)


CRYPTO = [
    _crypto("BTC-USD", "Bitcoin", "bitcoin", "XBTUSD", ("bitcoin", "btc", "xbt")),
    _crypto("ETH-USD", "Ethereum", "ethereum", "ETHUSD", ("ethereum", "ether", "eth")),
    _crypto("SOL-USD", "Solana", "solana", "SOLUSD", ("solana", "sol")),
    _crypto("XRP-USD", "XRP", "ripple", "XRPUSD", ("xrp", "ripple")),
    _crypto("ADA-USD", "Cardano", "cardano", "ADAUSD", ("cardano", "ada")),
    _crypto("DOGE-USD", "Dogecoin", "dogecoin", "XDGUSD", ("dogecoin", "doge")),
    _crypto("LINK-USD", "Chainlink", "chainlink", "LINKUSD", ("chainlink",)),
    _crypto("AVAX-USD", "Avalanche", "avalanche-2", "AVAXUSD", ("avalanche", "avax")),
    _crypto("LTC-USD", "Litecoin", "litecoin", "LTCUSD", ("litecoin", "ltc")),
    _crypto("DOT-USD", "Polkadot", "polkadot", "DOTUSD", ("polkadot",)),
    _crypto("BCH-USD", "Bitcoin Cash", "bitcoin-cash", "BCHUSD", ("bitcoin cash", "bch")),
    _crypto("PAXG-USD", "PAX Gold (gold-backed token)", "pax-gold", "PAXGUSD", ("pax gold", "paxg", "gold"),
            note="Tokenised gold: 1 PAXG is backed by one fine troy ounce. A crypto proxy for XAU/USD — "
                 "configure OANDA practice for spot XAU_USD."),
]


def _oanda(sym: str, name: str, asset_class: str, aliases: tuple[str, ...], price_inc: float) -> Instrument:
    base, quote = sym.split("_")
    return Instrument(symbol=sym, name=name, asset_class=asset_class, provider="oanda", base=base, quote=quote,
                      calendar="metal" if asset_class == "metal" else "fx", price_increment=price_inc,
                      size_increment=1.0, min_size=1.0, min_notional=1.0, aliases=aliases, allow_short=True)


OANDA = [
    _oanda("XAU_USD", "Gold / US Dollar", "metal", ("gold", "xau", "bullion"), 0.01),
    _oanda("XAG_USD", "Silver / US Dollar", "metal", ("silver", "xag"), 0.001),
    _oanda("EUR_USD", "Euro / US Dollar", "fx", ("euro", "eur/usd", "eurusd", "ecb"), 0.00001),
    _oanda("GBP_USD", "British Pound / US Dollar", "fx", ("sterling", "pound", "gbp/usd", "boe"), 0.00001),
    _oanda("USD_JPY", "US Dollar / Japanese Yen", "fx", ("yen", "usd/jpy", "boj"), 0.001),
    _oanda("AUD_USD", "Australian Dollar / US Dollar", "fx", ("aussie", "aud/usd", "rba"), 0.00001),
    _oanda("USD_CAD", "US Dollar / Canadian Dollar", "fx", ("loonie", "usd/cad"), 0.00001),
]


def _equity(sym: str, name: str, aliases: tuple[str, ...]) -> Instrument:
    return Instrument(symbol=sym, name=name, asset_class="equity", provider="alpaca", base=sym, quote="USD",
                      calendar="nyse", price_increment=0.01, size_increment=1.0, min_size=1.0, min_notional=1.0,
                      aliases=aliases, sec_ticker=sym if sym not in ("SPY", "QQQ") else None, allow_short=True)


EQUITIES = [
    _equity("SPY", "SPDR S&P 500 ETF", ("s&p 500", "spx", "spy")),
    _equity("QQQ", "Invesco QQQ (Nasdaq-100)", ("nasdaq", "qqq")),
    _equity("AAPL", "Apple Inc.", ("apple", "aapl", "iphone")),
    _equity("MSFT", "Microsoft Corp.", ("microsoft", "msft")),
    _equity("NVDA", "NVIDIA Corp.", ("nvidia", "nvda")),
    _equity("TSLA", "Tesla Inc.", ("tesla", "tsla")),
]


class InstrumentRegistry:
    def __init__(self, oanda: bool = False, alpaca: bool = False):
        self._items: dict[str, Instrument] = {i.symbol: i for i in CRYPTO}
        if oanda:
            self._items.update({i.symbol: i for i in OANDA})
        if alpaca:
            self._items.update({i.symbol: i for i in EQUITIES})

    def get(self, symbol: str) -> Instrument:
        try:
            return self._items[symbol.upper()]
        except KeyError:
            raise KeyError(f"unknown instrument '{symbol}'") from None

    def maybe(self, symbol: str) -> Instrument | None:
        return self._items.get(symbol.upper())

    def all(self) -> list[Instrument]:
        return list(self._items.values())

    def update_meta(self, symbol: str, **fields) -> None:
        inst = self._items.get(symbol)
        if inst is not None:
            self._items[symbol] = replace(inst, **{k: v for k, v in fields.items() if v is not None})

    def resolve(self, text: str) -> Instrument | None:
        """Resolve free text ('bitcoin', 'btc', 'BTC-USD', 'gold') to an instrument."""
        t = text.strip().lower().replace("/", "-")
        for inst in self._items.values():
            if t in (inst.symbol.lower(), inst.symbol.lower().replace("_", "-"), inst.base.lower(), inst.name.lower()):
                return inst
        for inst in self._items.values():
            if t in inst.aliases:
                return inst
        return None
