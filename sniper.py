"""V46 SNIPER 3m LITE portado a Python: misma lógica que el indicador de Pine.

LONG : sesgo 15m alcista + EMA9>EMA20 con precio sobre la lenta + disparador en las últimas 3 velas
       + puntuación >= 70 + vela alcista + ADX >= 18 + volumen/presión a favor + no sobreextendido.
SHORT: espejo exacto.  SL estructural (0.8-2.5 ATR), TP1 = 1.5R, TP2 = 3R.
"""
import math

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import indicators as ind
from config import TF_MS
from engine import pivots

DEFAULTS = {
    "ema_fast": 9, "ema_slow": 20, "ema_pullback_atr": 0.50, "ema_cross_trigger": False,
    "vol_len": 20, "vol_min_rel": 1.0, "vol_require_pressure": True, "vol_min_pressure": 0.10,
    "pivot_len": 5, "max_levels": 5, "level_touch_atr": 0.20, "level_reject_atr": 0.30,
    "sweep_min_atr": 0.05, "break_buf_atr": 0.15,
    "htf": "15m", "min_score": 70.0, "trigger_window": 3, "require_htf": True, "require_ema": True,
    "min_adx": 18.0, "max_extension": 1.5, "micro_lookback": 12, "swing_bars": 5,
    "min_risk_atr": 0.8, "max_risk_atr": 2.5, "tp1_r": 1.5, "tp2_r": 3.0, "cooldown": 8,
    "div_len": 5,
}


def _htf_bias(t, c, htf_ms):
    """Sesgo de la temporalidad superior usando solo velas HTF ya cerradas (equivale a close[1] con lookahead)."""
    b = (t // htf_ms).astype(np.int64)
    ends = np.nonzero(np.concatenate((b[1:] != b[:-1], [True])))[0][:-1]  # descarta el cubo actual
    if len(ends) < 52:
        return None
    hc = c[ends]
    e20, e50 = ind.ema(hc, 20)[-1], ind.ema(hc, 50)[-1]
    if not (np.isfinite(e20) and np.isfinite(e50)):
        return None
    if hc[-1] > e50 and e20 > e50:
        return "ALCISTA"
    if hc[-1] < e50 and e20 < e50:
        return "BAJISTA"
    return "NEUTRAL"


def _linreg_end(y):
    x = np.arange(len(y), dtype=float)
    xm = x.mean()
    slope = ((x - xm) * (y - y.mean())).sum() / ((x - xm) ** 2).sum()
    return float(y.mean() + slope * (len(y) - 1 - xm))


def _squeeze(h, l, c, ema20):
    """Devuelve (comprimido, alcista_reciente, bajista_reciente)."""
    n = len(c)
    k = 60
    if n < k + 25:
        return False, False, False
    s = n - k
    atr20 = ind.atr(h, l, c, 20)
    cw = sliding_window_view(c[s:], 20)
    mean, sd = cw.mean(axis=1), cw.std(axis=1)
    kcm, katr = ema20[s + 19:], atr20[s + 19:]
    sq_on = ((mean + 2 * sd) < (kcm + 1.5 * katr)) & ((mean - 2 * sd) > (kcm - 1.5 * katr))
    hh = sliding_window_view(h[s:], 20).max(axis=1)
    ll = sliding_window_view(l[s:], 20).min(axis=1)
    val = c[s + 19:] - ((hh + ll) / 2 + kcm) / 2
    if len(val) < 22 or not np.isfinite(val[-22:]).all():
        return bool(sq_on[-1]), False, False
    p = len(val) - 1
    mom, mom1 = _linreg_end(val[p - 19:p + 1]), _linreg_end(val[p - 20:p])
    rel = [i for i in range(1, len(sq_on)) if sq_on[i - 1] and not sq_on[i]]
    since = (p - rel[-1]) if rel else 999
    return bool(sq_on[-1]), (since <= 5 and mom > 0 and mom > mom1), (since <= 5 and mom < 0 and mom < mom1)


def evaluate(a, cfg, mem):
    """a: velas CERRADAS (n,6|7) [t,o,h,l,c,v(,tbv)]. Devuelve dict (con 'side' None/'LONG'/'SHORT') o None."""
    P = {**DEFAULTS, **(getattr(cfg, "sniper", None) or {})}
    a = np.asarray(a, float)[-520:]
    n = len(a)
    if n < 150:
        return None
    t, o, h, l, c, v = (a[:, i] for i in range(6))
    A = ind.atr(h, l, c, 14)
    atr = float(A[-1])
    if not np.isfinite(atr) or atr <= 0:
        return None
    atr = max(atr, c[-1] * 1e-6)
    W = int(P["trigger_window"])
    first = n - 1 - W
    tnow = float(t[-1])
    bar_ms = cfg.bar_ms

    ef, es = ind.ema(c, int(P["ema_fast"])), ind.ema(c, int(P["ema_slow"]))
    if not (np.isfinite(ef[-2]) and np.isfinite(es[-2])):
        return None
    rsi = ind.rsi(c, 14)
    _, _, mh = ind.macd(c)
    pdi, mdi, adx = ind.dmi(h, l, c, 14)
    vw = ind.vwap_daily(t, h, l, c, v)

    # ---- volumen relativo y presión (delta real con taker-buy si existe) ----
    vsma = ind.sma(v, int(P["vol_len"]))
    rvol = np.full(n, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        ok = vsma[:-1] > 0
        rvol[1:][ok] = v[1:][ok] / vsma[:-1][ok]
        rng = h - l
        clv = np.where(rng > 0, ((c - l) - (h - c)) / np.where(rng > 0, rng, 1), 0.0)
        if a.shape[1] > 6:
            pr = np.where(v > 0, np.clip((2 * a[:, 6] - v) / np.where(v > 0, v, 1), -1, 1), 0.0)
        else:
            pr = clv
    vol_av = bool(np.isfinite(rvol[-1]))
    rv = float(rvol[-1]) if vol_av else float("nan")
    pressure = float(pr[-1])
    v10 = v[-10:].sum()
    vol_bias = float((pr[-10:] * v[-10:]).sum() / max(v10, 1.0))

    # ---- sesgo HTF ----
    htf_ms = TF_MS.get(P["htf"], 900_000)
    htf = _htf_bias(t, c, htf_ms) if htf_ms > bar_ms else None
    htf_bull, htf_bear = htf == "ALCISTA", htf == "BAJISTA"

    # ---- niveles (pivotes) con repetición de estado: barridos, reacciones, rupturas ----
    L = int(P["pivot_len"])
    start = max(0, n - 300)
    ph = pivots(h[start:], L, True) + start
    pl = pivots(l[start:], L, False) + start
    conf_h = {int(i) + L: float(h[i]) for i in ph}
    conf_l = {int(i) + L: float(l[i]) for i in pl}
    hl, ll_, cl, ol, Al, rl = h.tolist(), l.tolist(), c.tolist(), o.tolist(), A.tolist(), rvol.tolist()
    hi_lv, lo_lv, ev = [], [], {}
    mx = int(P["max_levels"])
    for j in range(start, n):
        f = set()
        Aj = Al[j]
        if Aj == Aj and Aj > 0:  # no NaN
            hj, lj, cj, oj = hl[j], ll_[j], cl[j], ol[j]
            tol, rej = Aj * P["level_touch_atr"], Aj * P["level_reject_atr"]
            pen, buf = Aj * P["sweep_min_atr"], Aj * P["break_buf_atr"]
            rj = rl[j]
            quality = abs(cj - oj) / Aj >= 0.35 and (rj != rj or rj >= 1.1)
            i = len(hi_lv) - 1
            while i >= 0:
                lv = hi_lv[i]
                if hj > lv + pen and cj < lv:
                    f.add("sw_hi"); hi_lv.pop(i)
                elif cj > lv + buf:
                    if quality and cj > oj:
                        f.add("brk_up")
                    hi_lv.pop(i)
                elif hj >= lv - tol and hj < lv and cj <= lv - rej and cj < oj:
                    f.add("res")
                i -= 1
            i = len(lo_lv) - 1
            while i >= 0:
                lv = lo_lv[i]
                if lj < lv - pen and cj > lv:
                    f.add("sw_lo"); lo_lv.pop(i)
                elif cj < lv - buf:
                    if quality and cj < oj:
                        f.add("brk_dn")
                    lo_lv.pop(i)
                elif lj <= lv + tol and lj > lv and cj >= lv + rej and cj > oj:
                    f.add("sup")
                i -= 1
        if j in conf_h:
            hi_lv.append(conf_h[j])
            if len(hi_lv) > mx:
                hi_lv.pop(0)
        if j in conf_l:
            lo_lv.append(conf_l[j])
            if len(lo_lv) > mx:
                lo_lv.pop(0)
        if j >= first:
            ev[j] = f

    # ---- divergencias RSI (se confirman div_len velas después del pivote) ----
    D = int(P["div_len"])
    ds = max(0, n - 300)
    dl = pivots(l[ds:], D, False) + ds
    dh = pivots(h[ds:], D, True) + ds
    bull_div, bear_div = set(), set()
    for k in range(1, len(dl)):
        p, q = int(dl[k]), int(dl[k - 1])
        if 5 <= p - q <= 60 and l[p] < l[q] and np.isfinite(rsi[p]) and np.isfinite(rsi[q]) and rsi[p] > rsi[q]:
            bull_div.add(p + D)
    for k in range(1, len(dh)):
        p, q = int(dh[k]), int(dh[k - 1])
        if 5 <= p - q <= 60 and h[p] > h[q] and np.isfinite(rsi[p]) and np.isfinite(rsi[q]) and rsi[p] < rsi[q]:
            bear_div.add(p + D)

    # ---- disparadores por vela (últimas W+1 velas) ----
    ml = int(P["micro_lookback"])
    pb = P["ema_pullback_atr"]
    last_long = last_short = None
    for j in range(first, n):
        f = ev.get(j, set())
        Aj = max(Al[j] if Al[j] == Al[j] else atr, 1e-12)
        micro_lo, micro_hi = float(l[j - ml:j].min()), float(h[j - ml:j].max())
        msl = l[j] < micro_lo and c[j] > micro_lo and c[j] > o[j]
        mss = h[j] > micro_hi and c[j] < micro_hi and c[j] < o[j]
        vrl = c[j - 1] <= vw[j - 1] and c[j] > vw[j] and c[j] > o[j]
        vrs = c[j - 1] >= vw[j - 1] and c[j] < vw[j] and c[j] < o[j]
        low3, high3 = float(l[j - 2:j + 1].min()), float(h[j - 2:j + 1].max())
        pull_l = (c[j - 1] <= ef[j - 1] and c[j] > ef[j] and ef[j] > es[j] and es[j] > es[j - 1]
                  and c[j] > o[j] and low3 >= es[j] - Aj * pb)
        pull_s = (c[j - 1] >= ef[j - 1] and c[j] < ef[j] and ef[j] < es[j] and es[j] < es[j - 1]
                  and c[j] < o[j] and high3 <= es[j] + Aj * pb)
        xl = P["ema_cross_trigger"] and ef[j - 1] <= es[j - 1] and ef[j] > es[j] and c[j] > es[j]
        xs = P["ema_cross_trigger"] and ef[j - 1] >= es[j - 1] and ef[j] < es[j] and c[j] < es[j]
        if pull_l: last_long = f"Rebote en EMA {int(P['ema_fast'])}"
        elif "sw_lo" in f: last_long = "Barrido de mínimos"
        elif "sup" in f: last_long = "Reacción en soporte"
        elif "brk_up" in f: last_long = "Ruptura alcista"
        elif msl: last_long = "Micro-barrido"
        elif j in bull_div: last_long = "Divergencia RSI"
        elif vrl: last_long = "Recuperación de VWAP"
        elif xl: last_long = "Cruce de EMAs"
        if pull_s: last_short = f"Rechazo en EMA {int(P['ema_fast'])}"
        elif "sw_hi" in f: last_short = "Barrido de máximos"
        elif "res" in f: last_short = "Reacción en resistencia"
        elif "brk_dn" in f: last_short = "Ruptura bajista"
        elif mss: last_short = "Micro-barrido"
        elif j in bear_div: last_short = "Divergencia RSI"
        elif vrs: last_short = "Pérdida de VWAP"
        elif xs: last_short = "Cruce de EMAs"
    long_trig, short_trig = last_long, last_short

    # ---- VWAP de sesión y bandas ----
    day = (t // 86_400_000).astype(np.int64)
    m = day == day[-1]
    tp = (h + l + c) / 3.0
    vv, tt = v[m], tp[m]
    sv = vv.sum()
    vwap = float((tt * vv).sum() / sv) if sv > 0 else float(c[-1])
    sd = math.sqrt(max(float((tt * tt * vv).sum() / sv - vwap ** 2), 0.0)) if sv > 0 else 0.0
    bands_ready = int(m.sum()) - 1 >= 20
    up_band, dn_band = vwap + 2 * sd, vwap - 2 * sd

    sq_on, sq_bull, sq_bear = _squeeze(h, l, c, ind.ema(c, 20))

    # ---- puntuación 0-100 ----
    emaB = ef[-1] > es[-1] and c[-1] > es[-1]
    emaS = ef[-1] < es[-1] and c[-1] < es[-1]
    f_up, f_dn = ef[-1] > ef[-2], ef[-1] < ef[-2]
    s_up, s_dn = es[-1] > es[-2], es[-1] < es[-2]
    mp = float(P["vol_min_pressure"])
    rvol_pts = ((6.0 if rv >= 1.2 else 0.0) + (4.0 if rv >= 1.8 else 0.0)) if vol_av else 5.0
    mh1, mh0 = mh[-1], mh[-2]
    r_ = rsi[-1]
    sL = ((20.0 if htf_bull else 0.0 if htf_bear else 8.0) + (20.0 if long_trig else 0.0)
          + (10.0 if emaB else 0.0) + (5.0 if (f_up and s_up) else 0.0)
          + (10.0 if c[-1] > vwap else 0.0) + (5.0 if (mh1 > 0 and mh1 > mh0) else 0.0)
          + (5.0 if r_ > 50 else 0.0) + rvol_pts + (6.0 if pressure >= mp else 0.0)
          + (4.0 if vol_bias > 0.05 else 0.0) + (5.0 if sq_bull else 0.0))
    sS = ((20.0 if htf_bear else 0.0 if htf_bull else 8.0) + (20.0 if short_trig else 0.0)
          + (10.0 if emaS else 0.0) + (5.0 if (f_dn and s_dn) else 0.0)
          + (10.0 if c[-1] < vwap else 0.0) + (5.0 if (mh1 < 0 and mh1 < mh0) else 0.0)
          + (5.0 if r_ < 50 else 0.0) + rvol_pts + (6.0 if pressure <= -mp else 0.0)
          + (4.0 if vol_bias < -0.05 else 0.0) + (5.0 if sq_bear else 0.0))

    # ---- filtros ----
    adx_v = float(adx[-1]) if np.isfinite(adx[-1]) else float("nan")
    adx_ok = np.isfinite(adx_v) and adx_v >= P["min_adx"]
    ext_l = (bands_ready and c[-1] > up_band) or (c[-1] - es[-1] > P["max_extension"] * atr)
    ext_s = (bands_ready and c[-1] < dn_band) or (es[-1] - c[-1] > P["max_extension"] * atr)
    vol_rel_ok = (not vol_av) or rv >= P["vol_min_rel"]
    vol_ok_l = vol_rel_ok and (not P["vol_require_pressure"] or pressure >= mp)
    vol_ok_s = vol_rel_ok and (not P["vol_require_pressure"] or pressure <= -mp)
    cooldown_ok = tnow - mem.get("last_sig", -1e18) >= P["cooldown"] * bar_ms
    ms = float(P["min_score"])

    def blockers(long):
        b = []
        sc, other = (sL, sS) if long else (sS, sL)
        if sc < ms: b.append(f"puntuación<{ms:.0f}")
        if not (long_trig if long else short_trig): b.append("sin disparador")
        if P["require_htf"] and not (htf_bull if long else htf_bear): b.append(f"sesgo {P['htf']}")
        if P["require_ema"] and not (emaB if long else emaS): b.append("EMAs")
        if (ext_l if long else ext_s): b.append("sobreextendido")
        if not adx_ok: b.append(f"ADX<{P['min_adx']:.0f}")
        if not (vol_ok_l if long else vol_ok_s): b.append("volumen/presión")
        if not sc > other: b.append("puntuación contraria")
        if not ((c[-1] > o[-1]) if long else (c[-1] < o[-1])): b.append("color de vela")
        if not cooldown_ok: b.append("enfriamiento")
        return b

    bl, bs = blockers(True), blockers(False)
    side = "LONG" if not bl else ("SHORT" if not bs else None)
    out = {
        "side": side, "t": tnow, "close": float(c[-1]), "atr": atr, "entry": float(c[-1]),
        "long_score": float(sL), "short_score": float(sS), "htf": htf or "N/D",
        "adx": adx_v, "rvol": rv, "pressure": pressure, "rsi": float(r_) if np.isfinite(r_) else float("nan"),
        "long_trig": long_trig, "short_trig": short_trig, "block_long": bl, "block_short": bs,
        "squeeze": "COMPRIMIDO" if sq_on else "ok", "vwap": vwap,
        "confluence": float(sL - sS + 50),
    }
    if side:
        sw = float(l[-int(P["swing_bars"]):].min()) if side == "LONG" else float(h[-int(P["swing_bars"]):].max())
        raw = (c[-1] - sw if side == "LONG" else sw - c[-1]) + atr * 0.1
        risk = min(max(raw, P["min_risk_atr"] * atr), P["max_risk_atr"] * atr)
        sg = 1 if side == "LONG" else -1
        out.update(sl=float(c[-1] - sg * risk), tp1=float(c[-1] + sg * risk * P["tp1_r"]),
                   tp2=float(c[-1] + sg * risk * P["tp2_r"]), risk=float(risk),
                   score=float(sL if side == "LONG" else sS),
                   trigger=long_trig if side == "LONG" else short_trig,
                   tp1_r=P["tp1_r"], tp2_r=P["tp2_r"])
        mem["last_sig"] = tnow
    return out


def _fp(x):
    return f"{x:.6g}"


def format_signal(sym, tf, r):
    long = r["side"] == "LONG"
    pct = r["risk"] / r["entry"] * 100
    return "\n".join([
        f"{'🟢 ▲ LONG' if long else '🔴 ▼ SHORT'} · {sym} · {tf}",
        f"Entrada {_fp(r['entry'])} · SL {_fp(r['sl'])} ({pct:.2f}%)",
        f"TP1 {_fp(r['tp1'])} ({r['tp1_r']:g}R) · TP2 {_fp(r['tp2'])} ({r['tp2_r']:g}R)",
        f"Puntuación {r['score']:.0f} · {r['trigger']}",
        f"Sesgo {r['htf']} · ADX {r['adx']:.0f} · Vol {r['rvol']:.1f}x · Presión {r['pressure'] * 100:+.0f}%",
        "Gestión: cerrar 50% en TP1 y mover SL a break-even.",
    ])


def why_text(sym, r):
    def side(name, sc, trig, bl):
        return f"{name}: puntuación {sc:.0f} · disparador {trig or '-'} · " + ("LISTO" if not bl else "bloquea: " + ", ".join(bl))
    return (f"{sym} · sesgo {r['htf']} · ADX {r['adx']:.0f} · RSI {r['rsi']:.0f} · Vol {r['rvol']:.1f}x · "
            f"Presión {r['pressure'] * 100:+.0f}% · Squeeze {r['squeeze']}\n"
            + side("LONG", r["long_score"], r["long_trig"], r["block_long"]) + "\n"
            + side("SHORT", r["short_score"], r["short_trig"], r["block_short"]))
