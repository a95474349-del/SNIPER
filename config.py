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
    timeframe: str = "15m"
    history_bars: int = 400
    data_source: str = "binance"
    binance_market: str = "futures"
    min_quote_volume: float = 3_000_000
    max_symbols: int = 0
    exclude: list = field(default_factory=list)
    log_level: str = "INFO"

    tg_token: str = ""
    tg_chat: str = ""
    alert_selection: str = "Signals"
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

    # ---- Estrategia Sniper (port del Pine) ----
    strategy: str = "sniper"          # sniper | basic
    htf: str = "auto"                 # temporalidad superior para el sesgo
    min_score: float = 70
    trigger_window: int = 3
    require_htf: bool = True
    sn_min_adx: float = 18
    max_ext_atr: float = 1.5
    micro_lookback: int = 12
    swing_bars: int = 5
    min_risk_atr: float = 0.8
    max_risk_atr: float = 2.5
    tp1_r: float = 1.5
    tp2_r: float = 3.0
    partial: bool = False             # True: 50 % en TP1 + break-even + resto en TP2 (solo paper/backtest)
    max_trade_bars: int = 60          # salida por tiempo (solo paper/backtest)
    heartbeat_min: int = 60           # aviso "sin señales" con el motivo (0 = desactivado)

    @property
    def bar_ms(self):
        return TF_MS[self.timeframe]

    @property
    def htf_ms(self):
        return TF_MS[self.htf]


def pick_htf(tf, wanted="auto"):
    """Temporalidad superior válida: múltiplo exacto de tf. auto = la menor con >= 4x."""
    base = TF_MS[tf]
    if wanted in TF_MS and TF_MS[wanted] % base == 0 and TF_MS[wanted] > base:
        return wanted
    for ratio in (4, 2):
        for k, ms in sorted(TF_MS.items(), key=lambda kv: kv[1]):
            if ms % base == 0 and ms >= ratio * base:
                return k
    return tf


def load() -> Config:
    c = Config()
    syms = _list("SYMBOLS", ["ALL"])
    c.symbols = ["ALL"] if any(s.upper() == "ALL" for s in syms) else [s.upper().replace("-", "") for s in syms]
    c.timeframe = _s("TIMEFRAME", "15m")
    if c.timeframe not in TF_MS:
        raise SystemExit(f"TIMEFRAME inválido: {c.timeframe}. Usa uno de {list(TF_MS)}")
    c.history_bars = max(250, min(_i("HISTORY_BARS", 400), 1400))
    c.data_source = _s("DATA_SOURCE", "binance").lower()
    c.binance_market = _s("BINANCE_MARKET", "futures").lower()
    c.min_quote_volume = _f("MIN_QUOTE_VOLUME", 3_000_000)
    c.max_symbols = _i("MAX_SYMBOLS", 0)
    c.exclude = [x.upper() for x in _list("EXCLUDE_SYMBOLS", [])]
    c.log_level = _s("LOG_LEVEL", "INFO").upper()
    c.tg_token = _s("TELEGRAM_BOT_TOKEN")
    c.tg_chat = _s("TELEGRAM_CHAT_ID")
    c.alert_selection = _s("ALERT_SELECTION", "Signals")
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
    if c.strategy not in ("sniper", "basic"):
        c.strategy = "sniper"
    c.htf = pick_htf(c.timeframe, _s("SNIPER_HTF", "auto").lower())
    c.min_score = _f("SNIPER_MIN_SCORE", 70)
    c.trigger_window = max(1, _i("SNIPER_TRIGGER_WINDOW", 3))
    c.require_htf = _b("SNIPER_REQUIRE_HTF", True)
    c.sn_min_adx = _f("SNIPER_MIN_ADX", 18)
    c.max_ext_atr = _f("SNIPER_MAX_EXTENSION", 1.5)
    c.micro_lookback = max(3, _i("SNIPER_MICRO_LOOKBACK", 12))
    c.swing_bars = max(2, _i("SNIPER_SWING_BARS", 5))
    c.min_risk_atr = _f("SNIPER_MIN_RISK_ATR", 0.8)
    c.max_risk_atr = _f("SNIPER_MAX_RISK_ATR", 2.5)
    c.tp1_r = _f("SNIPER_TP1_R", 1.5)
    c.tp2_r = _f("SNIPER_TP2_R", 3.0)
    c.partial = _b("PARTIAL_AT_TP1", False)
    c.max_trade_bars = _i("MAX_TRADE_BARS", 60)
    c.heartbeat_min = _i("HEARTBEAT_MINUTES", 60)
    if c.strategy == "sniper":  # el sesgo HTF necesita ~60 velas HTF de historial
        need = int(60 * TF_MS[c.htf] / TF_MS[c.timeframe]) + 150
        c.history_bars = max(c.history_bars, min(need, 1400))
    return c
