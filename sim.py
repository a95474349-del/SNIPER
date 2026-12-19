"""Gestión de una posición simulada (paper y backtest comparten esta lógica).

Reglas conservadoras: si en una misma vela se tocan SL y TP, cuenta el SL.
Modo simple: cierra todo en TP1. Modo parcial: 50 % en TP1, SL a break-even y resto en TP2.
"""


def new_pos(side, entry, sl, tp1, tp2, qty, t, partial, fee_pct, trigger=""):
    return {
        "side": side, "entry": entry, "sl": sl, "sl0": sl, "tp1": tp1, "tp2": tp2, "tp": tp1,
        "qty": qty, "qty0": qty, "t": t, "partial": bool(partial and tp2), "stage": 0, "bars": 0,
        "realized": 0.0, "fee_in": entry * qty * fee_pct / 100, "risk": abs(entry - sl), "trigger": trigger,
    }


def step(pos, bar, fee_pct, max_bars=0, frac=0.5):
    """Procesa UNA vela cerrada posterior a la entrada. Devuelve {closed, fills, total}."""
    hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
    long = pos["side"] == "LONG"
    sgn = 1 if long else -1
    tp1 = pos.get("tp1", pos.get("tp"))
    tp2 = pos.get("tp2")
    pos["bars"] = pos.get("bars", 0) + 1
    fills, closed = [], False

    def fill(px, qty, why):
        net = (px - pos["entry"]) * qty * sgn - px * qty * fee_pct / 100
        pos["realized"] = pos.get("realized", 0.0) + net
        pos["qty"] -= qty
        fills.append({"px": px, "qty": qty, "why": why, "net": net})

    hit_sl = lo <= pos["sl"] if long else hi >= pos["sl"]
    if pos.get("stage", 0) == 0:
        if hit_sl:
            fill(pos["sl"], pos["qty"], "SL")
            closed = True
        elif (hi >= tp1) if long else (lo <= tp1):
            if pos.get("partial") and tp2:
                fill(tp1, pos["qty0"] * frac, "TP1")
                pos["sl"], pos["stage"] = pos["entry"], 1
            else:
                fill(tp1, pos["qty"], "TP1")
                closed = True
    else:
        if hit_sl:
            fill(pos["sl"], pos["qty"], "BE")
            closed = True
        elif (hi >= tp2) if long else (lo <= tp2):
            fill(tp2, pos["qty"], "TP2")
            closed = True
    if not closed and max_bars and pos["bars"] >= max_bars:
        fill(cl, pos["qty"], "TIME")
        closed = True
    total = pos["realized"] - pos.get("fee_in", 0.0) if closed else None
    return {"closed": closed, "fills": fills, "total": total}
