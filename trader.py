"""Gestión de riesgo, órdenes en BingX y paper trading (con TP1 parcial + break-even + TP2)."""
import json
import logging
import math
import os
from datetime import datetime, timezone

from bingx import BingX, BingXError
from feeds import to_bx

log = logging.getLogger("trader")


def _floor(x, p):
    m = 10 ** p
    return math.floor(x * m + 1e-9) / m


def _oid(d):
    try:
        return (d.get("order", d) or {}).get("orderId")
    except Exception:  # noqa
        return None


class Trader:
    def __init__(self, cfg, notify, bx: BingX, feed):
        self.cfg, self.notify, self.bx, self.feed = cfg, notify, bx, feed
        self.paused = False
        self.paper = {}
        self.live_pos = {}
        self.equity = cfg.paper_equity
        self.last_trade = {}
        self.day, self.day_count = None, 0
        self.stats = {"wins": 0, "losses": 0, "pnl": 0.0}
        self._lev_set = set()
        self._dual = None
        vol = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", ".")
        self.path = os.path.join(vol, "v46_state.json")
        self._load()

    @property
    def live(self):
        return self.cfg.trading_enabled and not self.cfg.dry_run

    # ----- estado -----
    def _load(self):
        try:
            with open(self.path) as f:
                d = json.load(f)
            self.paper, self.equity = d.get("paper", {}), d.get("equity", self.equity)
            self.stats = d.get("stats", self.stats)
            self.last_trade = d.get("last_trade", {})
            log.info("Estado paper restaurado: %d posiciones, equity %.2f", len(self.paper), self.equity)
        except Exception:
            pass

    def _save(self):
        try:
            with open(self.path, "w") as f:
                json.dump({"paper": self.paper, "equity": self.equity, "stats": self.stats,
                           "last_trade": self.last_trade}, f)
        except Exception as e:  # noqa
            log.debug("no se pudo guardar estado: %s", e)

    # ----- seguimiento de velas -----
    async def on_bar(self, sym, bar):
        hi, lo = float(bar[2]), float(bar[3])
        if sym in self.live_pos:
            await self._live_track(sym, hi, lo)
        pos = self.paper.get(sym)
        if not pos:
            return
        long = pos["side"] == "LONG"
        tp1 = pos.get("tp1", pos.get("tp"))
        tp2 = pos.get("tp2")
        for _ in range(2):
            pos = self.paper.get(sym)
            if not pos:
                return
            left = pos.setdefault("qty_left", pos["qty"])
            sl = pos["sl"]
            if (lo <= sl) if long else (hi >= sl):  # conservador: SL primero
                self._paper_close(sym, pos, sl, left, "BE" if pos.get("tp1_done") else "SL", final=True)
                return
            if not pos.get("tp1_done"):
                if (hi >= tp1) if long else (lo <= tp1):
                    if tp2 is None:
                        self._paper_close(sym, pos, tp1, left, "TP", final=True)
                        return
                    part = pos["qty"] * self.cfg.tp1_pct / 100
                    self._paper_close(sym, pos, tp1, part, "TP1", final=False)
                    pos["tp1_done"] = True
                    pos["sl"] = pos["entry"]
                    self._save()
                    continue
            elif tp2 is not None and ((hi >= tp2) if long else (lo <= tp2)):
                self._paper_close(sym, pos, tp2, left, "TP2", final=True)
                return
            return

    def _paper_close(self, sym, pos, px, qty, label, final):
        long = pos["side"] == "LONG"
        gross = (px - pos["entry"]) * qty * (1 if long else -1)
        net = gross - px * qty * self.cfg.fee_pct / 100  # la comisión de entrada ya se descontó al abrir
        self.equity += net
        self.stats["pnl"] += net
        pos["pnl"] = pos.get("pnl", 0.0) + net
        pos["qty_left"] = pos.get("qty_left", pos["qty"]) - qty
        if final:
            self.stats["wins" if pos["pnl"] > 0 else "losses"] += 1
            del self.paper[sym]
        self._save()
        icon = "✅" if label.startswith("TP") else ("➖" if label == "BE" else "❌")
        self.notify.send(f"{icon} PAPER {label} {sym} {pos['side']} @ {px:.6g}\n"
                         f"PnL tramo {net:+.2f}" + (f" · total {pos['pnl']:+.2f}" if final else " · SL a break-even")
                         + f" USDT · Equity {self.equity:.2f}")

    # ----- señal -----
    async def on_signal(self, sym, side, price, atr, t, res, plan=None):
        """plan = (sl, tp1, tp2) si la estrategia ya los calculó (Sniper)."""
        cfg = self.cfg
        if not cfg.trading_enabled or self.paused:
            return
        day = datetime.fromtimestamp(t / 1000, timezone.utc).date()
        if day != self.day:
            self.day, self.day_count = day, 0
        if self.day_count >= cfg.max_daily:
            return
        if t - self.last_trade.get(sym, 0) < cfg.cooldown_bars * cfg.bar_ms:
            return
        if plan:
            sl, tp1, tp2 = plan
            dist = abs(price - sl)
        else:
            dist = atr * cfg.sl_atr_mult
            sl = price - dist if side == "LONG" else price + dist
            tp1 = price + dist * cfg.rr if side == "LONG" else price - dist * cfg.rr
            tp2 = None
        if dist <= 0 or dist >= price:
            return
        if self.live:
            await self._live(sym, side, price, sl, tp1, tp2, dist, t)
        else:
            await self._paper(sym, side, price, sl, tp1, tp2, dist, t)

    def _size(self, equity, price, dist):
        cfg = self.cfg
        qty = equity * cfg.risk_pct / 100 / dist
        cap = equity * cfg.max_margin_pct / 100 * cfg.leverage / price
        return min(qty, cap)

    async def _paper(self, sym, side, price, sl, tp1, tp2, dist, t):
        if sym in self.paper or len(self.paper) >= self.cfg.max_open:
            return
        qty = self._size(self.equity, price, dist)
        if qty <= 0:
            return
        self.equity -= price * qty * self.cfg.fee_pct / 100
        self.paper[sym] = {"side": side, "entry": price, "sl": sl, "tp1": tp1, "tp2": tp2,
                           "qty": qty, "qty_left": qty, "t": t}
        self.last_trade[sym] = t
        self.day_count += 1
        self._save()
        tps = f"TP1 {tp1:.6g}" + (f" · TP2 {tp2:.6g}" if tp2 else "")
        self.notify.send(f"📝 PAPER {side} {sym} @ {price:.6g}\nSL {sl:.6g} · {tps} · qty {qty:.6g}\n"
                         f"Riesgo {self.cfg.risk_pct}% · Equity {self.equity:.2f}")

    async def _live(self, sym, side, price, sl, tp1, tp2, dist, t):
        cfg, bx = self.cfg, self.bx
        bsym = to_bx(sym)
        ct = self.feed.contracts.get(bsym)
        if not ct:
            log.info("%s no existe en BingX, solo alerta", sym)
            return
        try:
            opened = await bx.positions()
            if len(opened) >= cfg.max_open or any(p["symbol"] == bsym for p in opened):
                return
            equity = await bx.equity()
            qty = _floor(self._size(equity, price, dist), ct["qty_prec"])
            if qty <= 0 or qty < ct["min_qty"]:
                self.notify.send(f"⚠️ {sym}: cantidad {qty} bajo el mínimo ({ct['min_qty']}). No opero.")
                return
            if self._dual is None:
                self._dual = (cfg.position_mode == "hedge") if cfg.position_mode != "auto" else await bx.dual_side()
            if bsym not in self._lev_set:
                try:
                    await bx.set_margin(bsym, cfg.margin_mode)
                except BingXError as e:
                    log.debug("margin: %s", e)
                for sd in ("LONG", "SHORT") if self._dual else ("BOTH",):
                    try:
                        await bx.set_leverage(bsym, sd, cfg.leverage)
                    except BingXError as e:
                        log.debug("leverage: %s", e)
                self._lev_set.add(bsym)
            pp = ct["px_prec"]
            ps = side if self._dual else "BOTH"
            buy = side == "LONG"
            await bx.order(symbol=bsym, side="BUY" if buy else "SELL", positionSide=ps,
                           type="MARKET", quantity=qty)
        except Exception as e:  # noqa
            self.notify.send(f"❌ Error abriendo {side} {sym}: {e}")
            return
        self.last_trade[sym] = t
        self.day_count += 1
        close_side = "SELL" if buy else "BUY"
        extra = {} if self._dual else {"reduceOnly": "true"}
        q1 = _floor(qty * cfg.tp1_pct / 100, ct["qty_prec"]) if tp2 else qty
        q2 = _floor(qty - q1, ct["qty_prec"]) if tp2 else 0
        if tp2 and (q1 < ct["min_qty"] or q2 < ct["min_qty"]):
            q1, q2 = qty, 0  # no se puede partir: todo al TP1
        sl_id = None
        try:
            r = await bx.order(symbol=bsym, side=close_side, positionSide=ps, type="STOP_MARKET",
                               quantity=qty, stopPrice=round(sl, pp), workingType="MARK_PRICE", **extra)
            sl_id = _oid(r)
            await bx.order(symbol=bsym, side=close_side, positionSide=ps, type="TAKE_PROFIT_MARKET",
                           quantity=q1, stopPrice=round(tp1, pp), workingType="MARK_PRICE", **extra)
            if q2 > 0:
                await bx.order(symbol=bsym, side=close_side, positionSide=ps, type="TAKE_PROFIT_MARKET",
                               quantity=q2, stopPrice=round(tp2, pp), workingType="MARK_PRICE", **extra)
        except Exception as e:  # noqa
            try:
                await bx.order(symbol=bsym, side=close_side, positionSide=ps, type="MARKET",
                               quantity=qty, **extra)
                self.notify.send(f"🛑 No pude colocar SL/TP en {sym} ({e}). Posición CERRADA al instante.")
            except Exception as e2:  # noqa
                self.notify.send(f"🚨 URGENTE: {sym} abierta SIN SL/TP y no pude cerrarla: {e2}. Revisa BingX YA.")
            return
        if q2 > 0 and sl_id:
            self.live_pos[sym] = {"side": side, "entry": price, "sl": sl, "tp1": tp1, "tp2": tp2, "sl_id": sl_id,
                                  "q2": q2, "bsym": bsym, "ps": ps, "cs": close_side, "pp": pp,
                                  "extra": extra, "be": False}
        tps = f"TP1 {tp1:.6g}" + (f" · TP2 {tp2:.6g}" if q2 > 0 else "")
        self.notify.send(f"🚀 {side} {sym} @ ~{price:.6g}\nSL {sl:.6g} · {tps} · qty {qty}\n"
                         f"Riesgo {cfg.risk_pct}% · Apalancamiento {cfg.leverage}x")

    async def _live_track(self, sym, hi, lo):
        """Tras el TP1 mueve el SL a break-even (cancela el SL y crea otro en la entrada)."""
        p = self.live_pos[sym]
        long = p["side"] == "LONG"
        stop = p["entry"] if p["be"] else p["sl"]
        if ((lo <= stop) if long else (hi >= stop)) or ((hi >= p["tp2"]) if long else (lo <= p["tp2"])):
            del self.live_pos[sym]
            return
        if p["be"] or not ((hi >= p["tp1"]) if long else (lo <= p["tp1"])):
            return
        p["be"] = True
        try:
            await self.bx.cancel(p["bsym"], p["sl_id"])
            await self.bx.order(symbol=p["bsym"], side=p["cs"], positionSide=p["ps"], type="STOP_MARKET",
                                quantity=p["q2"], stopPrice=round(p["entry"], p["pp"]),
                                workingType="MARK_PRICE", **p["extra"])
            self.notify.send(f"🔒 {sym}: TP1 alcanzado, SL movido a break-even.")
        except Exception as e:  # noqa
            self.notify.send(f"⚠️ {sym}: TP1 alcanzado pero no pude mover el SL a break-even ({e}). Hazlo a mano.")

    # ----- info -----
    def positions_text(self):
        if self.live:
            return "Modo real: consulta tus posiciones en BingX."
        if not self.paper:
            return "Sin posiciones paper abiertas."
        return "\n".join(f"{s} {p['side']} @ {p['entry']:.6g} SL {p['sl']:.6g} TP1 {p.get('tp1', p.get('tp')):.6g}"
                         + (f" TP2 {p['tp2']:.6g}" if p.get("tp2") else "") + (" (BE)" if p.get("tp1_done") else "")
                         for s, p in self.paper.items())
