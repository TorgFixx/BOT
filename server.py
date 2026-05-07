from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
import anthropic
import os, json, time, threading, requests
from datetime import datetime

app = Flask(__name__, static_folder="static")
CORS(app)

client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))

# ── Хранилище состояний ──
state = {
    "symbol": "BTCUSDT",
    "timeframe": "15",
    "phase": "Поиск...",
    "phase_en": "searching",
    "acc_high": None,
    "acc_low": None,
    "sweep_level": None,
    "sweep_dir": None,
    "last_price": None,
    "last_update": None,
    "ai_analysis": "",
    "ai_loading": False,
    "history": []
}

# ── Получаем данные с Binance (бесплатно, без ключа) ──
def fetch_candles(symbol="BTCUSDT", interval="15m", limit=80):
    url = f"https://api.binance.com/api/v3/klines"
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    try:
        r = requests.get(url, params=params, timeout=8)
        data = r.json()
        candles = []
        for c in data:
            candles.append({
                "t": c[0],
                "o": float(c[1]),
                "h": float(c[2]),
                "l": float(c[3]),
                "c": float(c[4]),
                "v": float(c[5])
            })
        return candles
    except Exception as e:
        return []

# ── ATR(14) ──
def calc_atr(candles, period=14):
    trs = []
    for i in range(1, len(candles)):
        h, l, pc = candles[i]["h"], candles[i]["l"], candles[i-1]["c"]
        trs.append(max(h-l, abs(h-pc), abs(l-pc)))
    if len(trs) < period:
        return trs[-1] if trs else 1
    return sum(trs[-period:]) / period

# ── AMD State Machine ──
def detect_amd(candles):
    if len(candles) < 20:
        return state

    atr = calc_atr(candles)
    ST = 0
    rng_hi = rng_lo = None
    rng_start = rng_cnt = 0
    sweep_bull = False
    sw_level = None
    dist_timer = 0
    result_phase = "Поиск..."
    result_phase_en = "searching"
    result_acc_hi = result_acc_lo = None
    result_sweep = None
    result_sweep_dir = None

    for i in range(1, len(candles)):
        c = candles[i]
        pc = candles[i-1]

        wick_dn = min(c["o"], c["c"]) - c["l"]
        wick_up = c["h"] - max(c["o"], c["c"])
        body    = abs(c["c"] - c["o"])
        rng     = c["h"] - c["l"]
        bar_expand = max(c["h"] - pc["c"], pc["c"] - c["l"])

        if ST == 0:
            if bar_expand < atr * 1.3:
                ST = 1
                rng_hi = c["h"]
                rng_lo = c["l"]
                rng_cnt = 1

        elif ST == 1:
            rng_cnt += 1
            tol = atr * 0.2
            if c["h"] <= rng_hi + tol and c["l"] >= rng_lo - tol:
                rng_hi = max(rng_hi, c["h"])
                rng_lo = min(rng_lo, c["l"])
            else:
                ST = 0; rng_cnt = 0; rng_hi = rng_lo = None
                continue

            if rng_cnt >= 8:
                ST = 2
                result_acc_hi = rng_hi
                result_acc_lo = rng_lo
                result_phase = "Накопление ✓"
                result_phase_en = "accumulation"

            if rng_cnt > 60:
                ST = 0; rng_cnt = 0; rng_hi = rng_lo = None

        elif ST == 2:
            bull_sw = c["l"] < rng_lo and wick_dn >= atr * 0.4 and c["c"] >= rng_lo
            bear_sw = c["h"] > rng_hi and wick_up >= atr * 0.4 and c["c"] <= rng_hi

            if bull_sw or bear_sw:
                sweep_bull = bull_sw
                sw_level = c["l"] if bull_sw else c["h"]
                dist_timer = 0
                ST = 3
                result_phase = "Манипуляция ✓"
                result_phase_en = "manipulation"
                result_sweep = sw_level
                result_sweep_dir = "bull" if bull_sw else "bear"

        elif ST == 3:
            dist_timer += 1
            bull_d = sweep_bull and c["c"] > rng_hi and c["c"] > c["o"]
            bear_d = not sweep_bull and c["c"] < rng_lo and c["c"] < c["o"]

            if bull_d or bear_d:
                result_phase = "Дистрибуция ✓"
                result_phase_en = "distribution"
                ST = 0; rng_cnt = 0; rng_hi = rng_lo = None
            elif dist_timer > 8:
                ST = 0; rng_cnt = 0; rng_hi = rng_lo = None

    return {
        "phase": result_phase,
        "phase_en": result_phase_en,
        "acc_high": result_acc_hi,
        "acc_low": result_acc_lo,
        "sweep_level": result_sweep,
        "sweep_dir": result_sweep_dir,
    }

# ── Обновление данных каждые 30 сек ──
def update_loop():
    while True:
        try:
            sym = state["symbol"]
            tf_map = {"5":"5m","15":"15m","30":"30m","60":"1h"}
            tf = tf_map.get(state["timeframe"], "15m")
            candles = fetch_candles(sym, tf, 100)
            if candles:
                amd = detect_amd(candles)
                state.update(amd)
                state["last_price"] = candles[-1]["c"]
                state["last_update"] = datetime.now().strftime("%H:%M:%S")
                # Сохраняем историю фаз
                last = state["history"][-1]["phase"] if state["history"] else ""
                if amd["phase"] != last and amd["phase_en"] != "searching":
                    state["history"].append({
                        "time": state["last_update"],
                        "phase": amd["phase"],
                        "price": candles[-1]["c"]
                    })
                    state["history"] = state["history"][-20:]
        except Exception as e:
            print("Update error:", e)
        time.sleep(30)

# ── Claude анализ ──
def ask_claude_async(prompt):
    state["ai_loading"] = True
    state["ai_analysis"] = ""
    try:
        msg = client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}]
        )
        state["ai_analysis"] = msg.content[0].text
    except Exception as e:
        state["ai_analysis"] = f"Ошибка: {e}"
    state["ai_loading"] = False

# ── API endpoints ──
@app.route("/api/state")
def api_state():
    return jsonify(state)

@app.route("/api/config", methods=["POST"])
def api_config():
    data = request.json
    if "symbol" in data:
        state["symbol"] = data["symbol"].upper().replace("/","")
    if "timeframe" in data:
        state["timeframe"] = data["timeframe"]
    return jsonify({"ok": True})

@app.route("/api/analyze", methods=["POST"])
def api_analyze():
    question = request.json.get("question", "")
    sym   = state["symbol"]
    price = state["last_price"]
    acc_h = state["acc_high"]
    acc_l = state["acc_low"]
    sweep = state["sweep_level"]
    phase = state["phase"]

    prompt = f"""Ты торговый ассистент. Анализируй по концепции AMD (Accumulation-Manipulation-Distribution).

Инструмент: {sym}
Текущая цена: {price}
Текущая фаза: {phase}
Диапазон накопления: High={acc_h}, Low={acc_l}
Уровень sweep: {sweep}
Направление sweep: {state.get('sweep_dir','н/д')}

Вопрос трейдера: {question if question else 'Дай краткий анализ текущей ситуации. Что сейчас происходит, чего ждать, где потенциальный вход?'}

Отвечай коротко, по делу, на русском. Максимум 5-6 предложений."""

    t = threading.Thread(target=ask_claude_async, args=(prompt,))
    t.daemon = True
    t.start()
    return jsonify({"ok": True})

@app.route("/")
def index():
    return send_from_directory("static", "index.html")

if __name__ == "__main__":
    t = threading.Thread(target=update_loop, daemon=True)
    t.start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
