"""
XAU/USD 1H EMA cross alert bot
- EMA 9 / EMA 21 cross (EMA 200 = trend filter)
- ONLY 1H timeframe (you take the trade on 15m)
- ONE alert per cross: closed candles only, saved to disk so a restart never re-sends
- No backlog: on restart it checks only the latest closed 1H candle

pip install requests pandas
"""
import json
import os
import time
from datetime import datetime, timezone, timedelta

import pandas as pd
import requests

# ---------------- SETTINGS ----------------
TELEGRAM_TOKEN = "PUT_BOT_TOKEN"
CHAT_ID = "PUT_CHAT_ID"

# Data feed: Twelve Data spot XAU/USD (free key at twelvedata.com)
# Use the SAME kind of feed as your TradingView chart (spot XAUUSD), not futures (GC=F).
TD_API_KEY = "PUT_TWELVEDATA_KEY"
SYMBOL = "XAU/USD"
INTERVAL = "1h"

FAST, SLOW, TREND = 9, 21, 200
REQUIRE_200_FILTER = True      # buy only above EMA200, sell only below
MAX_ALERT_AGE_MIN = 20         # skip if the closed candle is older than this (no late/backlog alerts)

RISK_USD = 50
ATR_LEN = 14
SL_ATR_MULT = 1.0              # SL distance = 1 x 1H ATR
RR = 2.0                       # TP = 2 x SL
OUNCES_PER_LOT = 100           # 1.00 lot gold = 100 oz

STATE_FILE = "last_alert.json"
# ------------------------------------------


def get_candles() -> pd.DataFrame:
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={
            "symbol": SYMBOL,
            "interval": INTERVAL,
            "outputsize": 400,
            "timezone": "UTC",
            "apikey": TD_API_KEY,
        },
        timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    if "values" not in data:
        raise RuntimeError(f"Data error: {data}")
    df = pd.DataFrame(data["values"])
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    for c in ("open", "high", "low", "close"):
        df[c] = df[c].astype(float)
    df = df.sort_values("datetime").reset_index(drop=True)

    # Drop the still-forming candle: keep only fully closed 1H candles
    now = datetime.now(timezone.utc)
    df = df[df["datetime"] + timedelta(hours=1) <= now].reset_index(drop=True)
    return df


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df["ema_f"] = df["close"].ewm(span=FAST, adjust=False).mean()
    df["ema_s"] = df["close"].ewm(span=SLOW, adjust=False).mean()
    df["ema_t"] = df["close"].ewm(span=TREND, adjust=False).mean()
    prev_close = df["close"].shift()
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    df["atr"] = tr.ewm(span=ATR_LEN, adjust=False).mean()
    return df


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_state(state: dict):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def send_telegram(text: str):
    requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text},
        timeout=20,
    )


def check_once():
    df = add_indicators(get_candles())
    if len(df) < TREND + 2:
        return
    cur, prev = df.iloc[-1], df.iloc[-2]
    candle_id = cur["datetime"].isoformat()

    state = load_state()
    if state.get("last_candle") == candle_id:
        return  # this candle was already handled -> never alert twice

    # Mark handled immediately so nothing can re-send it
    state["last_candle"] = candle_id
    save_state(state)

    bull = prev["ema_f"] <= prev["ema_s"] and cur["ema_f"] > cur["ema_s"]
    bear = prev["ema_f"] >= prev["ema_s"] and cur["ema_f"] < cur["ema_s"]
    if not (bull or bear):
        return

    if REQUIRE_200_FILTER:
        if bull and cur["close"] < cur["ema_t"]:
            return
        if bear and cur["close"] > cur["ema_t"]:
            return

    close_time = cur["datetime"] + timedelta(hours=1)
    age_min = (datetime.now(timezone.utc) - close_time).total_seconds() / 60
    if age_min > MAX_ALERT_AGE_MIN:
        return  # too old (bot was down) -> skip, no late alert

    side = "BUY" if bull else "SELL"
    price = cur["close"]
    sl_dist = round(cur["atr"] * SL_ATR_MULT, 2)
    tp_dist = round(sl_dist * RR, 2)
    sl = price - sl_dist if bull else price + sl_dist
    tp = price + tp_dist if bull else price - tp_dist
    lot = max(round(RISK_USD / (sl_dist * OUNCES_PER_LOT), 2), 0.01)
    real_risk = round(lot * sl_dist * OUNCES_PER_LOT, 2)

    msg = (
        f"{'🟢' if bull else '🔴'} {side} SIGNAL · XAU/USD · 1H\n"
        f"EMA {FAST} crossed {'above' if bull else 'below'} EMA {SLOW}\n"
        f"────────────\n"
        f"Close: {price:.2f}\n"
        f"EMA {FAST}: {cur['ema_f']:.2f}\n"
        f"EMA {SLOW}: {cur['ema_s']:.2f}\n"
        f"EMA {TREND}: {cur['ema_t']:.2f} · price {'ABOVE' if price > cur['ema_t'] else 'BELOW'}\n"
        f"────────────\n"
        f"Take the entry on 15m in this direction.\n"
        f"Ref SL: {sl:.2f} ({sl_dist} USD)\n"
        f"Ref TP: {tp:.2f} ({tp_dist} USD) · R:R 1:{RR:g}\n"
        f"Lot {lot} ≈ risk ${real_risk}\n"
        f"Recalculate SL/TP from your actual 15m fill price.\n"
        f"Candle closed: {close_time.strftime('%d %b %H:%M')} UTC"
    )
    send_telegram(msg)


def seconds_to_next_hour_close() -> float:
    now = datetime.now(timezone.utc)
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return (nxt - now).total_seconds()


if __name__ == "__main__":
    # Check once on start (handles only the latest closed candle, never a backlog)
    try:
        check_once()
    except Exception as e:
        print("error:", e)

    while True:
        time.sleep(seconds_to_next_hour_close() + 15)  # 15s after the 1H close
        try:
            check_once()
        except Exception as e:
            print("error:", e)
