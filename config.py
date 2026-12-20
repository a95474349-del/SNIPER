"""Configuración desde variables de entorno."""
import json
import os
from dataclasses import dataclass, field

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:  # pragma: no cover
    pass

TF_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
    "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000,
}

DEFAULT_LONG = [
    "Confirmed Bullish Breakout", "Confirmed Bullish Retest", "Confirmed Support Reaction",
    "Confirmed Downside Liquidity Sweep", "Confirmed Bullish RSI Divergence",
]
DEFAULT_SHORT = [
    "Confirmed Bearish Breakdown", "Confirmed Bearish Retest", "Confirmed Resistance Reaction",
    "Confirmed Upside Liquidity Sweep", "Confirmed Bearish RSI Divergence",
]


def _s(k, d=""):
    v = os.getenv(k)
    return d if v is None or v.strip() == "" else v.strip()


def _b(k, d):
    v = os.getenv(k)
    if v is None or v.strip() == "":
        return d
    return v.strip().lower() in ("1", "true", "yes", "y", "on", "si", "sí")


def _i(k, d):
    try:
        return int(float(_s(k, str(d))))
    except ValueError:
        return d


def _f(k, d):
    try:
        return float(_s(k, str(d)))
    except ValueError:
        return d


def _list(k, d):
    v = _s(k, "")
    return [x.strip() for x in v.split(",") if x.strip()] if v else list(d)


@dataclass
class Config:
    symbols: list = field(default_factory=lambda: ["ALL"])
    timeframe: str = "3m"
    history_bars: int = 600
    data_source: str = "binance"
    binance_market: str = "futures"
    min_quote_volume: float = 3_000_000
    max_symbols: int = 0
    exclude: list = field(default_factory=list)
    log_level: str = "INFO"

    tg_token: str = ""
    tg_chat: str = ""
    alert_selection: str = "Triggers"
    startup_message: bool = True

    trading_enabled: bool = False
    dry_run: bool = True
    bingx_key: str = ""
    bingx_secret: str = ""
    bingx_base: str = "https://open-api.bingx.com"
    position_mode: str = "auto"
    margin_mode: str = "ISOLATED"
    leverage: int = 5
    risk_pct: float = 1.0
    sl_atr_mult: float = 1.5
    rr: float = 2.0
    max_margin_pct: float = 30.0
    max_open: int = 3
    max_daily: int = 10
    cooldown_bars: int = 8
    min_conf_long: float = 60
    min_conf_short: float = 40
    min_adx: float = 0
    paper_equity: float = 1000.0
    fee_pct: float = 0.05
    long_triggers: list = field(default_factory=lambda: list(DEFAULT_LONG))
    short_triggers: list = field(default_factory=lambda: list(DEFAULT_SHORT))
    params: dict = field(default_factory=dict)
    strategy: str = "sniper"
    sniper: dict = field(default_factory=dict)
    tp1_pct: float = 50.0
    heartbeat_min: int = 60

    @property
    def bar_ms(self):
        return TF_MS[self.timeframe]


def load() -> Config:
    c = Config()
    syms = _list("SYMBOLS", ["ALL"])
    c.symbols = ["ALL"] if any(s.upper() == "ALL" for s in syms) else [s.upper().replace("-", "") for s in syms]
    c.timeframe = _s("TIMEFRAME", "3m")
    if c.timeframe not in TF_MS:
        raise SystemExit(f"TIMEFRAME inválido: {c.timeframe}. Usa uno de {list(TF_MS)}")
    c.history_bars = max(250, min(_i("HISTORY_BARS", 600), 1400))
    c.data_source = _s("DATA_SOURCE", "binance").lower()
    c.binance_market = _s("BINANCE_MARKET", "futures").lower()
    c.min_quote_volume = _f("MIN_QUOTE_VOLUME", 3_000_000)
    c.max_symbols = _i("MAX_SYMBOLS", 0)
    c.exclude = [x.upper() for x in _list("EXCLUDE_SYMBOLS", [])]
    c.log_level = _s("LOG_LEVEL", "INFO").upper()
    c.tg_token = _s("TELEGRAM_BOT_TOKEN")
    c.tg_chat = _s("TELEGRAM_CHAT_ID")
    c.alert_selection = _s("ALERT_SELECTION", "Triggers")
    c.startup_message = _b("SEND_STARTUP_MESSAGE", True)
    c.trading_enabled = _b("TRADING_ENABLED", False)
    c.dry_run = _b("DRY_RUN", True)
    c.bingx_key = _s("BINGX_API_KEY")
    c.bingx_secret = _s("BINGX_API_SECRET")
    c.bingx_base = _s("BINGX_BASE_URL", "https://open-api.bingx.com").rstrip("/")
    c.position_mode = _s("POSITION_MODE", "auto").lower()
    c.margin_mode = _s("MARGIN_MODE", "ISOLATED").upper()
    c.leverage = _i("LEVERAGE", 5)
    c.risk_pct = _f("RISK_PCT", 1.0)
    c.sl_atr_mult = _f("SL_ATR_MULT", 1.5)
    c.rr = _f("RR", 2.0)
    c.max_margin_pct = _f("MAX_MARGIN_PCT", 30)
    c.max_open = _i("MAX_OPEN_POSITIONS", 3)
    c.max_daily = _i("MAX_DAILY_TRADES", 10)
    c.cooldown_bars = _i("COOLDOWN_BARS", 8)
    c.min_conf_long = _f("MIN_CONFLUENCE_LONG", 60)
    c.min_conf_short = _f("MIN_CONFLUENCE_SHORT", 40)
    c.min_adx = _f("MIN_ADX", 0)
    c.paper_equity = _f("PAPER_EQUITY", 1000)
    c.fee_pct = _f("FEE_PCT", 0.05)
    c.long_triggers = _list("LONG_TRIGGERS", DEFAULT_LONG)
    c.short_triggers = _list("SHORT_TRIGGERS", DEFAULT_SHORT)
    try:
        c.params = json.loads(_s("V46_PARAMS", "{}"))
    except json.JSONDecodeError:
        c.params = {}
    c.strategy = _s("STRATEGY", "sniper").lower()
    c.tp1_pct = _f("TP1_PCT", 50)
    c.heartbeat_min = _i("HEARTBEAT_MIN", 60)
    sn = {}
    for key, env, conv in (("htf", "SNIPER_HTF", str), ("min_score", "SNIPER_MIN_SCORE", float),
                           ("min_adx", "SNIPER_MIN_ADX", float), ("trigger_window", "SNIPER_TRIGGER_WINDOW", int),
                           ("vol_min_rel", "SNIPER_VOL_MIN_REL", float),
                           ("vol_min_pressure", "SNIPER_MIN_PRESSURE", float),
                           ("max_extension", "SNIPER_MAX_EXT", float), ("tp1_r", "SNIPER_TP1R", float),
                           ("tp2_r", "SNIPER_TP2R", float)):
        if _s(env):
            try:
                sn[key] = conv(_s(env))
            except ValueError:
                pass
    for key, env in (("require_htf", "SNIPER_REQUIRE_HTF"), ("require_ema", "SNIPER_REQUIRE_EMA"),
                     ("vol_require_pressure", "SNIPER_REQUIRE_PRESSURE"), ("ema_cross_trigger", "SNIPER_EMA_CROSS")):
        if _s(env):
            sn[key] = _b(env, True)
    try:
        sn.update(json.loads(_s("SNIPER_PARAMS", "{}")))
    except json.JSONDecodeError:
        pass
    c.sniper = sn
    return c
