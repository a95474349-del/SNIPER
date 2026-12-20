"""Prueba offline con datos sintéticos: python smoke_test.py"""
import asyncio
import time

import numpy as np

import config
import engine
import sniper
from trader import Trader


class N:
    def __init__(self): self.msgs = []
    def send(self, t, chat=None): self.msgs.append(t)


def synth(n=900, seed=1, bar=180_000):
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(0, 0.0025, n) + 0.0006 * np.sin(np.arange(n) / 40)))
    o = np.concatenate(([c[0]], c[:-1]))
    h = np.maximum(o, c) * (1 + r.uniform(0, 0.0025, n))
    l = np.minimum(o, c) * (1 - r.uniform(0, 0.0025, n))
    v = r.uniform(100, 1000, n) * (1 + 2 * (r.random(n) > 0.9))
    tb = v * np.clip(0.5 + 0.35 * np.sign(c - o) * r.random(n) + r.normal(0, 0.1, n), 0, 1)
    t = 1_700_000_000_000 + np.arange(n) * bar
    return np.column_stack((t, o, h, l, c, v, tb))


async def run():
    cfg = config.load()
    cfg.timeframe = "3m"
    cfg.trading_enabled, cfg.dry_run = True, True
    tr = Trader(cfg, N(), None, None)
    tr.path = "/tmp/v46_test_state.json"; tr.paper = {}
    sigs, nl, ns, dt, calls = 0, 0, 0, 0.0, 0
    blockers = {}
    for seed in range(1, 31):
        a = synth(seed=seed)
        mem = {}
        for end in range(600, 900):
            t0 = time.perf_counter()
            r = sniper.evaluate(a[:end], cfg, mem)
            dt += time.perf_counter() - t0; calls += 1
            assert r is not None
            await tr.on_bar(f"S{seed}", a[end - 1])
            if r["side"]:
                sigs += 1
                nl += r["side"] == "LONG"; ns += r["side"] == "SHORT"
                assert r["sl"] < r["entry"] < r["tp1"] < r["tp2"] if r["side"] == "LONG" else r["sl"] > r["entry"] > r["tp1"] > r["tp2"]
                await tr.on_signal(f"S{seed}", r["side"], r["entry"], r["atr"], r["t"], r, plan=(r["sl"], r["tp1"], r["tp2"]))
                last = (f"S{seed}", r)
            elif r["long_trig"] or r["short_trig"]:
                for b in (r["block_long"] if r["long_trig"] else r["block_short"]):
                    blockers[b] = blockers.get(b, 0) + 1
    print(f"Sniper: {calls} evaluaciones, {dt / calls * 1000:.1f} ms/eval")
    print(f"Señales con parámetros por defecto: {sigs} (LONG {nl} / SHORT {ns}) en 30 series x 300 velas")
    print("Bloqueos con disparador:", dict(sorted(blockers.items(), key=lambda kv: -kv[1])[:6]))
    print("Paper:", tr.stats, "equity", round(tr.equity, 2), "abiertas", len(tr.paper))
    if sigs:
        print(sniper.format_signal(*last[:1], "3m", last[1]))
        print(sniper.why_text(last[0], last[1]))
    assert sigs > 0, "ninguna señal en datos sintéticos"

    # relajado: debe haber más señales
    cfg.sniper = {"min_score": 55, "require_htf": False, "min_adx": 0}
    n2 = 0
    for seed in range(1, 11):
        a = synth(seed=seed); mem = {}
        for end in range(600, 900):
            n2 += bool(sniper.evaluate(a[:end], cfg, mem)["side"])
    print("Señales con filtros relajados:", n2)

    # motor V46 antiguo sigue funcionando con 7 columnas
    mem = {}
    res = engine.analyze(synth()[:700], cfg.params, mem, cfg.bar_ms)
    assert res is not None
    # compatibilidad con 6 columnas
    assert sniper.evaluate(synth()[:700, :6], cfg, {}) is not None
    print("OK")

asyncio.run(run())
