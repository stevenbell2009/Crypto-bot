import time
from datetime import datetime

import ccxt
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Crypto Bot Phone Dashboard", page_icon="📱", layout="wide")

DEFAULTS = {
    "mode": "PAPER",
    "balance": 1000.0,
    "positions": {},
    "logs": [],
    "wins": 0,
    "losses": 0,
    "total_pnl": 0.0,
    "symbols": ["BTC/USDT", "ETH/USDT"],
    "market_rows": [],
    "api_key": "",
    "api_secret": "",
}

for k, v in DEFAULTS.items():
    if k not in st.session_state:
        st.session_state[k] = v

BLACKLIST = {"USDC/USDT", "FDUSD/USDT", "TUSD/USDT", "DAI/USDT", "EUR/USDT", "GBP/USDT"}

PRESETS = {
    "Safe": {"fast": 20, "slow": 50, "trend": 200, "rsi_min": 50.0, "rsi_max": 62.0, "stop": 1.0, "take": 2.0, "trail": 1.0, "trade_value": 50.0, "max_pairs": 3},
    "Balanced": {"fast": 10, "slow": 30, "trend": 100, "rsi_min": 45.0, "rsi_max": 68.0, "stop": 1.0, "take": 2.5, "trail": 1.2, "trade_value": 75.0, "max_pairs": 4},
    "Aggressive": {"fast": 7, "slow": 21, "trend": 50, "rsi_min": 40.0, "rsi_max": 75.0, "stop": 1.5, "take": 3.0, "trail": 1.5, "trade_value": 100.0, "max_pairs": 5},
}

def log(msg):
    stamp = datetime.now().strftime("%H:%M:%S")
    st.session_state.logs.insert(0, f"[{stamp}] {msg}")
    st.session_state.logs = st.session_state.logs[:250]

def make_exchange():
    if st.session_state.mode == "LIVE":
        return ccxt.binance({
            "apiKey": st.session_state.api_key,
            "secret": st.session_state.api_secret,
            "enableRateLimit": True,
            "options": {"defaultType": "spot"},
        })
    return ccxt.binance({"enableRateLimit": True})

def calc_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.rolling(period).mean()
    avg_loss = loss.rolling(period).mean()
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

def fetch_df(exchange, symbol, timeframe, fast, slow, trend):
    ohlcv = exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=260)
    df = pd.DataFrame(ohlcv, columns=["time", "open", "high", "low", "close", "volume"])
    df["fast"] = df["close"].rolling(fast).mean()
    df["slow"] = df["close"].rolling(slow).mean()
    df["trend"] = df["close"].rolling(trend).mean()
    df["rsi"] = calc_rsi(df["close"], 14)
    return df

def check_signal(df, rsi_min, rsi_max):
    last = df.iloc[-1]
    prev = df.iloc[-2]
    if pd.isna(last["fast"]) or pd.isna(last["slow"]) or pd.isna(last["trend"]) or pd.isna(last["rsi"]):
        return None, "warming up"
    if prev["fast"] < prev["slow"] and last["fast"] > last["slow"]:
        if last["close"] > last["trend"] and rsi_min < last["rsi"] < rsi_max:
            return "buy", "MA cross + trend + RSI"
        return None, "buy blocked by trend/RSI"
    if prev["fast"] > prev["slow"] and last["fast"] < last["slow"]:
        return "sell", "MA cross down"
    return None, "no signal"

def auto_pick_pairs(exchange, max_pairs):
    log("Scanning Binance for high-volume USDT pairs...")
    try:
        markets = exchange.load_markets()
        tickers = exchange.fetch_tickers()
    except Exception as e:
        log(f"Auto-pair scan failed: {e}")
        return ["BTC/USDT", "ETH/USDT"]

    candidates = []
    for symbol, ticker in tickers.items():
        if not symbol.endswith("/USDT") or symbol in BLACKLIST:
            continue
        if symbol not in markets or not markets[symbol].get("active", False):
            continue
        volume = ticker.get("quoteVolume", 0)
        change = ticker.get("percentage", 0)
        if volume is None or change is None:
            continue
        if volume < 25_000_000 or change > 10 or change < -5:
            continue
        candidates.append((symbol, volume, change, volume + change * 1_000_000))
    candidates.sort(key=lambda x: x[3], reverse=True)
    picked = [x[0] for x in candidates[:int(max_pairs)]] or ["BTC/USDT", "ETH/USDT"]
    st.session_state.symbols = picked
    log("Auto-picked pairs: " + ", ".join(picked))
    return picked

def buy(exchange, symbol, price, trade_value, stop_pct, take_pct):
    if symbol in st.session_state.positions:
        return
    amount = trade_value / price
    if st.session_state.mode == "LIVE":
        try:
            exchange.create_market_buy_order(symbol, amount)
            log(f"LIVE BUY {symbol} approx {price:.2f}")
        except Exception as e:
            log(f"LIVE BUY FAILED {symbol}: {e}")
            return
    else:
        if st.session_state.balance < trade_value:
            log("Not enough paper balance.")
            return
        st.session_state.balance -= trade_value
        log(f"PAPER BUY {symbol} @ {price:.2f}")
    st.session_state.positions[symbol] = {"entry": price, "last": price, "amount": amount, "trade_value": trade_value, "highest": price, "stop": price * (1 - stop_pct), "take": price * (1 + take_pct)}

def sell(exchange, symbol, price, reason):
    if symbol not in st.session_state.positions:
        return
    pos = st.session_state.positions[symbol]
    value = pos["amount"] * price
    pnl = value - pos["trade_value"]
    if st.session_state.mode == "LIVE":
        try:
            exchange.create_market_sell_order(symbol, pos["amount"])
            log(f"LIVE SELL {symbol} approx {price:.2f} | est PnL {pnl:.2f}")
        except Exception as e:
            log(f"LIVE SELL FAILED {symbol}: {e}")
            return
    else:
        st.session_state.balance += value
        log(f"PAPER SELL {symbol} @ {price:.2f} | PnL {pnl:.2f} | {reason}")
    st.session_state.total_pnl += pnl
    if pnl >= 0:
        st.session_state.wins += 1
    else:
        st.session_state.losses += 1
    del st.session_state.positions[symbol]

def manage_position(exchange, symbol, price, trail_pct):
    if symbol not in st.session_state.positions:
        return
    pos = st.session_state.positions[symbol]
    pos["last"] = price
    if price > pos["highest"]:
        pos["highest"] = price
        new_stop = price * (1 - trail_pct)
        if new_stop > pos["stop"]:
            pos["stop"] = new_stop
            log(f"{symbol} trailing stop moved to {new_stop:.2f}")
    if price <= pos["stop"]:
        sell(exchange, symbol, price, "stop/trailing stop")
    elif price >= pos["take"]:
        sell(exchange, symbol, price, "take profit")

def run_one_cycle(settings):
    exchange = make_exchange()
    market_rows = []
    for symbol in st.session_state.symbols:
        try:
            df = fetch_df(exchange, symbol, settings["timeframe"], settings["fast"], settings["slow"], settings["trend"])
            price = float(df.iloc[-1]["close"])
            rsi = df.iloc[-1]["rsi"]
            signal, reason = check_signal(df, settings["rsi_min"], settings["rsi_max"])
            manage_position(exchange, symbol, price, settings["trail"] / 100)
            if signal == "buy" and symbol not in st.session_state.positions:
                buy(exchange, symbol, price, settings["trade_value"], settings["stop"] / 100, settings["take"] / 100)
            elif signal == "sell" and symbol in st.session_state.positions:
                sell(exchange, symbol, price, reason)
            market_rows.append({"Pair": symbol, "Price": round(price, 4), "Signal": signal or "-", "RSI": "warming" if pd.isna(rsi) else round(float(rsi), 2), "Reason": reason})
        except Exception as e:
            log(f"Data error {symbol}: {e}")
            market_rows.append({"Pair": symbol, "Price": "-", "Signal": "-", "RSI": "-", "Reason": f"error: {e}"})
    st.session_state.market_rows = market_rows

def calc_equity():
    open_value = sum(p["amount"] * p.get("last", p["entry"]) for p in st.session_state.positions.values())
    return st.session_state.balance + open_value

st.title("📱 Crypto Bot Phone Dashboard")
st.caption("Paper mode by default. Live mode requires API keys and typing YES.")

with st.sidebar:
    st.header("Mode")
    mode_choice = st.radio("Select mode", ["PAPER", "LIVE"], index=0 if st.session_state.mode == "PAPER" else 1)
    if mode_choice == "LIVE":
        st.warning("LIVE mode can use real money.")
        st.session_state.api_key = st.text_input("Binance API Key", type="password")
        st.session_state.api_secret = st.text_input("Binance API Secret", type="password")
        confirm = st.text_input("Type YES to unlock LIVE")
        st.session_state.mode = "LIVE" if confirm == "YES" and st.session_state.api_key and st.session_state.api_secret else "PAPER"
    else:
        st.session_state.mode = "PAPER"

    st.divider()
    preset_name = st.selectbox("Preset", list(PRESETS.keys()))
    preset = PRESETS[preset_name]
    st.header("Settings")
    timeframe = st.selectbox("Timeframe", ["1m", "5m", "15m", "30m", "1h"], index=1)
    fast = st.number_input("Fast MA", value=preset["fast"], step=1)
    slow = st.number_input("Slow MA", value=preset["slow"], step=1)
    trend = st.number_input("Trend MA", value=preset["trend"], step=1)
    rsi_min = st.number_input("RSI Min", value=preset["rsi_min"], step=1.0)
    rsi_max = st.number_input("RSI Max", value=preset["rsi_max"], step=1.0)
    stop = st.number_input("Stop %", value=preset["stop"], step=0.1)
    take = st.number_input("Take %", value=preset["take"], step=0.1)
    trail = st.number_input("Trail %", value=preset["trail"], step=0.1)
    trade_value = st.number_input("Trade value USDT", value=preset["trade_value"], step=10.0)
    max_pairs = st.number_input("Max pairs", value=preset["max_pairs"], min_value=1, max_value=10, step=1)

settings = {"timeframe": timeframe, "fast": int(fast), "slow": int(slow), "trend": int(trend), "rsi_min": float(rsi_min), "rsi_max": float(rsi_max), "stop": float(stop), "take": float(take), "trail": float(trail), "trade_value": float(trade_value)}

col1, col2, col3 = st.columns(3)
with col1:
    if st.button("🔎 Auto-pick pairs", use_container_width=True):
        auto_pick_pairs(make_exchange(), int(max_pairs))
with col2:
    if st.button("▶️ Run one cycle", use_container_width=True):
        run_one_cycle(settings)
with col3:
    if st.button("🧹 Reset paper account", use_container_width=True):
        st.session_state.balance = 1000.0
        st.session_state.positions = {}
        st.session_state.wins = 0
        st.session_state.losses = 0
        st.session_state.total_pnl = 0.0
        st.session_state.market_rows = []
        log("Paper account reset.")

auto_refresh = st.toggle("Auto refresh every 30 seconds", value=False)
if auto_refresh:
    run_one_cycle(settings)
    time.sleep(30)
    st.rerun()

st.divider()
closed = st.session_state.wins + st.session_state.losses
win_rate = (st.session_state.wins / closed * 100) if closed else 0
m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Balance", f"${st.session_state.balance:.2f}")
m2.metric("Equity", f"${calc_equity():.2f}")
m3.metric("Open", len(st.session_state.positions))
m4.metric("Win rate", f"{win_rate:.1f}%")
m5.metric("Total PnL", f"${st.session_state.total_pnl:.2f}")

tab1, tab2, tab3, tab4 = st.tabs(["Market", "Positions", "Pairs", "Logs"])
with tab1:
    st.subheader("Market Signals")
    if st.session_state.market_rows:
        st.dataframe(pd.DataFrame(st.session_state.market_rows), use_container_width=True, hide_index=True)
    else:
        st.info("Press Auto-pick pairs, then Run one cycle.")
with tab2:
    rows = []
    for symbol, p in st.session_state.positions.items():
        pnl = (p["amount"] * p.get("last", p["entry"])) - p["trade_value"]
        rows.append({"Pair": symbol, "Entry": round(p["entry"], 4), "Last": round(p.get("last", p["entry"]), 4), "Stop": round(p["stop"], 4), "Take": round(p["take"], 4), "PnL": round(pnl, 2)})
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True) if rows else st.info("No open positions.")
with tab3:
    st.write(st.session_state.symbols)
with tab4:
    st.text_area("Live log", "\n".join(st.session_state.logs), height=350)
