"""V46 Bot: escáner de todas las monedas -> Telegram (+ BingX opcional)."""
import asyncio
import logging
import time

import aiohttp
import numpy as np

import config
import engine
import sim
import sniper
from bingx import BingX
from feeds import Feed
from notify import Notifier
from trader import Trader

log = logging.getLogger("v46")


async def main():
    cfg = config.load()
    logging.basicConfig(level=getattr(logging, cfg.log_level, logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    conn = aiohttp.TCPConnector(limit=60, ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=conn) as session:
        feed = Feed(cfg, session)
        notify = Notifier(cfg, session)
        bx = BingX(cfg, session)
        trader = Trader(cfg, notify, bx, feed)
        selected = engine.selected_events(cfg.alert_selection, cfg.long_triggers, cfg.short_triggers)

        asyncio.create_task(notify.run_sender())
        store, mem, smem, scores = {}, {}, {}, {}
        queue = asyncio.Queue()
        stats = {"bars": 0, "last": 0.0, "start": time.time()}
        virt, last_sig = {}, {}  # operación virtual por moneda: una señal solo vale si no hay otra activa (como el Pine)
        vstats = {"n": 0, "w": 0, "l": 0, "r": 0.0}

        log.info("Obteniendo lista de monedas…")
        syms = await feed.universe()
        if cfg.trading_enabled:
            await feed.load_contracts()
        log.info("Universo: %d símbolos (%s)", len(syms), feed.source)
        if not syms:
            raise SystemExit("No hay símbolos. Baja MIN_QUOTE_VOLUME o revisa SYMBOLS.")
        log.info("Descargando histórico…")
        store.update(await feed.warmup(syms))
        syms = [s for s in syms if s in store]
        for s in syms:
            mem[s] = {}
            smem[s] = {}
        if cfg.strategy == "sniper":  # reproduce las últimas velas para llenar la memoria de disparadores
            for s in syms:
                a = store[s]
                for end in range(max(120, len(a) - cfg.trigger_window - 6), len(a) + 1):
                    r0 = engine.analyze(a[:end], cfg.params, mem[s], cfg.bar_ms)
                    if r0:
                        sniper.evaluate(a[:end], r0, smem[s], cfg)
        log.info("Listo: %d símbolos con histórico (fuente %s)", len(syms), feed.source)

        keep = cfg.history_bars + 100

        def get_last(s):
            a = store.get(s)
            return a[-1, 0] if a is not None and len(a) else 0.0

        async def on_candle(sym, row):
            arr = store.get(sym)
            if arr is None:
                return
            last = arr[-1, 0]
            if row[0] <= last:
                return
            if row[0] > last + cfg.bar_ms:  # hueco: rellenar por REST
                try:
                    need = int((row[0] - last) / cfg.bar_ms) + 2
                    for r in await feed.recent(sym, min(need, 300)):
                        if r[0] > store[sym][-1, 0] and r[0] < row[0]:
                            store[sym] = np.vstack((store[sym], r))
                except Exception as e:  # noqa
                    log.debug("relleno %s: %s", sym, e)
            store[sym] = np.vstack((store[sym], row))[-keep:]
            queue.put_nowait(sym)

        async def worker():
            while True:
                sym = await queue.get()
                try:
                    arr = store[sym]
                    stats["bars"] += 1
                    stats["last"] = time.time()
                    await trader.on_bar(sym, arr[-1])
                    vp = virt.get(sym)
                    if vp:
                        vr = sim.step(vp, arr[-1], cfg.fee_pct, cfg.max_trade_bars)
                        if vr["closed"]:
                            virt.pop(sym, None)
                            vstats["w" if vr["total"] > 0 else "l"] += 1
                            vstats["r"] += vr["total"] / vp["risk"]
                    res = engine.analyze(arr, cfg.params, mem[sym], cfg.bar_ms)
                    if not res:
                        continue
                    scores[sym] = res
                    plan = None
                    if cfg.strategy == "sniper":
                        side, plan = sniper.pick(sniper.evaluate(arr, res, smem[sym], cfg), cfg.min_score)
                    else:
                        side = engine.decide(res["events"], res, cfg)
                    if side and (sym in virt or res["t"] - last_sig.get(sym, 0) < cfg.cooldown_bars * cfg.bar_ms):
                        side, plan = None, None  # ya hay operación activa o está en enfriamiento
                    if side:
                        last_sig[sym] = res["t"]
                        vstats["n"] += 1
                        if plan:
                            virt[sym] = sim.new_pos(side, plan["entry"], plan["sl"], plan["tp1"], plan["tp2"], 1.0,
                                                    res["t"], cfg.partial, cfg.fee_pct, plan["trigger"])
                    shown = [e for e in res["events"] if e[0] in selected]
                    if shown or side:
                        notify.send(engine.format_alert(sym, cfg.timeframe, shown, res, side, plan))
                    if side:
                        await trader.on_signal(sym, side, res["close"], res["atr"], res["t"], res, plan)
                except Exception:
                    log.exception("error procesando %s", sym)
                if queue.qsize() == 0:
                    await asyncio.sleep(0)

        async def on_switch(n):
            notify.send(f"⚠️ Binance bloquea la región de este servidor. Uso BingX por sondeo ({n} monedas). "
                        "Para WebSocket, cambia la región de Railway a Europa o Singapur.")

        async def on_command(chat, text):
            cmd = text.split()[0].split("@")[0].lower()
            if cfg.tg_chat and chat != cfg.tg_chat:
                return "No autorizado." if cmd == "/start" else None
            if cmd == "/start":
                return (f"Tu chat_id es {chat}. " + ("" if cfg.tg_chat else "Ponlo en TELEGRAM_CHAT_ID y reinicia.")
                        + "\nComandos: /status /positions /top /pause /resume")
            if cmd == "/status":
                up = (time.time() - stats["start"]) / 3600
                return (f"Monedas: {len(syms)} · TF {cfg.timeframe} · Fuente {feed.source}\n"
                        f"Estrategia: {cfg.strategy}" + (f" (HTF {cfg.htf}, puntuación ≥{cfg.min_score:.0f})"
                                                       if cfg.strategy == "sniper" else "") + "\n"
                        f"Velas procesadas: {stats['bars']} · activo {up:.1f} h\n"
                        f"Trading: {'ON' if cfg.trading_enabled else 'OFF'} · "
                        f"{'REAL' if trader.live else 'PAPER/DRY'} · {'PAUSADO' if trader.paused else 'activo'}\n"
                        f"Señales: {vstats['n']} · cerradas G/P {vstats['w']}/{vstats['l']} · "
                        f"{vstats['r']:+.1f}R · en curso {len(virt)}\n"
                        f"Paper: equity {trader.equity:.2f} · abiertas {len(trader.paper)} · "
                        f"W/L {trader.stats['wins']}/{trader.stats['losses']} · PnL {trader.stats['pnl']:+.2f}")
            if cmd == "/positions":
                return trader.positions_text()
            if cmd == "/pause":
                trader.paused = True
                return "⏸ Operativa pausada (las alertas siguen)."
            if cmd == "/resume":
                trader.paused = False
                return "▶️ Operativa reanudada."
            if cmd == "/top":
                if not scores:
                    return "Aún sin datos."
                srt = sorted(scores.items(), key=lambda kv: kv[1]["confluence"])
                bear = ", ".join(f"{s} {r['confluence']:.0f}" for s, r in srt[:8])
                bull = ", ".join(f"{s} {r['confluence']:.0f}" for s, r in srt[::-1][:8])
                return f"🟢 Mayor confluencia:\n{bull}\n\n🔴 Menor confluencia:\n{bear}"
            return None

        if cfg.startup_message:
            notify.send(f"✅ V46 Bot iniciado · estrategia {cfg.strategy}\nMonedas: {len(syms)} ({feed.source}"
                        f"{' ' + cfg.binance_market if feed.source == 'binance' else ''}) · TF {cfg.timeframe}\n"
                        f"Alertas: {cfg.alert_selection} · Trading: "
                        f"{'REAL' if trader.live else ('PAPER' if cfg.trading_enabled else 'OFF')}")

        async with asyncio.TaskGroup() as tg:
            tg.create_task(worker())
            tg.create_task(notify.run_commands(on_command))
            tg.create_task(feed.stream(syms, on_candle, get_last, on_switch))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
