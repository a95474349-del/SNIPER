# V46 Bot — Escáner de todas las monedas → Telegram + BingX

Lee velas cerradas de **todas las monedas USDT** de Binance (WebSocket) o BingX, calcula estructura (rupturas, retests,
reacciones), liquidez (barridos), divergencias RSI, cruces de medias/MACD/DMI y una **confluencia 0–100**, y avisa por
**Telegram**. Opcionalmente opera en **BingX** (paper trading integrado).

> ⚠️ Software, no asesoramiento financiero. Sin backtest. Empieza en `TRADING_ENABLED=false`, luego `DRY_RUN=true`, luego demo VST y solo después dinero real con poco riesgo.

## Subir a GitHub (todos los archivos en la raíz del repo)
1. Descomprime el ZIP y sube **todos** los archivos al repositorio (Add file → Upload files). Sustituye los antiguos.
2. Renombra `_gitignore` → `.gitignore` si quieres (opcional). `_env.example` es solo plantilla.
3. Railway redespliega solo. En **Deploy Logs** debes ver `Universo: N símbolos` y `WebSocket Binance conectado`.

## Variables en Railway
Copia `_env.example` al editor Raw de **Variables** y rellena al menos `TELEGRAM_BOT_TOKEN`. Escribe `/start` a tu bot para obtener el `TELEGRAM_CHAT_ID`, ponlo y reinicia.

**Región:** Settings → Deploy → *Europe West (Amsterdam)* o *Asia Southeast (Singapore)*. Binance Futures da HTTP 451 desde EE. UU.; si pasa, el bot cambia solo a BingX por sondeo (más lento, solo recomendable con TIMEFRAME ≥ 15m).

## Cobertura de monedas
- `SYMBOLS=ALL` (por defecto): todos los perpetuos USDT con volumen 24h ≥ `MIN_QUOTE_VOLUME` (3 M).
- `MIN_QUOTE_VOLUME=0` y `MAX_SYMBOLS=0` = absolutamente todas. `MAX_SYMBOLS=100` limita a las 100 de más volumen.
- Para ahorrar CPU/RAM en Railway, mantén `TIMEFRAME=15m` o superior y un límite de monedas.

## Eventos (18)
Structure: Bullish Breakout, Bearish Breakdown, Bullish/Bearish Retest, Support/Resistance Reaction · Liquidity: Downside/Upside Sweep · Divergence: Bullish/Bearish RSI · Moving Averages: Golden/Death Cross, Price Cross Above/Below EMA200 · MACD: Bullish/Bearish Cross · ADX and DMI: Bullish/Bearish Cross.
`ALERT_SELECTION=Signals` (por defecto) solo avisa de las señales de entrada; `Triggers` solo avisa de los eventos que disparan operaciones; `All` avisa de todos (mucho volumen con muchas monedas).

## Estrategia Sniper (por defecto, `STRATEGY=sniper`)
Port del Pine **V46 SNIPER**. Una señal necesita a la vez: sesgo de la temporalidad superior a favor (EMA20/EMA50 del HTF,
solo velas HTF completas) + un disparador en las últimas 3 velas (ruptura, retest, reacción, barrido, divergencia,
micro-barrido o recuperación/pérdida de VWAP diario) + puntuación ≥ 70 + ADX ≥ 18 + vela a favor + precio no
sobreextendido (VWAP ±2σ, 1,5 ATR sobre EMA20). SL estructural (mínimo/máximo de 5 velas, entre 0,8 y 2,5 ATR),
TP1 = 1,5R y TP2 = 3R. Como en el Pine, solo hay una operación activa por moneda y 8 velas de enfriamiento.
`/status` muestra las estadísticas virtuales de las señales (ganadas/perdidas y R acumulados).

Diferencias con el Pine (honestas): la estructura (rupturas/retests/reacciones) es una aproximación sin estado
(la ruptura ya exige 2 cierres, cuerpo ≥ 0,35 ATR y volumen ≥ 1,2x); las medias diarias/semanales, el medidor y la
confluencia de 6 factores solo se usan para mostrar datos, no para decidir.

## Backtest (hazlo ANTES de operar)
```bash
pip install -r requirements.txt
python backtest.py --top 30 --tf 3m --bars 20000 --compare --workers 4
python backtest.py --symbols BTCUSDT,ETHUSDT --tf 15m --bars 8000 --min-score 60,70,80
python backtest.py --source synthetic --top 10 --tf 3m --bars 3000      # autotest sin red (debe dar ≈ 0R)
```
Descarga histórico de Binance (o `--source bingx`), repite exactamente la lógica del bot y muestra acierto, R medio,
factor de beneficio y drawdown por lado, disparador, salida y puntuación, con comisiones (`FEE_PCT`). Con pocas
operaciones (<200) el resultado es ruido. Si Binance da HTTP 451 desde tu red, ejecútalo desde otra región o con un VPN.

## Estrategia básica (`STRATEGY=basic`, configurable)
LONG con un evento de `LONG_TRIGGERS` y confluencia ≥ 60; SHORT con `SHORT_TRIGGERS` y confluencia ≤ 40; si hay ambos en la misma vela no opera. Stop = ATR × 1.5, TP = riesgo × 2, tamaño = `RISK_PCT`% del equity / distancia al stop. Si no se puede colocar SL/TP tras abrir, cierra al instante.

## Comandos de Telegram
`/start` `/status` `/positions` `/top` (mayor y menor confluencia) `/pause` `/resume`

**Diagnóstico (si no salen señales):**
- `/diag`: historial HTF listo, última vela recibida, errores y el **embudo de filtros** (cuántas evaluaciones superan cada
  etapa: disparador → sesgo HTF → ADX → no extendido → vela a favor → puntuación → señal) y cuál descarta más.
- `/cand`: las 8 monedas más cerca de dar señal y qué les falta.
- `/set min_score 60` · `/set htf off` · `/set adx 12` · `/set ext 2.5` · `/set window 5` · `/set cooldown 4` y `/get`:
  cambian parámetros en vivo (se pierden al reiniciar; para fijarlos usa las variables de Railway).
- Cada `HEARTBEAT_MINUTES` (60) sin señales recibes un aviso con el filtro culpable y qué `/set` probar.
  También avisa si no llegan velas o si hay errores repetidos.

## Notas honestas
- El código fuente original de `v46bot` no estaba en los archivos recibidos, así que esto es una **reimplementación**: la lógica es equivalente en espíritu pero **no idéntica** al Pine original (18 eventos en lugar de 35; sin Price Meter ni eventos intrabarra "Reached").
- Medias, VWAP y perfil de volumen se calculan sobre el timeframe configurado.
- El estado del paper trading se guarda en el volumen de Railway si existe (`RAILWAY_VOLUME_MOUNT_PATH`), si no se pierde al reiniciar.
- El cliente de BingX sigue su API v2 pública; pruébalo en la demo VST antes de usar dinero real.

## Local
```bash
pip install -r requirements.txt
cp _env.example .env
python main.py
python smoke_test.py   # prueba offline
python backtest.py --source synthetic --top 6 --tf 3m --bars 3000
```
