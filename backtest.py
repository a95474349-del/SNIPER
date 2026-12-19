"""Backtest del bot sobre histórico (misma lógica que en vivo: engine + sniper + sim).

Uso:
  python backtest.py --top 30 --tf 3m --bars 20000 --compare
  python backtest.py --symbols BTCUSDT,ETHUSDT --tf 15m --bars 8000 --min-score 60,70,80
  python backtest.py --source synthetic --top 20 --tf 15m --bars 3000      # autotest sin red

Notas: cada símbolo se simula por separado (no aplica MAX_OPEN_POSITIONS global). Entrada al cierre de la
vela de señal; si SL y TP caen en la misma vela cuenta el SL; comisiones en ambos lados (FEE_PCT).
Los resultados son estimaciones pasadas: no garantizan nada a futuro.
"""
import argparse
import asyncio
import copy
import time
from concurrent.futures import ProcessPoolExecutor

import aiohttp
import numpy as np

import config
import engine
import sim
import sniper
from feeds import BN_REST, BX, Feed, to_bx


# ------------------------------------------------------------------ datos
def synth(n, seed, bar_ms):
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(0, 0.004, n) + 0.0004 * np.sin(np.arange(n) / 30)))
    o = np.concatenate(([c[0]], c[:-1]))
    h = np.maximum(o, c) * (1 + r.uniform(0, 0.004, n))
    l = np.minimum(o, c) * (1 - r.uniform(0, 0.004, n))
    v = r.uniform(100, 1000, n)
    t = 1_700_000_000_000 + np.arange(n) * bar_ms
    return np.column_stack((t, o, h, l, c, v))


async def fetch(session, source, sym, tf, bars, iv):
    now = time.time() * 1000
    rows, end = [], int(now)
    while len(rows) < bars:
        if source == "binance":
            url, p = BN_REST["futures"] + "/fapi/v1/klines", {"symbol": sym, "interval": tf, "limit": 1500, "endTime": end}
        else:
            url, p = BX + "/openApi/swap/v3/quote/klines", {"symbol": to_bx(sym), "interval": tf, "limit": 1000, "endTime": end}
        async with session.get(url, params=p, timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status in (451, 403):
                raise RuntimeError(f"{source} bloqueado (HTTP {r.status}). Prueba --source bingx o ejecútalo desde otra región.")
            j = await r.json(content_type=None)
        if source == "binance":
            chunk = [[float(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in j]
        else:
            chunk = [[float(x["time"]), float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"]),
                      float(x["volume"])] for x in j.get("data", [])]
        if not chunk:
            break
        chunk.sort()
        rows = chunk + rows
        new_end = int(chunk[0][0]) - 1
        if new_end >= end:
            break
        end = new_end
        await asyncio.sleep(0.12)
    a = np.array(rows, float).reshape(-1, 6)
    if not len(a):
        return a
    a = a[np.unique(a[:, 0], return_index=True)[1]]
    a = a[a[:, 0] + iv <= now]
    return a[-bars:]


async def load(cfg, args):
    iv = cfg.bar_ms
    if args.source == "synthetic":
        n = args.top or 10
        syms = [f"SYN{i}USDT" for i in range(n)]
        return {s: synth(args.bars, i + 1, iv) for i, s in enumerate(syms)}
    async with aiohttp.ClientSession() as session:
        if args.symbols:
            syms = [s.strip().upper().replace("-", "") for s in args.symbols.split(",") if s.strip()]
        else:
            cfg.max_symbols = args.top or 20
            cfg.symbols = ["ALL"]
            feed = Feed(cfg, session)
            feed.source = args.source
            syms = await feed.universe()
        data = {}
        sem = asyncio.Semaphore(4)

        async def one(s):
            async with sem:
                try:
                    a = await fetch(session, args.source, s, cfg.timeframe, args.bars, iv)
                except RuntimeError:
                    raise
                except Exception as e:  # noqa
                    print(f"  sin datos {s}: {e}")
                    return
                if len(a) > 400:
                    data[s] = a
                    print(f"  {s}: {len(a)} velas")

        await asyncio.gather(*[one(s) for s in syms])
        return data


# ------------------------------------------------------------------ señales
def gen_signals(sym, arr, cfg):
    """Pasada cara: analiza cada vela y guarda las candidatas del Sniper (independiente de la gestión)."""
    mem, smem = {}, {}
    keep = cfg.history_bars + 100
    ratio = cfg.htf_ms / cfg.bar_ms
    start = int(max(300, 56 * ratio + 20))
    out = []
    for end in range(start, len(arr) + 1):
        w = arr[max(0, end - keep):end]
        res = engine.analyze(w, cfg.params, mem, cfg.bar_ms)
        if not res:
            continue
        sn = sniper.evaluate(w, res, smem, cfg)
        if sn["long_ok"] or sn["short_ok"]:
            sn["i"] = end - 1
            out.append(sn)
    return sym, out


# ------------------------------------------------------------------ gestión
def simulate(arr, sigs, cfg, min_score, partial):
    by_i = {s["i"]: s for s in sigs}
    trades, pos, last_entry = [], None, -10 ** 9
    for i in range(len(arr)):
        if pos is not None:
            r = sim.step(pos, arr[i], cfg.fee_pct, cfg.max_trade_bars)
            if r["closed"]:
                pos["total"] = r["total"]
                pos["why"] = "+".join(f["why"] for f in r["fills"]) if len(r["fills"]) > 1 else r["fills"][-1]["why"]
                trades.append(pos)
                pos = None
        sg = by_i.get(i)
        if sg and pos is None and i - last_entry >= cfg.cooldown_bars:
            side, plan = sniper.pick(sg, min_score)
            if side:
                pos = sim.new_pos(side, plan["entry"], plan["sl"], plan["tp1"], plan["tp2"], 1.0,
                                  float(arr[i, 0]), partial, cfg.fee_pct, plan["trigger"])
                pos["score"] = plan["score"]
                last_entry = i
    return trades


def summarize(trades):
    if not trades:
        return None
    r = np.array([t["total"] / t["risk"] for t in trades])
    wins, losses = r[r > 0], r[r <= 0]
    order = np.argsort([t["t"] for t in trades])
    eq = np.cumsum(r[order])
    dd = float(np.max(np.maximum.accumulate(eq) - eq)) if len(eq) else 0.0
    return {"n": len(r), "win": 100 * len(wins) / len(r), "avg": float(r.mean()), "sum": float(r.sum()),
            "pf": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else float("inf"), "dd": dd}


def row(label, s):
    if not s:
        return f"  {label:<28} sin operaciones"
    return (f"  {label:<28} n={s['n']:<5} acierto {s['win']:5.1f}%  R medio {s['avg']:+.3f}  "
            f"PF {s['pf']:.2f}  total {s['sum']:+.1f}R  DD máx {s['dd']:.1f}R")


def group(trades, key):
    g = {}
    for t in trades:
        g.setdefault(key(t), []).append(t)
    return dict(sorted(g.items(), key=lambda kv: -len(kv[1])))


def report(title, trades, detail=True):
    print(f"\n=== {title} ===")
    print(row("TOTAL", summarize(trades)))
    if not detail or not trades:
        return
    print(" Por lado:")
    for k, v in group(trades, lambda t: t["side"]).items():
        print(row(k, summarize(v)))
    print(" Por disparador:")
    for k, v in group(trades, lambda t: t["trigger"] or "?").items():
        print(row(k, summarize(v)))
    print(" Por salida:")
    for k, v in group(trades, lambda t: t["why"]).items():
        print(row(k, summarize(v)))
    print(" Por puntuación:")
    for k, v in group(trades, lambda t: "90-100" if t["score"] >= 90 else "80-89" if t["score"] >= 80 else
                      "70-79" if t["score"] >= 70 else "<70").items():
        print(row(k, summarize(v)))


# ------------------------------------------------------------------ main
def apply_overrides(cfg, items):
    for it in items or []:
        k, _, v = it.partition("=")
        if not hasattr(cfg, k):
            raise SystemExit(f"--set: campo desconocido {k}")
        cur = getattr(cfg, k)
        setattr(cfg, k, (v.lower() in ("1", "true", "yes", "on")) if isinstance(cur, bool) else type(cur)(v))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default="")
    ap.add_argument("--top", type=int, default=0, help="N monedas de más volumen (o nº de series sintéticas)")
    ap.add_argument("--tf", default="")
    ap.add_argument("--bars", type=int, default=10000)
    ap.add_argument("--source", default="binance", choices=["binance", "bingx", "synthetic"])
    ap.add_argument("--min-score", default="", help="uno o varios, separados por coma (ej. 60,70,80)")
    ap.add_argument("--partial", action="store_true", help="50%% en TP1 + break-even + TP2")
    ap.add_argument("--compare", action="store_true", help="compara modo simple vs parcial")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--set", action="append", help="campo=valor de Config (p. ej. --set tp1_r=1.2)")
    args = ap.parse_args()

    cfg = config.load()
    if args.tf:
        cfg.timeframe = args.tf
        cfg.htf = config.pick_htf(cfg.timeframe, "auto")
    apply_overrides(cfg, args.set)
    cfg.strategy = "sniper"
    scores = [float(x) for x in args.min_score.split(",")] if args.min_score else [cfg.min_score]

    print(f"Backtest · TF {cfg.timeframe} · HTF {cfg.htf} · fuente {args.source} · comisión {cfg.fee_pct}%/lado")
    data = asyncio.run(load(cfg, args))
    if not data:
        raise SystemExit("Sin datos.")
    t0 = time.time()
    print(f"Calculando señales de {len(data)} símbolos…")
    if args.workers > 1:
        with ProcessPoolExecutor(args.workers) as ex:
            sigs = dict(ex.map(gen_signals, data.keys(), data.values(), [cfg] * len(data)))
    else:
        sigs = dict(gen_signals(s, a, cfg) for s, a in data.items())
    print(f"  listo en {time.time() - t0:.0f} s · {sum(len(v) for v in sigs.values())} candidatas")

    bars_total = sum(len(a) for a in data.values())
    days = bars_total / len(data) * cfg.bar_ms / 86_400_000
    print(f"Periodo medio por símbolo: {days:.1f} días")
    for ms in scores:
        modes = [("simple (todo en TP1)", False), ("parcial (50% TP1 + BE + TP2)", True)] if args.compare \
            else [("parcial" if args.partial else "simple (todo en TP1)", args.partial)]
        for label, partial in modes:
            trades = []
            for s, a in data.items():
                trades += simulate(a, sigs[s], cfg, ms, partial)
            report(f"puntuación ≥ {ms:.0f} · {label}", trades, detail=(len(scores) == 1 and not args.compare)
                   or (ms == scores[0] and label == modes[0][0]))
    print("\nLectura: R medio > 0 tras comisiones y con muchas operaciones (>200) es lo mínimo para plantearse "
          "operar. Con pocas operaciones, el resultado es ruido.")


if __name__ == "__main__":
    main()
