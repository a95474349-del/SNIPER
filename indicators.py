"""Indicadores equivalentes a ta.* de Pine (RMA con semilla SMA)."""
import numpy as np


def _first_valid(x):
    ok = np.isfinite(x)
    return int(np.argmax(ok)) if ok.any() else len(x)


def sma(x, n):
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    cs = np.cumsum(np.insert(x, 0, 0.0))
    out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def _smooth(x, n, alpha):
    """Media recursiva con semilla SMA (EMA/RMA). Vectorizada por bloques: ~10x más rápida que el bucle."""
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    s = _first_valid(x)
    if len(x) - s < n:
        return out
    i0 = s + n - 1
    out[i0] = x[s:s + n].mean()
    b = 1.0 - alpha
    B = max(8, int(300.0 / -np.log(b)))  # evita desbordamiento de b**-k
    pos, prev = i0 + 1, out[i0]
    while pos < len(x):
        y = x[pos:pos + B]
        k = np.arange(1, len(y) + 1)
        w = b ** (-k.astype(float))
        seg = (b ** k.astype(float)) * (prev + alpha * np.cumsum(w * y))
        out[pos:pos + len(y)] = seg
        prev = seg[-1]
        pos += len(y)
    return out


def ema(x, n):
    return _smooth(x, n, 2.0 / (n + 1))


def rma(x, n):
    return _smooth(x, n, 1.0 / n)


def true_range(h, l, c):
    pc = np.concatenate(([c[0]], c[:-1]))
    return np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))


def atr(h, l, c, n=14):
    return rma(true_range(h, l, c), n)


def rsi(c, n=14):
    ch = np.diff(c, prepend=np.nan)
    up = np.where(np.isnan(ch), np.nan, np.maximum(ch, 0.0))
    dn = np.where(np.isnan(ch), np.nan, np.maximum(-ch, 0.0))
    ru, rd = rma(up, n), rma(dn, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(rd == 0, 100.0, 100.0 - 100.0 / (1.0 + ru / rd))
    out[np.isnan(ru) | np.isnan(rd)] = np.nan
    return out


def dmi(h, l, c, n=14):
    up = np.diff(h, prepend=h[0])
    down = -np.diff(l, prepend=l[0])
    plus = np.where((up > down) & (up > 0), up, 0.0)
    minus = np.where((down > up) & (down > 0), down, 0.0)
    a = rma(true_range(h, l, c), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100 * rma(plus, n) / a
        mdi = 100 * rma(minus, n) / a
        s = pdi + mdi
        dx = np.where(s == 0, 0.0, 100 * np.abs(pdi - mdi) / s)
    dx[np.isnan(pdi) | np.isnan(mdi)] = np.nan
    return pdi, mdi, rma(dx, n)


def macd(c, fast=12, slow=26, sig=9):
    m = ema(c, fast) - ema(c, slow)
    s = ema(m, sig)
    return m, s, m - s


def vwap_daily(t, h, l, c, v):
    n = len(c)
    tp = (h + l + c) / 3.0
    pv, vv = np.cumsum(tp * v), np.cumsum(v)
    day = (t // 86_400_000).astype(np.int64)
    starts = np.concatenate(([True], day[1:] != day[:-1]))
    idx = np.maximum.accumulate(np.where(starts, np.arange(n), 0))
    bp = np.where(idx > 0, pv[np.maximum(idx - 1, 0)], 0.0)
    bv = np.where(idx > 0, vv[np.maximum(idx - 1, 0)], 0.0)
    den = vv - bv
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(den > 0, (pv - bp) / den, c)


def volume_profile(h, l, c, v, bars=100, bins=24, va=0.70):
    h, l, c, v = h[-bars:], l[-bars:], c[-bars:], v[-bars:]
    lo, hi = float(l.min()), float(h.max())
    if hi <= lo:
        return c[-1], c[-1], c[-1]
    edges = np.linspace(lo, hi, bins + 1)
    tp = (h + l + c) / 3.0
    k = np.clip(np.searchsorted(edges, tp, side="right") - 1, 0, bins - 1)
    prof = np.bincount(k, weights=v, minlength=bins)
    mid = (edges[:-1] + edges[1:]) / 2
    p = int(np.argmax(prof))
    tot, acc = prof.sum(), prof[p]
    a = b = p
    while acc < va * tot and (a > 0 or b < bins - 1):
        ua = prof[a - 1] if a > 0 else -1
        ub = prof[b + 1] if b < bins - 1 else -1
        if ua >= ub:
            a -= 1
            acc += prof[a]
        else:
            b += 1
            acc += prof[b]
    return float(mid[p]), float(edges[b + 1]), float(edges[a])
