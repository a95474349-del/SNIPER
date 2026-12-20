"""Motor SNIPER (port del Pine 'V46 SNIPER'): sesgo HTF, disparadores, puntuación 0-100 y SL/TP.

evaluate() se llama UNA vez por vela cerrada y por símbolo, en orden, porque guarda en `smem`
cuándo ocurrió el último disparador (ventana de N velas, como ta.barssince del Pine).
"""
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import indicators as ind

LONG_EVENTS = {"Confirmed Bullish Breakout", "Confirmed Bullish Retest", "Confirmed Support Reaction",
               "Confirmed Downside Liquidity Sweep", "Confirmed Bullish RSI Divergence"}
SHORT_EVENTS = {"Confirmed Bearish Breakdown", "Confirmed Bearish Retest", "Confirmed Resistance Reaction",
                "Confirmed Upside Liquidity Sweep", "Confirmed Bearish RSI Divergence"}
LONG_ORDER = [("Confirmed Bullish Breakout", "Ruptura alcista"), ("Confirmed Bullish Retest", "Retest alcista"),
              ("Confirmed Support Reaction", "Reacción en soporte"),
              ("Confirmed Downside Liquidity Sweep", "Barrido de liquidez"),
              ("Confirmed Bullish RSI Divergence", "Divergencia RSI")]
SHORT_ORDER = [("Confirmed Bearish Breakdown", "Ruptura bajista"), ("Confirmed Bearish Retest", "Retest bajista"),
               ("Confirmed Resistance Reaction", "Reacción en resistencia"),
               ("Confirmed Upside Liquidity Sweep", "Barrido de liquidez"),
               ("Confirmed Bearish RSI Divergence", "Divergencia RSI")]
DAY_MS = 86_400_000


def htf_bias(t, c, htf_ms):
    """+1 alcista, -1 bajista, 0 neutral/sin datos. Usa solo velas HTF COMPLETAS anteriores a la actual
    (equivale a request.security(close[1], lookahead_on) del Pine)."""
    b = (t // htf_ms).astype(np.int64)
    last = np.nonzero(np.concatenate((b[1:] != b[:-1], [True])))[0]
    cl = c[last][:-1]
    if len(cl) < 52:
        return 0
    e20, e50 = ind.ema(cl, 20)[-1], ind.ema(cl, 50)[-1]
    if not (np.isfinite(e20) and np.isfinite(e50)):
        return 0
    if cl[-1] > e50 and e20 > e50:
        return 1
    if cl[-1] < e50 and e20 < e50:
        return -1
    return 0


def vwap_bands(t, h, l, c, v, mult=2.0):
    """VWAP diario (reinicio 00:00 UTC) con bandas ±mult·σ ponderadas por volumen, como ta.vwap(hlc3, newDay, 2)."""
    n = len(c)
    tp = (h + l + c) / 3.0
    m = float(np.median(tp))
    x = tp - m
    day = (t // DAY_MS).astype(np.int64)
    starts = np.concatenate(([True], day[1:] != day[:-1]))
    idx = np.maximum.accumulate(np.where(starts, np.arange(n), 0))

    def seg(arr):
        cs = np.cumsum(arr)
        return cs - np.where(idx > 0, cs[np.maximum(idx - 1, 0)], 0.0)

    sv, sxv, sx2v = seg(v), seg(x * v), seg(x * x * v)
    with np.errstate(divide="ignore", invalid="ignore"):
        mean = np.where(sv > 0, sxv / sv, x)
        var = np.where(sv > 0, sx2v / sv - mean ** 2, 0.0)
    sd = np.sqrt(np.maximum(var, 0.0))
    vw = mean + m
    return vw, vw + mult * sd, vw - mult * sd, np.arange(n) - idx


def squeeze(h, l, c):
    """(comprimido_ahora, liberado_en_ultimas_6_velas, momentum, momentum_previo). BB dentro de Keltner."""
    n = len(c)
    w = 20
    basis = ind.sma(c, w)
    sd = np.full(n, np.nan)
    sd[w - 1:] = sliding_window_view(c, w).std(axis=1)
    up, dn = basis + 2 * sd, basis - 2 * sd
    kmid = ind.ema(c, w)
    katr = ind.atr(h, l, c, w)
    with np.errstate(invalid="ignore"):
        on = (up < kmid + 1.5 * katr) & (dn > kmid - 1.5 * katr)
    on = np.where(np.isnan(up) | np.isnan(kmid) | np.isnan(katr), False, on)
    release = np.zeros(n, bool)
    release[1:] = on[:-1] & ~on[1:]
    rel_recent = bool(release[-6:].any())
    hh = np.full(n, np.nan)
    ll = np.full(n, np.nan)
    hh[w - 1:] = sliding_window_view(h, w).max(axis=1)
    ll[w - 1:] = sliding_window_view(l, w).min(axis=1)
    src = c - ((hh + ll) / 2.0 + kmid) / 2.0
    x = np.arange(w, dtype=float)
    wts = (x - x.mean()) / ((x - x.mean()) ** 2).sum()
    mom = []
    for end in (n - 1, n):
        y = src[end - w:end]
        mom.append(float(y.mean() + (y @ wts) * (w - 1) / 2.0) if np.isfinite(y).all() else np.nan)
    return bool(on[-1]), rel_recent, mom[1], mom[0]


def evaluate(a, res, smem, cfg):
    """a: velas CERRADAS (n,6); res: salida de engine.analyze (events, atr...). Devuelve dict del Sniper."""
    t, o, h, l, c, v = (a[:, i] for i in range(6))
    tn = float(t[-1])
    ms = cfg.bar_ms
    A = max(float(res["atr"]), 1e-12)
    names = {e[0] for e in res["events"]}

    bias = htf_bias(t, c, cfg.htf_ms)
    vw, vup, vdn, sb = vwap_bands(t, h, l, c, v)
    sq_on, sq_rel, mom, mom_prev = squeeze(h, l, c)

    lb = int(cfg.micro_lookback)
    ml, mh = float(l[-lb - 1:-1].min()), float(h[-lb - 1:-1].max())
    micro_l = l[-1] < ml and c[-1] > ml and c[-1] > o[-1]
    micro_s = h[-1] > mh and c[-1] < mh and c[-1] < o[-1]
    reclaim_l = c[-2] <= vw[-2] and c[-1] > vw[-1]
    reclaim_s = c[-2] >= vw[-2] and c[-1] < vw[-1]

    long_now = bool(names & LONG_EVENTS) or micro_l or reclaim_l
    short_now = bool(names & SHORT_EVENTS) or micro_s or reclaim_s
    if long_now:
        smem["lt"] = tn
        smem["ln"] = next((lab for ev, lab in LONG_ORDER if ev in names),
                          "Micro-barrido" if micro_l else "Recuperación de VWAP")
    if short_now:
        smem["st"] = tn
        smem["sn"] = next((lab for ev, lab in SHORT_ORDER if ev in names),
                          "Micro-barrido" if micro_s else "Pérdida de VWAP")
    if reclaim_l:
        smem["vl"] = tn
    if reclaim_s:
        smem["vs"] = tn

    def recent(key, bars):
        return key in smem and tn - smem[key] <= bars * ms

    W = int(cfg.trigger_window)
    lt_recent, st_recent = recent("lt", W), recent("st", W)
    vl_recent = c[-1] > vw[-1] and recent("vl", 5)
    vs_recent = c[-1] < vw[-1] and recent("vs", 5)

    _, _, mh_ = ind.macd(c)
    hist, hist_prev = mh_[-1], mh_[-2]
    r = ind.rsi(c, 14)[-1]
    _, _, adx = ind.dmi(h, l, c, 14)
    adx = adx[-1]
    vsma = ind.sma(v, 20)
    rel_vol_high = bool(np.isfinite(vsma[-2]) and vsma[-2] > 0 and v[-1] / vsma[-2] >= 1.2)
    e20 = ind.ema(c, 20)[-1]
    sq_bull = sq_rel and np.isfinite(mom) and np.isfinite(mom_prev) and mom > 0 and mom > mom_prev
    sq_bear = sq_rel and np.isfinite(mom) and np.isfinite(mom_prev) and mom < 0 and mom < mom_prev

    long_score = ((25 if bias == 1 else 0 if bias == -1 else 10) + (25 if lt_recent else 0)
                  + (10 if c[-1] > vw[-1] else 0) + (5 if vl_recent else 0)
                  + (10 if (np.isfinite(hist) and hist > 0 and hist > hist_prev) else 0)
                  + (5 if np.isfinite(r) and r > 50 else 0) + (10 if rel_vol_high else 0) + (10 if sq_bull else 0))
    short_score = ((25 if bias == -1 else 0 if bias == 1 else 10) + (25 if st_recent else 0)
                   + (10 if c[-1] < vw[-1] else 0) + (5 if vs_recent else 0)
                   + (10 if (np.isfinite(hist) and hist < 0 and hist < hist_prev) else 0)
                   + (5 if np.isfinite(r) and r < 50 else 0) + (10 if rel_vol_high else 0) + (10 if sq_bear else 0))

    adx_ok = bool(np.isfinite(adx) and adx >= cfg.sn_min_adx)
    ready = sb[-1] >= 20
    ext_l = (ready and c[-1] > vup[-1]) or (np.isfinite(e20) and c[-1] - e20 > cfg.max_ext_atr * A)
    ext_s = (ready and c[-1] < vdn[-1]) or (np.isfinite(e20) and e20 - c[-1] > cfg.max_ext_atr * A)
    long_ok = bool(lt_recent and (not cfg.require_htf or bias == 1) and not ext_l and adx_ok and c[-1] > o[-1])
    short_ok = bool(st_recent and (not cfg.require_htf or bias == -1) and not ext_s and adx_ok and c[-1] < o[-1])

    sw = int(cfg.swing_bars)
    lo_r, hi_r = cfg.min_risk_atr * A, cfg.max_risk_atr * A
    cl = float(c[-1])
    rl = min(max(cl - float(l[-sw:].min()) + 0.1 * A, lo_r), hi_r)
    rs = min(max(float(h[-sw:].max()) - cl + 0.1 * A, lo_r), hi_r)
    plan_l = {"entry": cl, "sl": cl - rl, "tp1": cl + rl * cfg.tp1_r, "tp2": cl + rl * cfg.tp2_r, "risk": rl,
              "score": float(long_score), "trigger": smem.get("ln", "")}
    plan_s = {"entry": cl, "sl": cl + rs, "tp1": cl - rs * cfg.tp1_r, "tp2": cl - rs * cfg.tp2_r, "risk": rs,
              "score": float(short_score), "trigger": smem.get("sn", "")}
    gates = {"bias": bias, "lt": bool(lt_recent), "st": bool(st_recent), "adx": adx_ok, "ext_l": bool(ext_l),
             "ext_s": bool(ext_s), "up": bool(c[-1] > o[-1]), "dn": bool(c[-1] < o[-1])}
    return {"gates": gates, "long_ok": long_ok, "short_ok": short_ok, "long_score": float(long_score),
            "short_score": float(short_score), "plan_long": plan_l, "plan_short": plan_s,
            "htf": bias, "squeeze": ("COMPRIMIDO" if sq_on else "LIBERADO" if sq_rel else "NORMAL"),
            "vwap": float(vw[-1]), "adx": float(adx) if np.isfinite(adx) else float("nan")}


def pick(sn, min_score):
    """Devuelve (lado, plan) o (None, None). Igual que el Pine: LONG tiene prioridad sobre SHORT."""
    if sn["long_ok"] and sn["long_score"] >= min_score and sn["long_score"] > sn["short_score"]:
        return "LONG", sn["plan_long"]
    if sn["short_ok"] and sn["short_score"] >= min_score and sn["short_score"] > sn["long_score"]:
        return "SHORT", sn["plan_short"]
    return None, None


STAGE_NAMES = ["Disparador", "Sesgo HTF", "ADX", "No extendido", "Vela a favor", "Puntuación"]
SET_HINT = {"Disparador": "/set window 5", "Sesgo HTF": "/set htf off", "ADX": "/set adx 12",
            "No extendido": "/set ext 2.5", "Vela a favor": "", "Puntuación": "/set min_score 60"}


def htf_len(t, htf_ms):
    """Nº de velas HTF completas disponibles (el sesgo necesita >= 52)."""
    b = (np.asarray(t) // htf_ms).astype(np.int64)
    return int(np.count_nonzero(b[1:] != b[:-1]))


def reach(sn, cfg):
    """Para cada lado (LONG, SHORT) devuelve cuántas etapas del embudo supera (0..6)."""
    g, out = sn["gates"], []
    for side, trig, ext, cand, sc, opp in (
            (1, g["lt"], g["ext_l"], g["up"], sn["long_score"], sn["short_score"]),
            (-1, g["st"], g["ext_s"], g["dn"], sn["short_score"], sn["long_score"])):
        k = 1 if trig else 0
        if k == 1 and (not cfg.require_htf or g["bias"] == side):
            k = 2
        if k == 2 and g["adx"]:
            k = 3
        if k == 3 and not ext:
            k = 4
        if k == 4 and cand:
            k = 5
        if k == 5 and sc >= cfg.min_score and sc > opp:
            k = 6
        out.append(k)
    return out


def missing(sn, cfg, side):
    """Motivos por los que un lado (1 LONG, -1 SHORT) no es señal."""
    g, m = sn["gates"], []
    sc, opp = (sn["long_score"], sn["short_score"]) if side == 1 else (sn["short_score"], sn["long_score"])
    if not (g["lt"] if side == 1 else g["st"]):
        m.append("sin disparador")
    if cfg.require_htf and g["bias"] != side:
        m.append("sesgo HTF en contra" if g["bias"] == -side else "sesgo HTF neutral")
    if not g["adx"]:
        m.append("ADX bajo")
    if g["ext_l"] if side == 1 else g["ext_s"]:
        m.append("precio extendido")
    if not (g["up"] if side == 1 else g["dn"]):
        m.append("vela en contra")
    if sc < cfg.min_score:
        m.append(f"puntuación {sc:.0f}<{cfg.min_score:.0f}")
    elif sc <= opp:
        m.append("puntuación menor que la del lado opuesto")
    return m


def funnel_text(st, evals):
    """st[1..7] contadores acumulados. Devuelve (texto, etapa que más descarta)."""
    parts, prev, worst, wr = [], max(1, evals * 2), None, 1.0
    for i, name in enumerate(STAGE_NAMES, start=1):
        n = st[i]
        parts.append(f"{name} {n}")
        ratio = n / prev if prev else 1.0
        if ratio < wr:
            wr, worst = ratio, name
        prev = n if n else prev
    parts.append(f"SEÑALES {st[7]}")
    return " → ".join(parts), worst
