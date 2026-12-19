"""Prueba offline con datos sintéticos: python smoke_test.py"""
import asyncio
import numpy as np

import config
import engine
import sniper
import sim
from trader import Trader


class N:
    def __init__(self): self.msgs = []
    def send(self, t, chat=None): self.msgs.append(t)


def synth(n=700, seed=1, bar=180_000):
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(0, 0.004, n) + 0.0004 * np.sin(np.arange(n) / 30)))
    o = np.concatenate(([c[0]], c[:-1]))
    h = np.maximum(o, c) * (1 + r.uniform(0, 0.004, n))
    l = np.minimum(o, c) * (1 - r.uniform(0, 0.004, n))
    v = r.uniform(100, 1000, n)
    t = 1_700_000_000_000 + np.arange(n) * bar
    return np.column_stack((t, o, h, l, c, v))


async def run():
    cfg = config.load()
    cfg.timeframe, cfg.htf, cfg.strategy = "3m", "15m", "sniper"
    cfg.trading_enabled, cfg.dry_run, cfg.min_score = True, True, 60
    tr = Trader(cfg, N(), None, None)
    tr.path = "/tmp/v46_test_state.json"; tr.paper = {}
    total, sigs = {}, 0
    for seed in range(1, 9):
        a = synth(seed=seed, bar=cfg.bar_ms)
        mem, smem = {}, {}
        for end in range(450, 700):
            w = a[max(0, end - 450):end]
            res = engine.analyze(w, cfg.params, mem, cfg.bar_ms)
            assert res is not None
            for e, _ in res["events"]:
                total[e] = total.get(e, 0) + 1
            sn = sniper.evaluate(w, res, smem, cfg)
            side, plan = sniper.pick(sn, cfg.min_score)
            await tr.on_bar(f"S{seed}", a[end - 1])
            if side:
                sigs += 1
                assert (plan["sl"] < plan["entry"] < plan["tp1"]) if side == "LONG" else (plan["sl"] > plan["entry"] > plan["tp1"])
                await tr.on_signal(f"S{seed}", side, res["close"], res["atr"], res["t"], res, plan)
    print("Eventos detectados:")
    for k, v in sorted(total.items()):
        print(f"  {v:5d}  {k}")
    print("Señales Sniper:", sigs, "| trades paper:", tr.stats, "| equity", round(tr.equity, 2))
    print(engine.format_alert("TESTUSDT", "3m", [("Confirmed Bullish Breakout", "x")], res, "LONG",
                              {"entry": 1.0, "sl": 0.99, "tp1": 1.015, "tp2": 1.03, "score": 80, "trigger": "Ruptura alcista"}))
    # gestión parcial: TP1 -> break-even -> TP2
    p = sim.new_pos("LONG", 100, 98, 103, 106, 1.0, 0, True, 0.05)
    assert sim.step(p, [0, 0, 103.5, 99, 101, 0], 0.05)["fills"][0]["why"] == "TP1" and p["sl"] == 100
    assert sim.step(p, [0, 0, 104, 100.5, 101, 0], 0.05)["closed"] is False
    assert sim.step(p, [0, 0, 106.5, 101, 105, 0], 0.05)["closed"] is True
    assert sum(total.values()) > 0
    print("OK")

asyncio.run(run())
