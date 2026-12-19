"""Motor de análisis por símbolo: estructura, liquidez, divergencias, medias, MACD, DMI, confluencia."""
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import indicators as ind

CATEGORIES = {
    "Structure": [
        "Confirmed Bullish Breakout", "Confirmed Bearish Breakdown",
        "Confirmed Bullish Retest", "Confirmed Bearish Retest",
        "Confirmed Support Reaction", "Confirmed Resistance Reaction",
    ],
    "Liquidity": ["Confirmed Downside Liquidity Sweep", "Confirmed Upside Liquidity Sweep"],
    "Divergence": ["Confirmed Bullish RSI Divergence", "Confirmed Bearish RSI Divergence"],
    "Moving Averages": [
        "Confirmed Golden Cross", "Confirmed Death Cross",
        "Confirmed Price Cross Above EMA200", "Confirmed Price Cross Below EMA200",
    ],
    "MACD": ["Confirmed Bullish MACD Cross", "Confirmed Bearish MACD Cross"],
    "ADX and DMI": ["Confirmed Bullish DMI Cross", "Confirmed Bearish DMI Cross"],
}
ALL_EVENTS = [e for v in CATEGORIES.values() for e in v]

DEFAULTS = {
    "pivot_strength": 10, "lookback": 300, "level_tol_atr": 0.5, "min_touches": 2,
    "breakout_volume_required": True, "breakout_volume_mult": 1.2,
    "breakout_confirm": 2, "breakout_body_atr": 0.35, "breakout_buf_atr": 0.2,
    "retest_window": 25, "div_pivot": 5, "adx_len": 14, "adx_event_min": 20,
    "cooldown_bars": 8,
}


def selected_events(selection, long_t, short_t):
    out = set()
    for tok in [t.strip() for t in selection.split(",") if t.strip()]:
        low = tok.lower()
        if low == "all":
            out |= set(ALL_EVENTS)
        elif low in ("off", "signals"):
            continue
        elif low == "triggers":
            out |= set(long_t) | set(short_t)
        else:
            for cat, evs in CATEGORIES.items():
                if cat.lower() == low:
                    out |= set(evs)
            if tok in ALL_EVENTS:
                out.add(tok)
    return out


def pivots(x, n, high=True):
    if len(x) < 2 * n + 1:
        return np.array([], dtype=int)
    w = sliding_window_view(x, 2 * n + 1)
    cen = w[:, n]
    m = w.max(axis=1) if high else w.min(axis=1)
    idx = np.nonzero(cen == m)[0]
    if len(idx):
        idx = idx[np.concatenate(([True], np.diff(idx) > 1))]
    return idx + n


def cluster(prices, tol):
    if len(prices) == 0:
        return []
    ps = np.sort(np.asarray(prices, float))
    groups = [[ps[0]]]
    for p in ps[1:]:
        if p - np.mean(groups[-1]) <= tol:
            groups[-1].append(p)
        else:
            groups.append([p])
    return [(float(np.mean(g)), len(g)) for g in groups]


def _fresh(mem, key, t, cd_ms):
    last = mem.get(key)
    if last is not None and t - last < cd_ms:
        return False
    mem[key] = t
    if len(mem) > 300:
        for k in sorted(mem, key=mem.get)[:100]:
            mem.pop(k, None)
    return True


def _sg(x):
    return 1 if x > 0 else (-1 if x < 0 else 0)


def confluence(c, e20, e50, e200, hist, r, pdi, mdi, adx, vw):
    s = 50.0
    if np.isfinite(e200):
        s += 10 * _sg(c - e200)
        if np.isfinite(e50):
            s += 10 * _sg(e50 - e200)
    if np.isfinite(e20) and np.isfinite(e50):
        s += 5 * _sg(e20 - e50)
    if np.isfinite(hist):
        s += 10 * _sg(hist)
    if np.isfinite(r):
        s += 5 if r > 55 else (-5 if r < 45 else 0)
    if np.isfinite(pdi) and np.isfinite(mdi):
        w = 1.0 if (np.isfinite(adx) and adx >= 20) else 0.5
        s += 10 * w * _sg(pdi - mdi)
    s += 5 * _sg(c - vw)
    return float(max(0.0, min(100.0, s)))


def analyze(a, P, mem, bar_ms):
    """a: array (n,6) [t,o,h,l,c,v] de velas CERRADAS. Devuelve dict o None."""
    P = {**DEFAULTS, **(P or {})}
    n = len(a)
    if n < 120:
        return None
    t, o, h, l, c, v = (a[:, i] for i in range(6))
    A = ind.atr(h, l, c, 14)[-1]
    if not np.isfinite(A) or A <= 0:
        return None
    cd_ms = P["cooldown_bars"] * bar_ms
    tnow = float(t[-1])

    rsi = ind.rsi(c, 14)
    e20, e50, e200 = ind.ema(c, 20), ind.ema(c, 50), ind.ema(c, 200)
    mc, ms, mh = ind.macd(c)
    pdi, mdi, adx = ind.dmi(h, l, c, P["adx_len"])
    vw = ind.vwap_daily(t, h, l, c, v)
    vsma = ind.sma(v, 20)

    ev = []  # (nombre, detalle)

    # ---------- Estructura ----------
    N = int(P["pivot_strength"])
    start = max(0, n - int(P["lookback"]))
    ph = pivots(h[start:], N, True) + start
    pl = pivots(l[start:], N, False) + start
    tol = P["level_tol_atr"] * A
    hi_lv = cluster(h[ph], tol)
    lo_lv = cluster(l[pl], tol)
    lv = cluster(np.concatenate((h[ph], l[pl])), tol)

    # Ruptura estilo Pine: N cierres consecutivos más allá del nivel + búfer, cruce fresco y calidad
    # (cuerpo >= 0.35 ATR, vela a favor y volumen >= 1.2x la media) en alguno de esos cierres.
    K = int(P["breakout_confirm"])
    buf = P["breakout_buf_atr"] * A

    def _quality(up):
        for j in range(1, K + 1):
            i = -j
            body = abs(c[i] - o[i]) >= P["breakout_body_atr"] * A
            dirn = c[i] > o[i] if up else c[i] < o[i]
            vol = (not P["breakout_volume_required"]) or (
                np.isfinite(vsma[i - 1]) and v[i] >= vsma[i - 1] * P["breakout_volume_mult"])
            if body and dirn and vol:
                return True
        return False

    for L, _ in hi_lv:
        if all(c[-j] > L + buf for j in range(1, K + 1)) and c[-K - 1] <= L + buf and _quality(True) \
                and _fresh(mem, ("bo_up", round(L, 8)), tnow, cd_ms):
            ev.append(("Confirmed Bullish Breakout", f"rompe {L:.6g}"))
    for L, _ in lo_lv:
        if all(c[-j] < L - buf for j in range(1, K + 1)) and c[-K - 1] >= L - buf and _quality(False) \
                and _fresh(mem, ("bo_dn", round(L, 8)), tnow, cd_ms):
            ev.append(("Confirmed Bearish Breakdown", f"rompe {L:.6g}"))

    W = int(P["retest_window"])
    seg0 = max(0, n - W - 1)
    seg = c[seg0:n - 1]
    near = sorted(lv, key=lambda x: abs(x[0] - c[-1]))[:8]
    for L, cnt in near:
        ups = np.nonzero((seg[1:] > L) & (seg[:-1] <= L))[0]
        if len(ups):
            j = seg0 + int(ups[-1]) + 1
            if j <= n - 3 and np.all(c[j:n - 1] > L - 0.3 * A) and l[-1] <= L + 0.25 * A \
                    and l[-1] >= L - 0.6 * A and c[-1] > L \
                    and _fresh(mem, ("rt_up", round(L, 8)), tnow, cd_ms):
                ev.append(("Confirmed Bullish Retest", f"retest de {L:.6g}"))
        dns = np.nonzero((seg[1:] < L) & (seg[:-1] >= L))[0]
        if len(dns):
            j = seg0 + int(dns[-1]) + 1
            if j <= n - 3 and np.all(c[j:n - 1] < L + 0.3 * A) and h[-1] >= L - 0.25 * A \
                    and h[-1] <= L + 0.6 * A and c[-1] < L \
                    and _fresh(mem, ("rt_dn", round(L, 8)), tnow, cd_ms):
                ev.append(("Confirmed Bearish Retest", f"retest de {L:.6g}"))
        if cnt >= P["min_touches"]:
            body = abs(c[-1] - o[-1])
            lw = min(o[-1], c[-1]) - l[-1]
            uw = h[-1] - max(o[-1], c[-1])
            if l[-1] <= L + 0.25 * A and l[-1] >= L - 0.6 * A and c[-1] > L and c[-1] > o[-1] \
                    and lw >= max(body, 0.25 * A) and _fresh(mem, ("sr", round(L, 8)), tnow, cd_ms):
                ev.append(("Confirmed Support Reaction", f"soporte {L:.6g} ({cnt} toques)"))
            if h[-1] >= L - 0.25 * A and h[-1] <= L + 0.6 * A and c[-1] < L and c[-1] < o[-1] \
                    and uw >= max(body, 0.25 * A) and _fresh(mem, ("rr", round(L, 8)), tnow, cd_ms):
                ev.append(("Confirmed Resistance Reaction", f"resistencia {L:.6g} ({cnt} toques)"))

    # ---------- Liquidez (barridos de pivotes no tocados) ----------
    s5 = 5
    lstart = max(0, n - 120)
    lh = pivots(h[lstart:], s5, True) + lstart
    ll = pivots(l[lstart:], s5, False) + lstart
    for i in lh:
        p = h[i]
        if i < n - 3 and (i + 1 >= n - 1 or h[i + 1:n - 1].max() < p) and h[-1] > p > c[-1]:
            if _fresh(mem, ("sw_up", round(float(p), 8)), tnow, cd_ms):
                ev.append(("Confirmed Upside Liquidity Sweep", f"barre máximo {p:.6g}"))
                break
    for i in ll:
        p = l[i]
        if i < n - 3 and (i + 1 >= n - 1 or l[i + 1:n - 1].min() > p) and l[-1] < p < c[-1]:
            if _fresh(mem, ("sw_dn", round(float(p), 8)), tnow, cd_ms):
                ev.append(("Confirmed Downside Liquidity Sweep", f"barre mínimo {p:.6g}"))
                break

    # ---------- Divergencia RSI (pivote confirmado en esta vela) ----------
    D = int(P["div_pivot"])
    dstart = max(0, n - 150)
    dl = pivots(l[dstart:], D, False) + dstart
    dh = pivots(h[dstart:], D, True) + dstart
    if len(dl) >= 2 and dl[-1] == n - 1 - D:
        i2, i1 = dl[-1], dl[-2]
        if 5 <= i2 - i1 <= 80 and l[i2] < l[i1] and np.isfinite(rsi[i1]) and rsi[i2] > rsi[i1] and rsi[i1] < 45:
            ev.append(("Confirmed Bullish RSI Divergence", f"RSI {rsi[i1]:.0f}→{rsi[i2]:.0f}"))
    if len(dh) >= 2 and dh[-1] == n - 1 - D:
        i2, i1 = dh[-1], dh[-2]
        if 5 <= i2 - i1 <= 80 and h[i2] > h[i1] and np.isfinite(rsi[i1]) and rsi[i2] < rsi[i1] and rsi[i1] > 55:
            ev.append(("Confirmed Bearish RSI Divergence", f"RSI {rsi[i1]:.0f}→{rsi[i2]:.0f}"))

    # ---------- Medias ----------
    if np.isfinite(e200[-2]) and np.isfinite(e50[-2]):
        if e50[-2] <= e200[-2] < e50[-1]:
            ev.append(("Confirmed Golden Cross", "EMA50 cruza sobre EMA200"))
        if e50[-2] >= e200[-2] > e50[-1]:
            ev.append(("Confirmed Death Cross", "EMA50 cruza bajo EMA200"))
        if c[-2] <= e200[-2] and c[-1] > e200[-1]:
            ev.append(("Confirmed Price Cross Above EMA200", f"EMA200 {e200[-1]:.6g}"))
        if c[-2] >= e200[-2] and c[-1] < e200[-1]:
            ev.append(("Confirmed Price Cross Below EMA200", f"EMA200 {e200[-1]:.6g}"))

    # ---------- MACD ----------
    if np.isfinite(ms[-2]):
        if mc[-2] <= ms[-2] and mc[-1] > ms[-1]:
            ev.append(("Confirmed Bullish MACD Cross", ""))
        if mc[-2] >= ms[-2] and mc[-1] < ms[-1]:
            ev.append(("Confirmed Bearish MACD Cross", ""))

    # ---------- DMI ----------
    if np.isfinite(adx[-1]) and np.isfinite(pdi[-2]) and adx[-1] >= P["adx_event_min"]:
        if pdi[-2] <= mdi[-2] and pdi[-1] > mdi[-1]:
            ev.append(("Confirmed Bullish DMI Cross", f"ADX {adx[-1]:.0f}"))
        if pdi[-2] >= mdi[-2] and pdi[-1] < mdi[-1]:
            ev.append(("Confirmed Bearish DMI Cross", f"ADX {adx[-1]:.0f}"))

    conf = confluence(c[-1], e20[-1], e50[-1], e200[-1], mh[-1], rsi[-1], pdi[-1], mdi[-1], adx[-1], vw[-1])
    poc, vah, val = ind.volume_profile(h, l, c, v)
    sup = sorted([x[0] for x in lv if x[0] < c[-1]], reverse=True)[:2]
    res = sorted([x[0] for x in lv if x[0] > c[-1]])[:2]
    return {
        "events": ev, "close": float(c[-1]), "atr": float(A), "t": tnow,
        "confluence": conf, "rsi": float(rsi[-1]) if np.isfinite(rsi[-1]) else float("nan"),
        "adx": float(adx[-1]) if np.isfinite(adx[-1]) else float("nan"),
        "di_bull": bool(np.isfinite(pdi[-1]) and pdi[-1] > mdi[-1]),
        "poc": poc, "vah": vah, "val": val, "support": sup, "resist": res,
    }


def decide(events, res, cfg):
    """Devuelve 'LONG', 'SHORT' o None según disparadores y confluencia."""
    names = {e[0] for e in events}
    lg = names & set(cfg.long_triggers)
    sh = names & set(cfg.short_triggers)
    if lg and sh:
        return None
    if cfg.min_adx > 0 and not (res["adx"] >= cfg.min_adx):
        return None
    if lg and res["confluence"] >= cfg.min_conf_long:
        return "LONG"
    if sh and res["confluence"] <= cfg.min_conf_short:
        return "SHORT"
    return None


def fp(x):
    return f"{x:.6g}"


def format_alert(sym, tf, events, res, side=None, plan=None):
    icon = "🟢" if res["confluence"] >= 60 else ("🔴" if res["confluence"] <= 40 else "⚪")
    if side:
        icon = "🟢" if side == "LONG" else "🔴"
    trend = "alcista" if res["confluence"] >= 60 else ("bajista" if res["confluence"] <= 40 else "neutral")
    lines = [f"{icon} {sym} · {tf}"]
    for name, det in events:
        lines.append(f"• {name}" + (f" — {det}" if det else ""))
    lines.append(f"Precio {fp(res['close'])} · Confluencia {res['confluence']:.0f}/100 ({trend})")
    lines.append(f"RSI {res['rsi']:.0f} · ADX {res['adx']:.0f} ({'+DI>-DI' if res['di_bull'] else '-DI>+DI'})")
    if res["support"] or res["resist"]:
        lines.append("Soportes: " + (", ".join(fp(x) for x in res["support"]) or "-")
                     + " · Resistencias: " + (", ".join(fp(x) for x in res["resist"]) or "-"))
    lines.append(f"POC {fp(res['poc'])} · VAH {fp(res['vah'])} · VAL {fp(res['val'])}")
    if side:
        lines.append(f"⚡ Señal del bot: {side}")
        if plan:
            lines.append(f"Entrada {fp(plan['entry'])} · SL {fp(plan['sl'])} · TP1 {fp(plan['tp1'])} · TP2 {fp(plan['tp2'])}")
            lines.append(f"Puntuación {plan['score']:.0f}/100 · {plan['trigger']}")
    return "\n".join(lines)
