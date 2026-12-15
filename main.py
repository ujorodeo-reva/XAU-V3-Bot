import os, time, threading, requests, random, json
from flask import Flask
import yfinance as yf
import pandas as pd
import ta
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone, timedelta

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

app = Flask(__name__)
last_price = 0
last_rsi = 0
last_check = "Never"
active_trade = None
journal = []
stats = {"wins": 0, "losses": 0, "total_pnl": 0.0, "total_pnl_pct": 0.0}
trade_lock = threading.Lock()
JOURNAL_FILE = "journal.json"

# ===== NEW: PERSISTENT JOURNAL =====
def load_journal():
    global journal, stats
    try:
        if os.path.exists(JOURNAL_FILE):
            with open(JOURNAL_FILE, "r") as f:
                data = json.load(f)
                journal = data.get("journal", [])
                stats = data.get("stats", stats)
                print(f"LOADED {len(journal)} TRADES FROM FILE", flush=True)
    except Exception as e:
        print(f"LOAD JOURNAL FAIL {e}", flush=True)

def save_journal():
    try:
        with open(JOURNAL_FILE, "w") as f:
            json.dump({"journal": journal, "stats": stats}, f)
    except Exception as e:
        print(f"SAVE JOURNAL FAIL {e}", flush=True)

load_journal()

def lagos_time():
    return (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%H:%M:%S")

def lagos_datetime():
    return (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")

def send_tg(text):
    for attempt in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                      json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=12)
            if r.status_code == 200:
                return True
        except Exception as e:
            print(f"SEND FAIL {e}", flush=True)
        time.sleep(2)
    return False

def get_spot_price():
    urls = ["https://api.gold-api.com/price/XAU","https://api.metals.live/v1/spot"]
    for url in urls:
        try:
            r = requests.get(url, timeout=8).json()
            if "price" in r: return float(r["price"])
            if isinstance(r, list) and len(r)>0 and "gold" in r[0]: return float(r[0]["gold"])
        except: continue
    return None

def _download_history():
    time.sleep(random.uniform(0.5,1))
    df = yf.download("GC=F", period="7d", interval="5m", progress=False, auto_adjust=True, threads=False)
    if df.empty: return None
    if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
    df = df.dropna()
    close = df['Close']
    vol = df['Volume'] if 'Volume' in df.columns else None
    if len(close) < 100: return None
    ema9 = float(ta.trend.ema_indicator(close, window=9).iloc[-1])
    ema20 = float(ta.trend.ema_indicator(close, window=20).iloc[-1])
    ema21 = float(ta.trend.ema_indicator(close, window=21).iloc[-1])
    ema50 = float(ta.trend.ema_indicator(close, window=50).iloc[-1])  # NEW
    ema200 = float(ta.trend.ema_indicator(close, window=200).iloc[-1] if len(close)>=200 else ta.trend.ema_indicator(close, window=100).iloc[-1])
    rsi = float(ta.momentum.rsi(close, window=14).iloc[-1])
    rsi_prev = float(ta.momentum.rsi(close, window=14).iloc[-2])
    roc = float(ta.momentum.roc(close, window=9).iloc[-1])
    fut_price = float(close.iloc[-1])
    vol_avg = float(vol.rolling(20).mean().iloc[-1]) if vol is not None and len(vol)>=20 else 0
    vol_now = float(vol.iloc[-1]) if vol is not None else 0
    vol_prev = float(vol.iloc[-2]) if vol is not None and len(vol)>=2 else 0
    if vol_avg == 0 or vol_now == 0 or pd.isna(vol_avg) or pd.isna(vol_now):
        vol_ok = True
        vol_avg = 200
        vol_now = 200
        vol_prev = 150
    else:
        vol_ok = vol_now >= vol_avg*0.40
    ema9_prev = float(ta.trend.ema_indicator(close, window=9).iloc[-2])
    ema50_prev = float(ta.trend.ema_indicator(close, window=50).iloc[-2])  # NEW
    ema_spread = (max(ema9, ema20, ema21) - min(ema9, ema20, ema21)) / fut_price * 100
    return {"ema9":ema9,"ema20":ema20,"ema21":ema21,"ema50":ema50,"ema200":ema200,"rsi":rsi,"rsi_prev":rsi_prev,"roc":roc,"fut_price":fut_price,"vol_ok":vol_ok,"vol_now":vol_now,"vol_avg":vol_avg,"vol_prev":vol_prev,"ema9_slope_up":ema9>ema9_prev,"ema9_slope_down":ema9<ema9_prev,"ema50_slope_up":ema50>ema50_prev,"ema50_slope_down":ema50<ema50_prev,"ema_spread":ema_spread}

def get_history():
    for retry in range(2):
        try:
            with ThreadPoolExecutor(max_workers=1) as ex:
                future = ex.submit(_download_history)
                result = future.result(timeout=30)
                if result is not None:
                    return result
        except FutureTimeout:
            print(f"HISTORY TIMEOUT 30s retry {retry}", flush=True)
        except Exception as e:
            print(f"HISTORY FAIL retry {retry} {e}", flush=True)
        time.sleep(10)
    return None

def get_data():
    spot = get_spot_price()
    hist = get_history()
    if hist is None: return None
    if spot is None: spot = hist["fut_price"] - 18.0
    premium = hist["fut_price"] - spot
    return {"price":spot,"fut_price":hist["fut_price"],"ema9":hist["ema9"]-premium,"ema20":hist["ema20"]-premium,"ema21":hist["ema21"]-premium,"ema50":hist["ema50"]-premium,"ema200":hist["ema200"]-premium,"rsi":hist["rsi"],"rsi_prev":hist["rsi_prev"],"roc":hist["roc"],"vol_ok":hist["vol_ok"],"vol_now":hist["vol_now"],"vol_avg":hist["vol_avg"],"vol_prev":hist["vol_prev"],"ema9_slope_up":hist["ema9_slope_up"],"ema9_slope_down":hist["ema9_slope_down"],"ema50_slope_up":hist["ema50_slope_up"],"ema50_slope_down":hist["ema50_slope_down"],"ema_spread":hist["ema_spread"]}

def close_trade(exit_price, reason):
    global active_trade
    with trade_lock:
        if not active_trade: return
        entry = active_trade["entry"]
        direction = active_trade["dir"]
        pnl = (exit_price - entry) if direction == "BUY" else (entry - exit_price)
        pnl_pct = (pnl / entry) * 100
        is_win = pnl > 0
        journal.append({"dir":direction,"entry":entry,"exit":exit_price,"tp":active_trade["tp"],"sl":active_trade["sl"],"reason":reason,"pnl":pnl,"pnl_pct":pnl_pct,"win":is_win,"entry_time":active_trade.get("entry_time",""),"exit_time":lagos_datetime()})
        stats["total_pnl"] += pnl
        stats["total_pnl_pct"] += pnl_pct
        if is_win: stats["wins"] += 1
        else: stats["losses"] += 1
        save_journal()  # NEW: save instantly
        total = stats["wins"] + stats["losses"]
        win_rate = (stats["wins"] / total * 100) if total > 0 else 0
        emoji = "✅" if is_win else "❌"
        send_tg(f"{emoji} <b>{reason} {direction}</b>\n{entry:.2f} -&gt; {exit_price:.2f}\nPnL: {pnl:+.2f} ({pnl_pct:+.2f}%)\n--- JOURNAL ---\nWins: {stats['wins']} | Losses: {stats['losses']} | Win Rate: {win_rate:.1f}%\nTotal PnL: {stats['total_pnl']:+.2f} ({stats['total_pnl_pct']:+.2f}%)\nTotal Trades: {total}")
        active_trade = None

def fast_price_loop():
    global last_price, last_check
    print("FAST LOOP STARTED - every 5s", flush=True)
    while True:
        try:
            spot = get_spot_price()
            if spot is not None:
                last_price = spot
                last_check = lagos_time()
                if active_trade:
                    entry = active_trade["entry"]
                    if active_trade["dir"] == "BUY":
                        if spot >= active_trade["tp"]:
                            close_trade(spot, "TP HIT BUY")
                        elif spot <= active_trade["sl"]:
                            close_trade(spot, "SL HIT BUY")
                    else:
                        if spot <= active_trade["tp"]:
                            close_trade(spot, "TP HIT SELL")
                        elif spot >= active_trade["sl"]:
                            close_trade(spot, "SL HIT SELL")
            time.sleep(5)
        except Exception as e:
            print(f"FAST ERR {e}", flush=True)
            time.sleep(5)

def check_market():
    global last_rsi, active_trade
    print("MARKET V14.4 EMA50 + PERSISTENT JOURNAL STARTED", flush=True)
    while True:
        try:
            d = get_data()
            if d is None:
                print("NO DATA - retry in 60s", flush=True)
                time.sleep(60); continue
            price = d["price"]; ema9=d["ema9"]; ema20=d["ema20"]; ema21=d["ema21"]; ema50=d["ema50"]; ema200=d["ema200"]; rsi=d["rsi"]; roc=d["roc"]
            last_rsi=rsi
            print(f"SIGNAL CHECK {price:.2f} RSI {rsi:.1f} ROC {roc:.4f} SPREAD {d['ema_spread']:.3f}% EMA50 {ema50:.2f}", flush=True)
            if active_trade:
                time.sleep(60); continue
            dist_200 = abs(price-ema200)/price*100
            if abs(roc) < 0.001 and d["ema_spread"] > 0.3:
                print("DEAD FLAT SKIP", flush=True); time.sleep(90); continue
            buy_ema = (d["ema_spread"] < 0.15) and (abs(price - ema20)/price*100 < 0.15) and (ema9 > ema20) and (price > ema9)
            sell_ema = (d["ema_spread"] < 0.15) and (abs(price - ema20)/price*100 < 0.15) and (ema9 < ema20) and (price < ema9)
            buy_rsi = (45 < rsi < 58) and (rsi > d["rsi_prev"])
            sell_rsi = (42 < rsi < 55) and (rsi < d["rsi_prev"])
            buy_mom = (roc > 0.002) and (d["vol_now"] > d["vol_prev"]) and d["ema9_slope_up"]
            sell_mom = (roc < -0.002) and (d["vol_now"] > d["vol_prev"]) and d["ema9_slope_down"]
            dist_ok = 0.05 < dist_200 < 1.0
            # NEW: EMA50 trend filter - must agree with direction
            buy_trend = (price > ema200) and (price > ema20) and (price > ema50) and (ema50 > ema200) and d["ema50_slope_up"]
            sell_trend = (price < ema200) and (price < ema20) and (price < ema50) and (ema50 < ema200) and d["ema50_slope_down"]
            buy_filters = [
                (f"1. EMA Squeeze {d['ema_spread']:.3f}% + Price near EMA20", buy_ema),
                (f"2. RSI Turning Up {d['rsi_prev']:.1f} -&gt; {rsi:.1f}", buy_rsi),
                (f"3. EARLY MOM ROC {roc:.3f}% + Vol Building", buy_mom),
                (f"4. Dist {dist_200:.2f}% Near 200", dist_ok),
                (f"5. Trend Price&gt;EMA200 + EMA20 + EMA50 {ema50:.2f}", buy_trend),
            ]
            sell_filters = [
                (f"1. EMA Squeeze {d['ema_spread']:.3f}% + Price near EMA20", sell_ema),
                (f"2. RSI Turning Down {d['rsi_prev']:.1f} -&gt; {rsi:.1f}", sell_rsi),
                (f"3. EARLY MOM ROC {roc:.3f}% + Vol Building", sell_mom),
                (f"4. Dist {dist_200:.2f}% Near 200", dist_ok),
                (f"5. Trend Price&lt;EMA200 + EMA20 + EMA50 {ema50:.2f}", sell_trend),
            ]
            buy_score = sum(1 for _,ok in buy_filters if ok)
            sell_score = sum(1 for _,ok in sell_filters if ok)
            if buy_score == 5:
                tp=price+40; sl=price-20
                details="\n".join([f"{'✅' if ok else '❌'} {name}" for name,ok in buy_filters])
                if send_tg(f"⚡ <b>BUY 5/5 EARLY + EMA50</b>\nSPOT {price:.2f} FUT {d['fut_price']:.2f}\nEntry {price:.2f}\nTP {tp:.2f} (+$40)\nSL {sl:.2f} (-$20)\nEMA50 {ema50:.2f}\n\n{details}\nScore {buy_score}/5"):
                    with trade_lock:
                        active_trade={"dir":"BUY","entry":price,"tp":tp,"sl":sl,"entry_time":lagos_datetime(),"scores":f"{buy_score}/5","details":details}
            elif sell_score == 5:
                tp=price-40; sl=price+20
                details="\n".join([f"{'✅' if ok else '❌'} {name}" for name,ok in sell_filters])
                if send_tg(f"⚡ <b>SELL 5/5 EARLY + EMA50</b>\nSPOT {price:.2f} FUT {d['fut_price']:.2f}\nEntry {price:.2f}\nTP {tp:.2f} (-$40)\nSL {sl:.2f} (+$20)\nEMA50 {ema50:.2f}\n\n{details}\nScore {sell_score}/5"):
                    with trade_lock:
                        active_trade={"dir":"SELL","entry":price,"tp":tp,"sl":sl,"entry_time":lagos_datetime(),"scores":f"{sell_score}/5","details":details}
            time.sleep(120)
        except Exception as e:
            print(f"ERR {e}", flush=True); time.sleep(60)

def telegram_loop():
    global last_price
    offset=0
    while True:
        try:
            r=requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates", params={"offset":offset,"timeout":25}, timeout=30).json()
            for upd in r.get("result", []):
                offset=upd["update_id"]+1
                text=upd.get("message",{}).get("text",""); chat=str(upd.get("message",{}).get("chat",{}).get("id",""))
                if chat!=CHAT_ID: continue
                if "/status" in text or "/start" in text:
                    tr="No trade" if not active_trade else f"{active_trade['dir']} {active_trade['entry']:.2f}"
                    send_tg(f"✅ <b>V14.4 EMA50 LIVE</b>\nSPOT {last_price:.2f}\n{tr}\nLast {last_check} Lagos\nSaved Trades: {len(journal)}")
                elif "/pnl" in text or "/stats" in text:
                    total = stats["wins"] + stats["losses"]
                    wr = (stats["wins"]/total*100) if total>0 else 0
                    send_tg(f"📊 <b>PNL STATS</b>\nWins: {stats['wins']}\nLosses: {stats['losses']}\nWin Rate: {wr:.1f}%\nTotal PnL: {stats['total_pnl']:+.2f} ({stats['total_pnl_pct']:+.2f}%)\nTotal Trades: {total}")
                elif "/journal" in text or "/alltrades" in text:
                    if not journal:
                        send_tg("📓 <b>JOURNAL EMPTY</b>\nNo closed trades yet.")
                    else:
                        lines = [f"📓 <b>ALL TRADES ({len(journal)})</b>\n"]
                        for t in journal[-10:]:
                            e = "✅" if t["win"] else "❌"
                            lines.append(f"{e} {t['dir']} {t['entry']:.2f} -&gt; {t['exit']:.2f} | {t['pnl']:+.2f} ({t['pnl_pct']:+.2f}%) | {t['reason']} | {t.get('entry_time','')}")
                        send_tg("\n".join(lines))
        except: time.sleep(3)

@app.route("/")
def home(): return f"V14.4 EMA50 {last_price} {last_check} | Wins {stats['wins']} Losses {stats['losses']} PnL {stats['total_pnl']:.2f} Saved {len(journal)}"

threading.Thread(target=telegram_loop, daemon=True).start()
threading.Thread(target=fast_price_loop, daemon=True).start()
threading.Thread(target=check_market, daemon=True).start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
