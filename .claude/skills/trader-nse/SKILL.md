---
name: trader-nse
description: >-
  NSE India desk. Trades Indian stocks in rupees with official NSE data from
  the NSE MCP connectors (nse-bhavcopy for daily OHLCV, indices and market
  mood; cm-market for live quotes): reads the market before the open, builds
  indicators with a strict no-look-ahead cutoff, screens and sizes in whole
  shares, freezes a pre-open plan with stop-loss and target and a checksum,
  replays it against the day's official prices with Indian charges (STT,
  exchange, SEBI, stamp, GST, brokerage), and checks whether a budget can
  even hold one F&O lot. Use when the user says NSE, Nifty, Sensex, INR,
  rupees, intraday, F&O, futures, options, CE/PE, "Indian stocks", names an
  NSE symbol (RELIANCE, HDFCBANK, ITC), or asks to "trade today", "backtest
  today", "what would my P/L be" for Indian markets.
argument-hint: "[budget in rupees] [today | YYYY-MM-DD] [intraday | delivery | fno]"
---

# trader-nse

The rest of the pack was built for US markets (SEC filings, Alpaca, dollars).
This skill is the Indian desk: it uses the same discipline (proposals only,
risk check, your yes for every order) with NSE data, rupees, whole shares and
Indian costs. The script does arithmetic only; the data comes from the NSE MCP
connectors, which Claude calls and saves as JSON.

```bash
python3 "${CLAUDE_SKILL_DIR}/nse.py" --help
```

## Set up once

`trader/config.json` (start from `trader-budget/config.example.json`):

```json
{"market": "NSE", "budget": 10000, "cash_buffer_pct": 10, "max_position_pct": 25,
 "max_order_usd": 2500, "min_order_usd": 100, "max_risk_per_trade_pct": 1.5,
 "product": "MIS", "broker": "none", "paper": true, "brokerage_per_order": 20,
 "allow_options": false, "allow_futures": false}
```

- `"market": "NSE"` switches trader-budget, trader-risk and trader-broker to
  rupees, NSE symbols and whole-share quantities (the `_usd` key names stay
  for compatibility; with NSE they are rupees).
- `product`: `MIS` intraday (squared off the same day) or `CNC` delivery.
- `max_risk_per_trade_pct`: the most one trade may lose if its stop is hit.
- Keep `paper` true. Indian brokers: see trader-broker (Zerodha Kite).

## The data (official NSE, via MCP)

| need | tool |
| --- | --- |
| market picture for a date | `nse-bhavcopy get_market_mood`, `get_index_movers` (1D / 1W), `get_index_history` |
| daily OHLCV per stock | `nse-bhavcopy get_stock_history` (months 1-3, `endDate`) |
| one day for many stocks | `nse-bhavcopy get_bulk_quote` |
| splits and bonuses | `nse-bhavcopy get_corporate_actions` (check before trusting a big gap) |
| live quote in market hours | `cm-market cm_get_stock_quote`, `cm_get_index_quote` |
| freshness | `cm-market cm_get_data_status` |

Save each `get_stock_history` response as `trader/nse/history/SYMBOL.json`
and each day's `get_bulk_quote` as `trader/nse/day-YYYY-MM-DD.json`. Optional:
`trader/nse/sectors.json` (`{"ITC": "FMCG"}`) and `trader/nse_holidays.json`
(dates from nseindia.com; never guess a holiday).

## The workflow

1. **Clock.** `nse.py clock`. Pre-open 09:00, open 09:15, close 15:30 IST.
2. **Market picture**, as of the last close: mood, breadth, India VIX and its
   percentile, leading and lagging sectors over a week.
3. **Indicators, no look-ahead.** `nse.py metrics trader/nse/history --asof
   <last close date>`. Rows after `--asof` are ignored, so a test of "today"
   cannot peek at today.
4. **Screen.** trader-screener with `trader/rules.json`, for example: above
   the 20-day average, 5-day trend over 20-day, up yesterday, within 3% of
   the high, volume at least average, weak sectors excluded; rank by 5-day
   return and volume. Say which rule each stock failed.
5. **Size.** trader-budget with `"market": "NSE"`: whole shares, cash buffer,
   per-stock cap. Say how much is left idle and why (₹10,000 buys one share of
   a ₹2,000 stock).
6. **Freeze the plan.** `nse.py plan`: entry at the open, gap filter, stop at
   1 sigma, target at 2 sigma, exit at the close. It writes `trader/plan.json`
   and `plan.json.sha256` and adds `stop_loss` and `target` to the orders.
7. **Risk.** trader-risk: every limit, plus the rupees at risk per trade.
8. **Live:** trader-broker shows each order (Kite `place_order` shape) and
   waits for your yes. **Test:** after the close, `nse.py replay --day
   trader/nse/day-YYYY-MM-DD.json` plays the frozen plan against the official
   OHLC with charges, and refuses if the plan was edited after freezing.

## F&O

`nse.py fno` before anything else. SEBI's minimum stock-derivative contract
is about ₹15 lakh, so one stock futures lot needs lakhs of margin and one
stock option lot usually costs more than a small budget. With ₹10,000 the only
reachable contract is usually an out-of-the-money index option, and one lot is
a single all-in bet. No connector here gives option prices, lot sizes or
margins: say so, label any Black-Scholes number as an estimate, and confirm
lot size and expiry on nseindia.com. Keep `allow_options` / `allow_futures`
false unless the user turns them on knowing this.

## Example: 26 Nov 2026, ₹10,000, decided at 09:00 with data to 25 Nov

Nifty 50 +13.5% in a month, +1.85% on 25 Nov, India VIX 17.67 (80th
percentile). Screener passed TATACONSUM, ITC, HDFCBANK, AXISBANK (and
ICICIBANK). Sized 2 / 8 / 2 / 1 shares, ₹7,956 deployed. Replay: TATACONSUM
-₹30.00, ITC -₹18.40, HDFCBANK +₹25.80, AXISBANK stopped -₹28.47; net about
-₹54 before brokerage, about -₹214 after ₹20 an order. One day proves nothing.

## Rules

- Every price comes from an NSE connector response with its date. Outside
  09:15-15:30 IST a quote is the last close, not live: say so.
- Never use data dated after the decision time in a test. Freeze, then reveal.
- Report charges and brokerage; small accounts are eaten by them.
- No projections, no "this will go up". Screens describe the past.
- Check corporate actions before reading a large gap as a crash.

## What it never does

Never places, approves or schedules an order; never turns on options,
futures, margin or shorting; never invents lot sizes, holidays or prices.

## Safety

- Education and tooling, not financial advice; not a SEBI-registered adviser.
- Paper trading by default (`"paper": true`).
- Nothing places an order except trader-broker, and only after trader-risk
  passes that exact order today AND the user types an explicit yes for that
  one order in the chat AND the broker connector's order tool is set to
  "Needs approval" so Claude's Allow once / Deny card appears too.
- No options, futures, margin or shorting unless the config allows it and the
  user confirms.
