"""Datos de mercado: universo completo, histórico REST, WebSocket de Binance y respaldo BingX."""
import asyncio
import json
import logging
import time

import aiohttp
import numpy as np

log = logging.getLogger("feeds")

BN_REST = {"futures": "https://fapi.binance.com", "spot": "https://api.binance.com"}
BN_WS = {"futures": "wss://fstream.binance.com/stream?streams=",
         "spot": "wss://stream.binance.com:9443/stream?streams="}
BX = "https://open-api.bingx.com"
STABLES = {"USDC", "FDUSD", "TUSD", "BUSD", "DAI", "USDP", "EUR", "EURI", "AEUR", "USDE", "USD1", "XUSD", "UST"}


class Blocked(Exception):
    """Binance bloquea la región (HTTP 451/403)."""


def est_tbv(o, h, l, c, v):
    """Volumen comprador estimado (posición del cierre en la vela) cuando no hay dato real de taker."""
    return v * ((c - l) / (h - l)) if h > l else v / 2


def to_bx(s):
    return s[:-4] + "-USDT" if s.endswith("USDT") else s


def from_bx(s):
    return s.replace("-", "")


class Feed:
    def __init__(self, cfg, session):
        self.cfg, self.s = cfg, session
        self.source = cfg.data_source if cfg.data_source in ("binance", "bingx") else "binance"
        self.tf, self.iv = cfg.timeframe, cfg.bar_ms
        self.contracts = {}
        self.sem = asyncio.Semaphore(8)
        self._bx_lock = asyncio.Lock()

    # ---------------- HTTP ----------------
    async def _get(self, url, params=None, tries=4):
        last = None
        for i in range(tries):
            if "bingx" in url:
                async with self._bx_lock:
                    await asyncio.sleep(0.11)
            try:
                async with self.s.get(url, params=params, timeout=aiohttp.ClientTimeout(total=25)) as r:
                    if r.status in (451, 403) and "binance" in url:
                        raise Blocked(f"HTTP {r.status}")
                    if r.status in (429, 418):
                        await asyncio.sleep(min(int(r.headers.get("Retry-After", "5")), 60))
                        continue
                    if r.status >= 500:
                        await asyncio.sleep(1 + i)
                        continue
                    if r.status >= 400:
                        raise RuntimeError(f"HTTP {r.status} {url}")
                    return await r.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last = e
                await asyncio.sleep(1 + i)
        raise RuntimeError(f"GET {url} falló: {last}")

    # ---------------- Universo ----------------
    def _filter(self, pairs):
        """pairs: [(symbol, quoteVolume)] -> lista final de símbolos."""
        cfg = self.cfg
        pairs = [(s, v) for s, v in pairs if v >= cfg.min_quote_volume and s not in cfg.exclude]
        pairs.sort(key=lambda x: -x[1])
        if cfg.max_symbols > 0:
            pairs = pairs[:cfg.max_symbols]
        return [s for s, _ in pairs]

    async def _bn_universe(self):
        base = BN_REST[self.cfg.binance_market]
        fut = self.cfg.binance_market == "futures"
        info = await self._get(base + ("/fapi/v1/exchangeInfo" if fut else "/api/v3/exchangeInfo"))
        tick = await self._get(base + ("/fapi/v1/ticker/24hr" if fut else "/api/v3/ticker/24hr"))
        vol = {t["symbol"]: float(t.get("quoteVolume") or 0) for t in tick}
        out = []
        for s in info["symbols"]:
            if s.get("quoteAsset") != "USDT" or s.get("status") != "TRADING":
                continue
            base_a = s.get("baseAsset", "")
            if base_a in STABLES or base_a.endswith(("UP", "DOWN", "BULL", "BEAR")) and not fut:
                continue
            if fut and s.get("contractType") != "PERPETUAL":
                continue
            if not fut and not s.get("isSpotTradingAllowed", True):
                continue
            out.append((s["symbol"], vol.get(s["symbol"], 0.0)))
        return self._filter(out)

    async def load_contracts(self):
        if self.contracts:
            return
        d = await self._get(BX + "/openApi/swap/v2/quote/contracts")
        for c in d.get("data", []):
            if c.get("currency", "USDT") == "USDT" and int(c.get("status", 1)) == 1:
                self.contracts[c["symbol"]] = {
                    "qty_prec": int(c.get("quantityPrecision", 3)),
                    "px_prec": int(c.get("pricePrecision", 4)),
                    "min_qty": float(c.get("tradeMinQuantity", 0) or 0),
                }

    async def _bx_universe(self):
        await self.load_contracts()
        d = await self._get(BX + "/openApi/swap/v2/quote/ticker")
        out = []
        for t in d.get("data", []):
            sym = t.get("symbol", "")
            if sym not in self.contracts:
                continue
            try:
                qv = float(t.get("quoteVolume") or 0) or float(t.get("volume") or 0) * float(t.get("lastPrice") or 0)
            except (TypeError, ValueError):
                qv = 0.0
            if from_bx(sym).replace("USDT", "") in STABLES:
                continue
            out.append((from_bx(sym), qv))
        return self._filter(out)

    async def universe(self):
        explicit = self.cfg.symbols != ["ALL"]
        syms = list(self.cfg.symbols) if explicit else None
        if self.source == "binance":
            try:
                if syms is None:
                    syms = await self._bn_universe()
                else:
                    await self._get(BN_REST[self.cfg.binance_market] + "/api/v3/ping" if self.cfg.binance_market == "spot"
                                    else BN_REST["futures"] + "/fapi/v1/ping")
            except Blocked:
                log.warning("Binance bloquea esta región (451). Cambio a BingX.")
                self.source = "bingx"
        if self.source == "bingx":
            if syms is None:
                syms = await self._bx_universe()
            else:
                await self.load_contracts()
                syms = [s for s in syms if to_bx(s) in self.contracts]
        return syms

    # ---------------- Histórico ----------------
    async def history(self, sym, n):
        now = time.time() * 1000
        if self.source == "binance":
            base = BN_REST[self.cfg.binance_market]
            path = "/fapi/v1/klines" if self.cfg.binance_market == "futures" else "/api/v3/klines"
            rows = await self._get(base + path, {"symbol": sym, "interval": self.tf, "limit": n})
            arr = [[float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]),
                    float(r[9]) if len(r) > 9 else est_tbv(float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))]
                   for r in rows]
        else:
            d = await self._get(BX + "/openApi/swap/v3/quote/klines",
                                {"symbol": to_bx(sym), "interval": self.tf, "limit": min(n, 1000)})
            arr = [[float(r["time"]), float(r["open"]), float(r["high"]), float(r["low"]),
                    float(r["close"]), float(r["volume"]),
                    est_tbv(float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), float(r["volume"]))]
                   for r in d.get("data", [])]
        arr = np.array(arr, float).reshape(-1, 7)
        if len(arr):
            arr = arr[np.argsort(arr[:, 0])]
            arr = arr[arr[:, 0] + self.iv <= now]
        return arr

    async def warmup(self, syms):
        out = {}
        blocked = False

        async def one(s):
            async with self.sem:
                try:
                    arr = await self.history(s, self.cfg.history_bars)
                except Blocked:
                    raise
                except Exception as e:  # noqa
                    log.debug("sin histórico %s: %s", s, e)
                    return
            if len(arr) >= 120:
                out[s] = arr

        try:
            async with asyncio.TaskGroup() as tg:
                for s in syms:
                    tg.create_task(one(s))
        except* Blocked:
            blocked = True
        if blocked and self.source == "binance":
            log.warning("Binance bloqueado durante el precalentamiento. Cambio a BingX.")
            self.source = "bingx"
            await self.load_contracts()
            syms = [s for s in syms if to_bx(s) in self.contracts]
            return await self.warmup(syms)
        return out

    async def recent(self, sym, limit):
        return await self.history(sym, limit)

    # ---------------- Streaming ----------------
    async def _ws_chunk(self, syms, on_candle):
        url = BN_WS[self.cfg.binance_market] + "/".join(f"{s.lower()}@kline_{self.tf}" for s in syms)
        backoff = 1
        while True:
            try:
                async with self.s.ws_connect(url, heartbeat=20, receive_timeout=90, max_msg_size=0) as ws:
                    log.info("WebSocket Binance conectado (%d símbolos)", len(syms))
                    backoff = 1
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            if '"x":true' not in msg.data:  # ahorra CPU: solo velas cerradas
                                continue
                            k = json.loads(msg.data).get("data", {}).get("k")
                            if k and k.get("x"):
                                o_, h_, l_, c_, v_ = (float(k[x]) for x in ("o", "h", "l", "c", "v"))
                                tb = float(k["V"]) if k.get("V") is not None else est_tbv(o_, h_, l_, c_, v_)
                                await on_candle(k["s"], np.array([k["t"], o_, h_, l_, c_, v_, tb], float))
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
            except aiohttp.WSServerHandshakeError as e:
                if e.status in (451, 403):
                    raise Blocked(str(e))
                log.warning("WS handshake %s", e.status)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                log.warning("WS caído (%s). Reconectando…", e)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)

    async def _poll_one(self, s, on_candle, get_last):
        try:
            rows = await self.recent(s, 3)
        except Exception as e:  # noqa
            log.debug("poll %s: %s", s, e)
            return
        for r in rows:
            if r[0] > get_last(s):
                await on_candle(s, r)

    async def _poll(self, syms, on_candle, get_last):
        log.info("Modo sondeo BingX activo (%d símbolos)", len(syms))
        while True:
            now = time.time() * 1000
            nxt = (now // self.iv + 1) * self.iv + 3000
            await asyncio.sleep(max(0.5, (nxt - now) / 1000))
            await asyncio.gather(*[self._poll_one(s, on_candle, get_last) for s in syms])

    async def stream(self, syms, on_candle, get_last, on_switch):
        while True:
            if self.source == "binance":
                blocked = False
                try:
                    async with asyncio.TaskGroup() as tg:
                        for i in range(0, len(syms), 100):
                            tg.create_task(self._ws_chunk(syms[i:i + 100], on_candle))
                except* Blocked:
                    blocked = True
                if blocked:
                    self.source = "bingx"
                    await self.load_contracts()
                    syms = [s for s in syms if to_bx(s) in self.contracts]
                    await on_switch(len(syms))
            else:
                await self._poll(syms, on_candle, get_last)
