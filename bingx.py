"""Cliente firmado de BingX (perpetuos USDT-M, API v2)."""
import hashlib
import hmac
import time

import aiohttp


class BingXError(Exception):
    pass


class BingX:
    def __init__(self, cfg, session):
        self.key, self.secret, self.base, self.s = cfg.bingx_key, cfg.bingx_secret, cfg.bingx_base, session

    async def req(self, method, path, params=None):
        p = dict(params or {})
        p["timestamp"] = int(time.time() * 1000)
        p["recvWindow"] = 5000
        qs = "&".join(f"{k}={p[k]}" for k in sorted(p))
        sig = hmac.new(self.secret.encode(), qs.encode(), hashlib.sha256).hexdigest()
        url = f"{self.base}{path}?{qs}&signature={sig}"
        async with self.s.request(method, url, headers={"X-BX-APIKEY": self.key},
                                  timeout=aiohttp.ClientTimeout(total=20)) as r:
            j = await r.json(content_type=None)
        if str(j.get("code", 0)) != "0":
            raise BingXError(f"{path}: {j.get('code')} {j.get('msg')}")
        return j.get("data")

    async def equity(self):
        d = await self.req("GET", "/openApi/swap/v2/user/balance")
        b = d.get("balance", d) if isinstance(d, dict) else d
        if isinstance(b, list):
            b = b[0]
        return float(b.get("equity") or b.get("balance") or 0)

    async def positions(self):
        d = await self.req("GET", "/openApi/swap/v2/user/positions")
        return [p for p in (d or []) if abs(float(p.get("positionAmt", 0) or 0)) > 0]

    async def dual_side(self):
        d = await self.req("GET", "/openApi/swap/v1/positionSide/dual")
        return bool(d.get("dualSidePosition")) if isinstance(d, dict) else True

    async def set_margin(self, symbol, mode):
        return await self.req("POST", "/openApi/swap/v2/trade/marginType",
                              {"symbol": symbol, "marginType": mode})

    async def set_leverage(self, symbol, side, lev):
        return await self.req("POST", "/openApi/swap/v2/trade/leverage",
                              {"symbol": symbol, "side": side, "leverage": lev})

    async def order(self, **kw):
        return await self.req("POST", "/openApi/swap/v2/trade/order", kw)

    async def cancel(self, symbol, order_id):
        return await self.req("DELETE", "/openApi/swap/v2/trade/order",
                              {"symbol": symbol, "orderId": order_id})
