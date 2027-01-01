#!/usr/bin/env python3
"""Paper trading με πραγματικές τιμές Hyperliquid/Binance. Δεν συνδέει πορτοφόλι και δεν στέλνει εντολές."""
import csv, json, os, sys, time, urllib.request
from datetime import datetime, timezone

COINS = ["ARB","kSHIB","HBAR","ANKR","ATH","VET","ARPA","RLC","RENDER","NKN","FET","POND","SUI","DOT","ATOM"]
BINANCE = ("ANKR","ATH","VET","ARPA","RLC","NKN","POND")
def coinbase(coin, interval, start_ms):
    g = {"1m":60,"15m":900}[interval]
    a = int(start_ms//1000); b = min(int(time.time()), a+300*g)
    url = f"https://api.exchange.coinbase.com/products/{coin}-USD/candles?granularity={g}&start={a}&end={b}"
    req = urllib.request.Request(url, headers={"User-Agent":"paper-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return [{"t":x[0]*1000,"l":x[1],"h":x[2],"o":x[3],"c":x[4],"T":(x[0]+g)*1000-1} for x in sorted(json.load(r))]
START, LEVERAGE, MARGIN = 60.0, 5, 0.20       # 5x με 20%: το stop κοστίζει ~2% του κεφαλαίου
STOP, TARGET, DAY_LIMIT = 0.02, 0.04, 0.06
COST = 0.001                                  # υπόθεση: προμήθειες + slippage
STATE, JOURNAL = "state.json", "journal.csv"

def candles(coin, interval, start_ms):
    if coin in ("ATH","NKN","POND"): return coinbase(coin, interval, start_ms)
    if coin in BINANCE:
        url = f"https://data-api.binance.vision/api/v3/klines?symbol={coin}USDT&interval={interval}&startTime={int(start_ms)}&limit=1000"
        with urllib.request.urlopen(url, timeout=20) as r:
            return [{"t":k[0],"o":k[1],"h":k[2],"l":k[3],"c":k[4],"T":k[6]} for k in json.load(r)]
    body = {"type":"candleSnapshot","req":{"coin":coin,"interval":interval,
            "startTime":int(start_ms),"endTime":int(time.time()*1000)}}
    req = urllib.request.Request("https://api.hyperliquid.xyz/info", json.dumps(body).encode(),
                                 {"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)

def scanner():
    best, scores = None, {}
    for coin in COINS:
        try:
            now = time.time()*1000
            c = [float(k["c"]) for k in candles(coin, "15m", now - 60*900_000) if k["T"] < now]
            if len(c) < 40: continue
            m = c[-1]/c[-8] - 1
            scores[coin] = m
            if not best or abs(m) > abs(best[1]): best = (coin, m, c)
        except Exception as e:
            print(f"  Scanner: {coin} χωρίς δεδομένα ({e})")
    return best, scores

def decide():
    found, scores = scanner()
    info = {"time":datetime.now(timezone.utc).isoformat(timespec="seconds"),"scores":scores}
    if not found: return None, info
    coin, m, c = found
    side = 1 if m > 0 else -1
    tide = side*(c[-1] - sum(c[-40:])/40) > 0      # Tide: με την τάση
    skeptic = 0.005 < abs(m) < 0.04                # Skeptic: ούτε αδύναμη ούτε υπερβολική
    info.update(coin=coin, move=m, side=side, tide=tide, skeptic=skeptic)
    return ((coin, side) if tide and skeptic else None), info

def diary(*row):
    new = not os.path.exists(JOURNAL)
    with open(JOURNAL, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new: w.writerow(["ωρα_utc","coin","side","entry","exit","pnl","balance"])
        w.writerow(row)

def check_exit(s):
    p = s["pos"]; d, e = p["side"], p["entry"]
    stop, target = e*(1-d*STOP), e*(1+d*TARGET)
    for k in candles(p["coin"], "1m", p["checked"]):
        if k["t"] < p["checked"]: continue
        o, h, l = float(k["o"]), float(k["h"]), float(k["l"])
        price = None
        if (l <= stop if d > 0 else h >= stop):    # αν πιαστούν και τα δύο, μετράει το stop
            price = min(o, stop) if d > 0 else max(o, stop)
        elif (h >= target if d > 0 else l <= target):
            price = target
        if price:
            pnl = p["size"]*(d*(price/e-1) - COST); s["balance"] += pnl
            diary(datetime.now(timezone.utc).isoformat(timespec="seconds"), p["coin"],
                  "long" if d > 0 else "short", e, price, round(pnl,2), round(s["balance"],2))
            print(f"  Trader: έκλεισε {p['coin']} {pnl:+.2f}$")
            s["pos"] = None; return
        if k["T"] < time.time()*1000: p["checked"] = k["T"] + 1

def checks(s, info):
    rows = []
    if os.path.exists(JOURNAL):
        with open(JOURNAL, encoding="utf-8") as f: rows = list(csv.reader(f))[1:]
    today = datetime.now(timezone.utc).date().isoformat()
    fees = sum(r[0].startswith(today) for r in rows) * s["balance"]*MARGIN*LEVERAGE*COST
    last = float(rows[-1][6]) if rows else START
    return {
        "Scanner": len(info["scores"]) >= 10,
        "Tide": bool(info.get("tide")),
        "Skeptic": bool(info.get("skeptic")),
        "Sizer": 0 < info["size"]*(STOP+COST) <= s["balance"]*0.025,
        "Trader": s["pos"] is None,
        "Risk": not info["halted"],
        "Diary": abs(last - s["balance"]) < 0.01,
        "Fee": fees < s["day_start"]*0.01,
    }

def step(s):
    today = datetime.now(timezone.utc).date().isoformat()
    if s["day"] != today: s["day"], s["day_start"] = today, s["balance"]
    if s["pos"]: check_exit(s)
    halted = s["balance"] <= s["day_start"]*(1-DAY_LIMIT)
    d, info = decide()
    info.update(halted=halted, size=s["balance"]*MARGIN*LEVERAGE)
    info["checks"] = checks(s, info)
    s["info"] = info
    if d and all(info["checks"].values()):
        coin, side = d
        price = float(candles(coin, "1m", time.time()*1000 - 600_000)[-1]["c"])
        s["pos"] = {"coin":coin,"side":side,"entry":price,"size":info["size"],
                    "checked":(int(time.time()//60)+1)*60000}
        print(f"  Trader: εικονικό {'LONG' if side>0 else 'SHORT'} {coin} @ {price}")
    failed = [n for n, ok in info["checks"].items() if not ok]
    print(f"  Έλεγχοι που δεν πέρασαν: {', '.join(failed) or 'κανένας'}")
    print(f"  Υπόλοιπο: {s['balance']:.2f}$ | θέση: {s['pos']['coin'] if s['pos'] else '-'}")

def main():
    s = {"balance":START,"day":"","day_start":START,"pos":None}
    if os.path.exists(STATE):
        with open(STATE) as f: s = json.load(f)
    while True:
        print(datetime.now().strftime("%d/%m %H:%M"))
        try: step(s)
        except Exception as e: print("  Σφάλμα, ξαναδοκιμάζω στον επόμενο κύκλο:", e)
        with open(STATE,"w") as f: json.dump(s, f)
        if "--once" in sys.argv: break
        time.sleep(900 - time.time()%900 + 5)

if __name__ == "__main__":
    main()
