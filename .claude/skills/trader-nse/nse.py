#!/usr/bin/env python3
"""NSE tools for trader-nse. Standard library only, no network.

The data comes from the official NSE MCP connectors (nse-bhavcopy, cm-market):
Claude saves each tool response as JSON under trader/nse/, and this script
does the arithmetic. Nothing here places an order.

    python3 nse.py clock                                   # is NSE open? (IST)
    python3 nse.py metrics trader/nse/history --asof 2026-11-25 --out trader/metrics.json
    python3 nse.py plan --orders trader/orders.json --metrics trader/metrics.json
    python3 nse.py replay --plan trader/plan.json --day trader/nse/day-2026-11-26.json
    python3 nse.py charges --segment equity_intraday --buy 7975.60 --sell 7924.53 --orders 8
    python3 nse.py fno --budget 10000 --lot 65 --spot 25873 --strike 26100 --days 5.26 --iv 17.67

metrics   indicators per stock from daily OHLCV, using ONLY rows on or before
          --asof (the no-look-ahead rule): returns, distance from the 20-day
          average, 5 vs 20 day trend, distance from the high, volume vs
          average, daily volatility (sigma) and average true range.
plan      freezes a trade plan before the open: entry at the open, a gap
          filter, stop and target in multiples of each stock's sigma, exit at
          the close. Writes plan.json plus its sha256, and adds stop_loss and
          target to each order so trader-risk can check the risk per trade.
replay    plays a frozen plan against a day's official OHLC. Refuses if the
          plan changed since it was frozen. When the day touched both the stop
          and the target, the stop is assumed to have come first.
charges   Indian statutory charges (STT, exchange, SEBI, stamp duty, GST) plus
          brokerage, for equity intraday, equity delivery, futures, options.
fno       can this budget hold one lot? Futures margin and option premium,
          with a Black-Scholes estimate when no option price is given.
clock     NSE session in IST: pre-open 09:00, open 09:15, close 15:30, Mon-Fri,
          plus the holidays in trader/nse_holidays.json if you keep one.
"""

import argparse
import datetime
import hashlib
import json
import math
import os
import statistics
import sys

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
RUPEE = "₹"

# Statutory charges as rates of turnover. Commonly published rates as of 2025;
# budgets change STT, so check a recent contract note and override them in
# trader/config.json under "nse_charges" (same keys).
CHARGES = {
    "as_of": "2025 published rates; verify against your contract note",
    "equity_intraday": {"stt_buy": 0.0, "stt_sell": 0.00025, "exchange": 0.0000297,
                        "sebi": 0.000001, "stamp_buy": 0.00003},
    "equity_delivery": {"stt_buy": 0.001, "stt_sell": 0.001, "exchange": 0.0000297,
                        "sebi": 0.000001, "stamp_buy": 0.00015},
    "futures": {"stt_buy": 0.0, "stt_sell": 0.0002, "exchange": 0.0000173,
                "sebi": 0.000001, "stamp_buy": 0.00002},
    "options": {"stt_buy": 0.0, "stt_sell": 0.001, "exchange": 0.0003503,
                "sebi": 0.000001, "stamp_buy": 0.00003},
    "gst": 0.18,
}
SEGMENTS = ("equity_intraday", "equity_delivery", "futures", "options")


class NseError(Exception):
    pass


# ---------------------------------------------------------------- files

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise NseError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise NseError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")


def sha256_file(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def money(x):
    x = float(x)
    sign = "-" if x < 0 else ""
    return sign + RUPEE + "{:,.2f}".format(abs(x))


def signed(x):
    return ("+" if x >= 0 else "-") + RUPEE + "{:,.2f}".format(abs(x))


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- clock

def clock(now=None, holidays=()):
    now = (now or datetime.datetime.now(IST)).astimezone(IST)
    d = now.date()
    t = now.time()
    hol = {str(h.get("date") if isinstance(h, dict) else h): (h.get("name", "holiday") if isinstance(h, dict) else "holiday")
           for h in holidays}

    def trading(day):
        return day.weekday() < 5 and day.isoformat() not in hol

    pre, opn, cls = datetime.time(9, 0), datetime.time(9, 15), datetime.time(15, 30)
    if not trading(d):
        why = hol.get(d.isoformat(), "weekend")
        state = "closed (%s)" % why
    elif t < pre:
        state = "closed, pre-open starts 09:00"
    elif t < opn:
        state = "pre-open session (orders collected, no continuous trading until 09:15)"
    elif t < cls:
        state = "OPEN until 15:30"
    else:
        state = "closed for the day"
    nxt = d if (trading(d) and t < opn) else d + datetime.timedelta(days=1)
    while not trading(nxt):
        nxt += datetime.timedelta(days=1)
    return {"now_ist": now.strftime("%Y-%m-%d %H:%M"), "weekday": now.strftime("%A"), "state": state,
            "next_open": "%s 09:15 IST" % nxt.isoformat(), "holidays_loaded": len(hol)}


# ---------------------------------------------------------------- metrics

def rows_of(doc):
    """OHLCV rows from a saved get_stock_history response (or a plain list)."""
    rows = doc.get("data", doc) if isinstance(doc, dict) else doc
    out = []
    for r in rows or []:
        c = _f(r.get("close"))
        if c is None or not r.get("date"):
            continue
        out.append({"date": str(r["date"])[:10], "open": _f(r.get("open")) or c, "high": _f(r.get("high")) or c,
                    "low": _f(r.get("low")) or c, "close": c, "volume": _f(r.get("volume")) or 0.0})
    out.sort(key=lambda r: r["date"])
    return out


def metrics_for(symbol, rows, asof, sector=None):
    rows = [r for r in rows if r["date"] <= asof]
    if len(rows) < 21:
        raise NseError("%s: %d sessions on or before %s, need at least 21" % (symbol, len(rows), asof))
    c = [r["close"] for r in rows]
    v = [r["volume"] for r in rows]

    def sma(n):
        return sum(c[-n:]) / n

    rets = [c[i] / c[i - 1] - 1 for i in range(len(c) - 20, len(c))]
    trs = []
    for i in range(len(rows) - 14, len(rows)):
        h, l, pc = rows[i]["high"], rows[i]["low"], rows[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)) / pc)
    avg_vol = sum(v[-21:]) / 21
    m = {"ticker": symbol, "asof": rows[-1]["date"], "close": c[-1],
         "ret_1d": round((c[-1] / c[-2] - 1) * 100, 2),
         "ret_5d": round((c[-1] / c[-6] - 1) * 100, 2),
         "ret_20d": round((c[-1] / c[-21] - 1) * 100, 2),
         "vs_sma20": round((c[-1] / sma(20) - 1) * 100, 2),
         "sma5_over_sma20": round((sma(5) / sma(20) - 1) * 100, 2),
         "off_high": round((c[-1] / max(c[-21:]) - 1) * 100, 2),
         "vol_ratio": round(v[-1] / avg_vol, 2) if avg_vol else None,
         "daily_vol_pct": round(statistics.pstdev(rets) * 100, 2),
         "atr_pct": round(sum(trs) / len(trs) * 100, 2)}
    if sector:
        m["sector"] = sector
    return m


def cmd_metrics(a):
    sectors = read_json(a.sectors, "sectors file", required=False) or {}
    files = sorted(f for f in os.listdir(a.history) if f.endswith(".json"))
    if not files:
        raise NseError("no .json history files in %s (save get_stock_history responses there)" % a.history)
    out, skipped = [], []
    for f in files:
        doc = read_json(os.path.join(a.history, f), "history")
        sym = str((doc.get("symbol") if isinstance(doc, dict) else None) or f[:-5]).upper()
        try:
            out.append(metrics_for(sym, rows_of(doc), a.asof, sectors.get(sym)))
        except NseError as e:
            skipped.append(str(e))
    write_json(a.out, out)
    cols = ("close", "ret_1d", "ret_5d", "ret_20d", "vs_sma20", "sma5_over_sma20", "off_high", "vol_ratio",
            "daily_vol_pct", "atr_pct")
    print("Indicators as of %s close (rows after that date ignored)\n" % a.asof)
    print("%-12s" % "ticker" + "".join("%9s" % k[:8] for k in cols))
    for m in sorted(out, key=lambda m: -m["ret_5d"]):
        print("%-12s" % m["ticker"] + "".join("%9s" % m.get(k) for k in cols))
    for s in skipped:
        print("skipped: " + s)
    print("\nWrote %d rows to %s. Next: trader-screener with your rules." % (len(out), a.out))
    return 0


# ---------------------------------------------------------------- plan

def load_orders(path):
    doc = read_json(path, "orders file (run trader-budget first)")
    orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
    if not isinstance(orders, list) or not orders:
        raise NseError("no orders in %s" % path)
    return doc, orders


def make_plan(orders, metrics, stop_sigma=1.0, target_sigma=2.0, gap_sigma=1.0, frozen_at=None, asof=None):
    m = {x["ticker"]: x for x in metrics}
    trades = []
    for o in orders:
        if str(o.get("side", "buy")).lower() != "buy":
            continue
        t = str(o["symbol"]).upper()
        if t not in m:
            raise NseError("no metrics for %s: run nse.py metrics with its history" % t)
        if o.get("qty") is None:
            raise NseError("%s has no whole-share qty (set \"market\": \"NSE\" for trader-budget)" % t)
        s = m[t]["daily_vol_pct"] / 100.0
        pc = m[t]["close"]
        trades.append({"ticker": t, "qty": int(float(o["qty"])), "prev_close": pc, "sigma_pct": round(s * 100, 2),
                       "gap_band": [round(pc * (1 - gap_sigma * s), 2), round(pc * (1 + gap_sigma * s), 2)],
                       "est_stop": round(pc * (1 - stop_sigma * s), 2),
                       "est_target": round(pc * (1 + target_sigma * s), 2)})
    if not trades:
        raise NseError("no buy orders to plan")
    return {"frozen_at": frozen_at or datetime.datetime.now(IST).replace(microsecond=0).isoformat(),
            "data_cutoff": asof or max(x.get("asof", "") for x in metrics),
            "rules": {"entry": "market buy at the 09:15 open",
                      "gap_filter": "skip if the open is more than %g sigma from the previous close" % gap_sigma,
                      "stop": "sell if price falls %g sigma below the entry" % stop_sigma,
                      "target": "sell if price rises %g sigma above the entry" % target_sigma,
                      "exit": "otherwise square off at the close",
                      "tie": "if the day touched both stop and target, the stop counts first"},
            "params": {"stop_sigma": stop_sigma, "target_sigma": target_sigma, "gap_sigma": gap_sigma},
            "trades": trades}


def cmd_plan(a):
    doc, orders = load_orders(a.orders)
    metrics = read_json(a.metrics, "metrics file (run nse.py metrics)")
    plan = make_plan(orders, metrics, a.stop_sigma, a.target_sigma, a.gap_sigma, a.at)
    write_json(a.out, plan)
    digest = sha256_file(a.out)
    with open(a.out + ".sha256", "w", encoding="utf-8") as fh:
        fh.write("%s  %s\n" % (digest, os.path.basename(a.out)))
    est = {t["ticker"]: t for t in plan["trades"]}
    for o in orders:
        t = est.get(str(o.get("symbol", "")).upper())
        if t:
            o["stop_loss"] = "%.2f" % t["est_stop"]
            o["target"] = "%.2f" % t["est_target"]
    if isinstance(doc, dict):
        doc["orders"] = orders
        write_json(a.orders, doc)
    else:
        write_json(a.orders, orders)
    print("Plan frozen at %s, data up to %s close." % (plan["frozen_at"], plan["data_cutoff"]))
    for k, v in plan["rules"].items():
        print("  %-10s %s" % (k, v))
    print("\n%-12s %5s %11s %7s %23s %11s %11s" % ("ticker", "qty", "prev close", "sigma", "gap band", "est stop",
                                                 "est target"))
    for t in plan["trades"]:
        print("%-12s %5d %11s %6.2f%% %23s %11s %11s" % (
            t["ticker"], t["qty"], money(t["prev_close"]), t["sigma_pct"],
            "%s-%s" % (money(t["gap_band"][0]), money(t["gap_band"][1])), money(t["est_stop"]),
            money(t["est_target"])))
    print("\nsha256 %s written to %s.sha256" % (digest, a.out))
    print("Added stop_loss and target to %s: run trader-risk next (max_risk_per_trade_pct)." % a.orders)
    return 0


# ---------------------------------------------------------------- charges

def rates(cfg=None):
    r = json.loads(json.dumps(CHARGES))
    for seg, over in ((cfg or {}).get("nse_charges") or {}).items():
        if isinstance(over, dict) and seg in r:
            r[seg].update(over)
        elif seg == "gst":
            r["gst"] = float(over)
    return r


def charges(segment, buy, sell, orders=2, brokerage_per_order=20.0, cfg=None):
    if segment not in SEGMENTS:
        raise NseError("segment must be one of %s" % ", ".join(SEGMENTS))
    R = rates(cfg)
    r = R[segment]
    turnover = buy + sell
    out = {"stt": r["stt_buy"] * buy + r["stt_sell"] * sell, "exchange": r["exchange"] * turnover,
           "sebi": r["sebi"] * turnover, "stamp": r["stamp_buy"] * buy,
           "brokerage": float(brokerage_per_order) * orders}
    out["gst"] = R["gst"] * (out["exchange"] + out["sebi"] + out["brokerage"])
    out = {k: round(v, 2) for k, v in out.items()}
    out["total"] = round(sum(out.values()), 2)
    out["segment"] = segment
    out["rates_as_of"] = R["as_of"]
    return out


def cmd_charges(a):
    cfg = read_json(a.config, "config", required=False) or {}
    b = a.brokerage if a.brokerage is not None else cfg.get("brokerage_per_order", 20)
    c = charges(a.segment, a.buy, a.sell, a.orders, b, cfg)
    print("%s charges on %s bought, %s sold, %d orders:" % (a.segment, money(a.buy), money(a.sell), a.orders))
    for k in ("stt", "exchange", "sebi", "stamp", "gst", "brokerage", "total"):
        print("  %-10s %s" % (k, money(c[k])))
    print("Rates: %s." % c["rates_as_of"])
    return 0


# ---------------------------------------------------------------- replay

def day_prices(doc):
    """{SYM: (open, high, low, close)} from a saved get_bulk_quote response or a plain map."""
    out = {}
    if isinstance(doc, dict) and "quotes" in doc:
        for q in doc["quotes"]:
            out[str(q["symbol"]).upper()] = (float(q["open"]), float(q["high"]), float(q["low"]), float(q["close"]))
        return out, (doc["quotes"][0].get("date") if doc["quotes"] else None)
    for k, q in (doc or {}).items():
        if isinstance(q, dict):
            out[k.upper()] = (float(q["open"]), float(q["high"]), float(q["low"]), float(q["close"]))
    return out, None


def replay(plan, day, segment="equity_intraday", brokerage_per_order=20.0, cfg=None):
    p = plan["params"]
    rows, buy, sell, n_orders = [], 0.0, 0.0, 0
    for t in plan["trades"]:
        k = t["ticker"]
        if k not in day:
            raise NseError("no OHLC for %s in the day file" % k)
        o, h, l, c = day[k]
        s = t["sigma_pct"] / 100.0
        lo, hi = t["gap_band"]
        if not lo <= o <= hi:
            rows.append({"ticker": k, "qty": t["qty"], "entry": o, "result": "skipped: open outside the gap band",
                         "pl": 0.0})
            continue
        stop = round(o * (1 - p["stop_sigma"] * s), 2)
        tgt = round(o * (1 + p["target_sigma"] * s), 2)
        if l <= stop:
            ex, why = stop, "stop hit"
        elif h >= tgt:
            ex, why = tgt, "target hit"
        else:
            ex, why = c, "squared off at the close"
        pl = (ex - o) * t["qty"]
        buy += o * t["qty"]
        sell += ex * t["qty"]
        n_orders += 2
        rows.append({"ticker": k, "qty": t["qty"], "entry": o, "stop": stop, "target": tgt, "exit": ex,
                     "result": why, "pl": round(pl, 2)})
    gross = round(sell - buy, 2)
    ch = charges(segment, buy, sell, n_orders, brokerage_per_order, cfg) if n_orders else {"total": 0.0}
    return {"rows": rows, "deployed": round(buy, 2), "gross": gross, "charges": ch,
            "net": round(gross - ch["total"], 2)}


def cmd_replay(a):
    sig = a.plan + ".sha256"
    if not os.path.exists(sig):
        raise NseError("no %s: a plan must be frozen with nse.py plan before it is replayed" % sig)
    with open(sig, encoding="utf-8") as fh:
        want = fh.read().split()[0]
    if sha256_file(a.plan) != want:
        raise NseError("%s changed after it was frozen (sha256 mismatch); refusing to replay" % a.plan)
    plan = read_json(a.plan, "plan")
    day, date = day_prices(read_json(a.day, "day OHLC file (save a get_bulk_quote response)"))
    cfg = read_json(a.config, "config", required=False) or {}
    b = a.brokerage if a.brokerage is not None else cfg.get("brokerage_per_order", 20)
    budget = float(a.budget or cfg.get("budget") or 0)
    res = replay(plan, day, a.segment, b, cfg)
    print("Replay of the plan frozen at %s (data to %s) against %s. Checksum OK.\n"
          % (plan["frozen_at"], plan["data_cutoff"], date or a.day))
    print("%-12s %4s %10s %10s %10s %10s  %-26s %10s" % ("ticker", "qty", "entry", "stop", "target", "exit",
                                                        "result", "P/L"))
    for r in res["rows"]:
        f = lambda k: money(r[k]) if k in r else "-"
        print("%-12s %4d %10s %10s %10s %10s  %-26s %10s" % (r["ticker"], r["qty"], money(r["entry"]), f("stop"),
                                                             f("target"), f("exit"), r["result"], signed(r["pl"])))
    print("\nDeployed %s, gross %s, charges %s (incl. brokerage %s), net %s"
          % (money(res["deployed"]), signed(res["gross"]), money(res["charges"]["total"]),
             money(res["charges"].get("brokerage", 0)), signed(res["net"])))
    if budget:
        print("Budget %s -> %s at the close" % (money(budget), money(budget + res["net"])))
    print("Daily OHLC cannot show the order of moves inside the day; the stop is assumed to come first.")
    print("A replay of one day is not evidence a strategy works. Not investment advice.")
    return 0


# ---------------------------------------------------------------- F&O

def bs_price(spot, strike, days, iv_pct, kind="CE", r=0.065):
    T = max(days, 1e-6) / 365.0
    s = iv_pct / 100.0
    d1 = (math.log(spot / strike) + (r + s * s / 2) * T) / (s * math.sqrt(T))
    d2 = d1 - s * math.sqrt(T)
    N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
    if kind == "CE":
        return spot * N(d1) - strike * math.exp(-r * T) * N(d2)
    return strike * math.exp(-r * T) * N(-d2) - spot * N(-d1)


def cmd_fno(a):
    cfg = read_json(a.config, "config", required=False) or {}
    budget = float(a.budget or cfg.get("budget") or 0)
    if budget <= 0:
        raise NseError("pass --budget or set budget in trader/config.json")
    cap_pct = float(cfg.get("max_position_pct", 25))
    print("Budget %s, one lot = %d units. Lot sizes change: confirm on nseindia.com.\n" % (money(budget), a.lot))
    if a.futures:
        if not a.price:
            raise NseError("--futures needs --price (the futures price)")
        value = a.price * a.lot
        margin = value * a.margin_pct / 100.0
        print("Futures: contract value %s, margin about %s at %g%% (your broker's SPAN+exposure is the real figure)."
              % (money(value), money(margin), a.margin_pct))
        print("A 1%% move is %s, %.1f%% of your budget." % (money(value * 0.01), value * 0.01 / budget * 100))
        ok = margin <= budget
    else:
        if a.price:
            prem, src = a.price, "given"
        elif a.spot and a.strike and a.days and a.iv:
            prem, src = bs_price(a.spot, a.strike, a.days, a.iv, a.type), "Black-Scholes estimate, not a market price"
        else:
            raise NseError("give --price, or --spot --strike --days --iv for an estimate")
        cost = prem * a.lot
        print("Option %s: premium %s (%s), one lot costs %s = %.1f%% of your budget."
              % (a.type, money(prem), src, money(cost), cost / budget * 100))
        if cost / budget * 100 > cap_pct:
            print("That is over your %g%% per-position cap: one lot is a single all-in bet." % cap_pct)
        print("A 30%% stop on the premium loses %s; expiry worthless loses %s." % (money(cost * 0.3), money(cost)))
        ok = cost <= budget
    print("\n%s" % ("Affordable." if ok else "NOT affordable with this budget."))
    print("SEBI's studies found about 9 in 10 individual F&O traders lost money. Not investment advice.")
    return 0 if ok else 1


# ---------------------------------------------------------------- main

def cmd_clock(a):
    hol = read_json(a.holidays, "holidays", required=False) or []
    hol = hol.get("holidays", hol) if isinstance(hol, dict) else hol
    now = None
    if a.now:
        now = datetime.datetime.fromisoformat(a.now)
        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)
    c = clock(now, hol)
    print("NSE %s IST (%s): %s." % (c["now_ist"], c["weekday"], c["state"]))
    print("Next open: %s." % c["next_open"])
    if not c["holidays_loaded"]:
        print("No holiday list loaded (trader/nse_holidays.json): confirm holidays on nseindia.com.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="NSE tools (trader-nse). No network, never places orders.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("clock", help="NSE session state in IST")
    p.add_argument("--now", help="ISO time; no offset means IST")
    p.add_argument("--holidays", default="trader/nse_holidays.json")
    p.set_defaults(fn=cmd_clock)

    p = sub.add_parser("metrics", help="indicators from saved daily OHLCV, no look-ahead")
    p.add_argument("history", help="folder of saved get_stock_history responses, one SYMBOL.json each")
    p.add_argument("--asof", required=True, help="last date allowed (YYYY-MM-DD); later rows are ignored")
    p.add_argument("--sectors", default="trader/nse/sectors.json", help='{"ITC": "FMCG", ...}')
    p.add_argument("--out", default="trader/metrics.json")
    p.set_defaults(fn=cmd_metrics)

    p = sub.add_parser("plan", help="freeze a pre-open trade plan with a checksum")
    p.add_argument("--orders", default="trader/orders.json")
    p.add_argument("--metrics", default="trader/metrics.json")
    p.add_argument("--stop-sigma", type=float, default=1.0)
    p.add_argument("--target-sigma", type=float, default=2.0)
    p.add_argument("--gap-sigma", type=float, default=1.0)
    p.add_argument("--at", help="frozen-at timestamp to record (default now, IST)")
    p.add_argument("--out", default="trader/plan.json")
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("replay", help="play a frozen plan against a day's official OHLC")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--day", required=True, help="saved get_bulk_quote response for the day")
    p.add_argument("--segment", default="equity_intraday", choices=SEGMENTS)
    p.add_argument("--brokerage", type=float, help="per order (default config brokerage_per_order or 20)")
    p.add_argument("--budget", type=float)
    p.add_argument("--config", default="trader/config.json")
    p.set_defaults(fn=cmd_replay)

    p = sub.add_parser("charges", help="Indian statutory charges and brokerage")
    p.add_argument("--segment", default="equity_intraday", choices=SEGMENTS)
    p.add_argument("--buy", type=float, required=True, help="buy turnover (premium turnover for options)")
    p.add_argument("--sell", type=float, required=True)
    p.add_argument("--orders", type=int, default=2)
    p.add_argument("--brokerage", type=float)
    p.add_argument("--config", default="trader/config.json")
    p.set_defaults(fn=cmd_charges)

    p = sub.add_parser("fno", help="can the budget hold one F&O lot?")
    p.add_argument("--budget", type=float)
    p.add_argument("--lot", type=int, required=True)
    p.add_argument("--futures", action="store_true")
    p.add_argument("--price", type=float, help="futures price or option premium")
    p.add_argument("--margin-pct", type=float, default=20.0)
    p.add_argument("--type", default="CE", choices=("CE", "PE"))
    p.add_argument("--spot", type=float)
    p.add_argument("--strike", type=float)
    p.add_argument("--days", type=float, help="calendar days to expiry")
    p.add_argument("--iv", type=float, help="implied volatility in %, e.g. India VIX")
    p.add_argument("--config", default="trader/config.json")
    p.set_defaults(fn=cmd_fno)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except NseError as e:
        print("nse.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
