"""NSE support: trader-nse tools and the NSE mode of risk, budget, broker, tax and rebalance.

The fixtures are the real 26 Nov 2026 test: closes to 25 Nov and the 26 Nov
official OHLC for TATACONSUM, ITC, HDFCBANK and AXISBANK from the NSE MCP.
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

from _load import FIX, load

nse = load("trader-nse", "nse")
risk = load("trader-risk", "check")
budget = load("trader-budget", "size")
broker = load("trader-broker", "ticket")
tax = load("trader-tax", "lots")
rebal = load("trader-rebalance", "rebalance")

NFIX = os.path.join(FIX, "trader-nse")
NSE_CFG = {"market": "NSE", "budget": 10000, "cash_buffer_pct": 10, "max_position_pct": 25,
           "max_order_usd": 2500, "min_order_usd": 100, "max_orders_per_day": 10, "product": "MIS",
           "paper": True}
PRICES = {"TATACONSUM": 1185.8, "ITC": 309.25, "HDFCBANK": 846.2, "AXISBANK": 1418.1}
WEIGHTS = [{"ticker": t, "weight": 25.0} for t in PRICES]


def rj(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def quiet(fn, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        code = fn(*a)
    return code, buf.getvalue()


def buy(sym, qty, **kw):
    o = {"symbol": sym, "side": "buy", "qty": str(qty), "type": "market", "time_in_force": "day",
         "exchange": "NSE", "product": "MIS"}
    o.update(kw)
    return o


class RiskNse(unittest.TestCase):
    def run_check(self, orders, cfg=None, prices=None):
        c = dict(NSE_CFG)
        c.update(cfg or {})
        return risk.check(orders, c, None, prices or {"M&M": 2000, "BAJAJ-AUTO": 2400, "ITC": 309.25,
                                                       "HDFCBANK": 846.2}, None, "2026-11-26")

    def test_nse_symbols_pass_and_amounts_are_rupees(self):
        res = self.run_check([buy("M&M", 0 + 1), buy("ITC", 7)])
        self.assertEqual(res["block"], 0, res)
        self.assertEqual(res["market"], "NSE")
        self.assertIn("₹", risk.report(res))
        self.assertNotIn("$", risk.report(res))

    def test_us_mode_still_blocks_long_nse_names(self):
        c = dict(NSE_CFG)
        c["market"] = "US"
        res = risk.check([buy("TATACONSUM", 1)], c, None, {"TATACONSUM": 1185.8}, None, "2026-11-26")
        self.assertIn("US stock", " ".join(res["results"][0]["reasons"]))

    def test_notional_and_fractional_are_blocked(self):
        o = {"symbol": "ITC", "side": "buy", "notional": "1000", "type": "market", "time_in_force": "day"}
        res = self.run_check([o, buy("HDFCBANK", "1.5")])
        self.assertIn("no fractional shares", " ".join(res["results"][0]["reasons"]))
        self.assertIn("whole shares", " ".join(res["results"][1]["reasons"]))

    def test_fno_contracts_blocked_unless_allowed(self):
        for sym in ("NIFTY26DEC26100CE", "NIFTY26D0126100CE", "BANKNIFTY26DEC50000PE", "HDFCBANK26DECFUT"):
            res = self.run_check([buy(sym, 65)], prices={sym: 100})
            self.assertEqual(res["block"], 1, sym)
            self.assertRegex(" ".join(res["results"][0]["reasons"]), "option contract|futures contract", sym)
        res = self.run_check([buy("NIFTY26DEC26100CE", 1)], {"allow_options": True}, {"NIFTY26DEC26100CE": 100})
        self.assertEqual(res["block"], 0, res)
        self.assertIn("lose 100%", " ".join(res["results"][0]["warnings"]))

    def test_risk_per_trade(self):
        cfg = {"max_risk_per_trade_pct": 1.5}  # 1.5% of 10,000 = 150
        ok = self.run_check([buy("ITC", 7, stop_loss="305.04")], cfg)  # 7 * 4.21 = 29.47
        self.assertEqual(ok["block"], 0, ok)
        bad = self.run_check([buy("HDFCBANK", 2, stop_loss="760")], cfg)  # 2 * 86.2 = 172.4
        self.assertIn("trade risk", " ".join(bad["results"][0]["reasons"]))
        above = self.run_check([buy("ITC", 7, stop_loss="320")], cfg)
        self.assertIn("not below the price", " ".join(above["results"][0]["reasons"]))
        nostop = self.run_check([buy("ITC", 7)], cfg)
        self.assertIn("no stop_loss", " ".join(nostop["results"][0]["warnings"]))

    def test_fingerprint_matches_broker_with_nse_fields(self):
        o = buy("ITC", 8, stop_loss="305.04", target="317.71")
        self.assertEqual(risk.fingerprint(o), broker.fingerprint(o))
        o2 = dict(o, stop_loss="300")
        self.assertNotEqual(risk.fingerprint(o), risk.fingerprint(o2))


class BudgetNse(unittest.TestCase):
    def test_reproduces_the_26_nov_sizing(self):
        rows = budget.parse_weights({"weights": WEIGHTS})
        res = budget.size(rows, NSE_CFG, prices=PRICES)
        shares = {p["ticker"]: p["shares"] for p in res["positions"]}
        self.assertEqual(shares, {"TATACONSUM": 2, "ITC": 8, "HDFCBANK": 2, "AXISBANK": 1})
        self.assertAlmostEqual(res["invested"], 7956.10, places=2)
        self.assertTrue(res["whole_shares"])
        orders = budget.orders_from(res)
        self.assertEqual({o["exchange"] for o in orders}, {"NSE"})
        self.assertEqual({o["product"] for o in orders}, {"MIS"})
        self.assertTrue(all("qty" in o and "notional" not in o for o in orders))
        text = budget.report(res, orders)
        self.assertIn("₹7,956.10", text)
        self.assertIn("rupees", text)

    def test_nse_needs_prices(self):
        rows = budget.parse_weights({"weights": WEIGHTS})
        with self.assertRaises(budget.SizeError):
            budget.size(rows, NSE_CFG, prices={})

    def test_us_default_unchanged(self):
        rows = budget.parse_weights({"weights": [{"ticker": "AAPL", "weight": 100}]})
        res = budget.size(rows, {"budget": 1000, "max_position_pct": 100})
        o = budget.orders_from(res)[0]
        self.assertNotIn("exchange", o)
        self.assertIn("notional", o)
        self.assertIn("$", budget.report(res, [o]))


class BrokerKite(unittest.TestCase):
    def test_kite_shape(self):
        k = broker.kite_input(buy("ITC", 8))
        self.assertEqual(k, {"variety": "regular", "exchange": "NSE", "tradingsymbol": "ITC",
                             "transaction_type": "BUY", "quantity": 8, "product": "MIS",
                             "order_type": "MARKET", "validity": "DAY"})
        k = broker.kite_input(dict(buy("ITC", 8), type="limit", limit_price="305.5"))
        self.assertEqual((k["order_type"], k["price"]), ("LIMIT", 305.5))

    def test_kite_refuses_notional(self):
        with self.assertRaises(broker.TicketError):
            broker.kite_input({"symbol": "ITC", "side": "buy", "notional": "1000", "exchange": "NSE"})

    def test_render_names_kite_and_rupees(self):
        text, ready = broker.render(buy("ITC", 8, stop_loss="305.04"), 1, 1, {"market": "NSE", "paper": True},
                                    None, {"orders": []}, "2026-11-26")
        self.assertIn("Zerodha Kite", text)
        self.assertIn("place_order", text)
        self.assertIn("₹305.04", text)
        self.assertFalse(ready)  # no risk verdict yet


class TaxIndia(unittest.TestCase):
    def tearDown(self):
        tax.MODE["country"] = "US"

    def test_no_wash_sale_in_india(self):
        tax.MODE["country"] = "IN"
        pf = {"cash": 0, "positions": [{"ticker": "ITC", "lots": [{"id": "ITC-1", "date": "2026-11-20",
                                                                   "shares": 10, "cost": 3100}]}]}
        self.assertEqual(tax.wash_check("ITC", tax.day("2026-11-26"), [], pf, [], {}), [])
        self.assertEqual(tax.money(-12.5), "-₹12.50")

    def test_financial_year_and_estimate(self):
        self.assertEqual(tuple(d.isoformat() for d in tax.fy_bounds(tax.day("2026-11-26"))),
                         ("2026-04-01", "2027-03-31"))
        self.assertEqual(tuple(d.isoformat() for d in tax.fy_bounds(tax.day("2027-02-01"))),
                         ("2026-04-01", "2027-03-31"))
        e = tax.india_estimate(10000, 200000)  # 20% of 10k + 12.5% of 75k, plus 4% cess
        self.assertAlmostEqual(e["tax"], (2000 + 9375) * 1.04, places=2)
        e = tax.india_estimate(-50000, 100000)  # short loss offsets long gain, all under the exemption
        self.assertEqual((e["tax"], e["long_after_setoff"]), (0.0, 50000.0))
        e = tax.india_estimate(20000, -30000)  # long loss cannot offset short gain
        self.assertAlmostEqual(e["tax"], 4000 * 1.04, places=2)
        self.assertEqual(e["carry_forward_loss"], 30000.0)


class RebalanceNse(unittest.TestCase):
    def test_whole_shares_and_exchange(self):
        cfg = dict(NSE_CFG, fractional=True, rebalance_band_pct=5)
        pf = {"cash": 5000, "positions": [{"ticker": "ITC", "shares": 10}]}
        targets = {"weights": [{"ticker": "ITC", "weight": 50}, {"ticker": "HDFCBANK", "weight": 50}]}
        res = rebal.plan(pf, {"ITC": 309.25, "HDFCBANK": 846.2}, rebal.parse_targets(targets), cfg)
        self.assertTrue(res["orders"])
        self.assertIn("\u20b9", rebal.report(res))
        for o in res["orders"]:
            self.assertEqual(o["exchange"], "NSE")
            self.assertIn("qty", o)
            self.assertEqual(float(o["qty"]), int(float(o["qty"])))


class NseTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = os.getcwd()
        os.chdir(self.tmp)
        os.makedirs("trader")
        shutil.copytree(os.path.join(NFIX, "history"), "trader/nse/history")
        shutil.copy(os.path.join(NFIX, "sectors.json"), "trader/nse/sectors.json")
        shutil.copy(os.path.join(NFIX, "day-2026-11-26.json"), "trader/nse/day.json")
        with open("trader/config.json", "w") as fh:
            json.dump(dict(NSE_CFG, brokerage_per_order=0), fh)

    def tearDown(self):
        os.chdir(self.old)
        shutil.rmtree(self.tmp)

    def pipeline(self):
        code, _ = quiet(nse.main, ["metrics", "trader/nse/history", "--asof", "2026-11-25"])
        self.assertEqual(code, 0)
        rows = budget.parse_weights({"weights": WEIGHTS})
        res = budget.size(rows, NSE_CFG, prices=PRICES)
        budget.write_orders("trader/orders.json", budget.orders_from(res), res, NSE_CFG)
        code, out = quiet(nse.main, ["plan", "--at", "2026-11-26T09:00:00+05:30"])
        self.assertEqual(code, 0, out)

    def test_metrics_ignore_rows_after_asof(self):
        quiet(nse.main, ["metrics", "trader/nse/history", "--asof", "2026-11-25"])
        m = {x["ticker"]: x for x in rj("trader/metrics.json")}
        self.assertEqual(m["ITC"]["asof"], "2026-11-25")
        self.assertEqual(m["ITC"]["close"], 309.25)
        self.assertEqual(m["TATACONSUM"]["daily_vol_pct"], 2.08)
        self.assertEqual(m["ITC"]["daily_vol_pct"], 1.36)
        self.assertEqual(m["ITC"]["sector"], "FMCG")
        self.assertEqual(m["TATACONSUM"]["ret_5d"], 6.6)

    def test_plan_adds_stops_and_replay_matches_the_day(self):
        self.pipeline()
        orders = rj("trader/orders.json")["orders"]
        itc = [o for o in orders if o["symbol"] == "ITC"][0]
        self.assertEqual((itc["stop_loss"], itc["target"]), ("305.04", "317.66"))
        plan = rj("trader/plan.json")
        day, _ = nse.day_prices(rj("trader/nse/day.json"))
        res = nse.replay(plan, day, brokerage_per_order=0)
        pl = {r["ticker"]: (r["result"], r["pl"]) for r in res["rows"]}
        self.assertEqual(pl["TATACONSUM"], ("squared off at the close", -30.0))
        self.assertEqual(pl["ITC"], ("squared off at the close", -18.4))
        self.assertEqual(pl["HDFCBANK"], ("squared off at the close", 25.8))
        self.assertEqual(pl["AXISBANK"], ("stop hit", -28.47))
        self.assertAlmostEqual(res["gross"], -51.07, places=2)
        self.assertAlmostEqual(res["charges"]["total"], 2.80, places=1)
        code, out = quiet(nse.main, ["replay", "--day", "trader/nse/day.json", "--brokerage", "20"])
        self.assertEqual(code, 0)
        self.assertIn("Checksum OK", out)

    def test_replay_refuses_an_edited_plan(self):
        self.pipeline()
        plan = rj("trader/plan.json")
        plan["params"]["stop_sigma"] = 9
        with open("trader/plan.json", "w") as fh:
            json.dump(plan, fh)
        code, _ = quiet(nse.main, ["replay", "--day", "trader/nse/day.json"])
        self.assertEqual(code, 1)

    def test_risk_check_on_planned_orders(self):
        self.pipeline()
        doc = rj("trader/orders.json")
        res = risk.check(doc["orders"], dict(NSE_CFG, max_risk_per_trade_pct=1.5), None, PRICES, None,
                         "2026-11-26")
        self.assertEqual(res["block"], 0, res)


class NseMath(unittest.TestCase):
    def test_intraday_charges(self):
        c = nse.charges("equity_intraday", 7975.60, 7924.53, orders=8, brokerage_per_order=0)
        self.assertAlmostEqual(c["stt"], 1.98, places=2)
        self.assertAlmostEqual(c["total"], 2.80, places=1)
        c = nse.charges("equity_intraday", 7975.60, 7924.53, orders=8, brokerage_per_order=20)
        self.assertAlmostEqual(c["brokerage"], 160.0)
        self.assertGreater(c["gst"], 28.8)

    def test_charges_override_from_config(self):
        c = nse.charges("options", 1000, 1000, orders=0, brokerage_per_order=0,
                        cfg={"nse_charges": {"options": {"stt_sell": 0.0015}}})
        self.assertAlmostEqual(c["stt"], 1.5)

    def test_black_scholes_and_fno(self):
        p = nse.bs_price(25873.2, 26100, (5 * 24 + 6.25) / 24, 17.67)
        self.assertAlmostEqual(p, 133.3, delta=0.5)
        self.assertGreater(nse.bs_price(100, 100, 30, 20, "PE"), 0)
        code, out = quiet(nse.main, ["fno", "--budget", "10000", "--lot", "65", "--price", "243.3"])
        self.assertEqual(code, 1)
        self.assertIn("NOT affordable", out)
        code, out = quiet(nse.main, ["fno", "--budget", "10000", "--lot", "65", "--price", "133.3"])
        self.assertEqual(code, 0)
        code, out = quiet(nse.main, ["fno", "--budget", "10000", "--lot", "1100", "--futures", "--price", "862"])
        self.assertEqual(code, 1)

    def test_clock(self):
        import datetime
        at = lambda s: datetime.datetime.fromisoformat(s).replace(tzinfo=nse.IST)
        self.assertIn("OPEN", nse.clock(at("2026-11-26T10:00"))["state"])
        self.assertIn("pre-open", nse.clock(at("2026-11-26T09:05"))["state"])
        self.assertIn("closed for the day", nse.clock(at("2026-11-26T16:00"))["state"])
        c = nse.clock(at("2026-11-28T10:00"))
        self.assertIn("weekend", c["state"])
        self.assertEqual(c["next_open"], "2026-11-30 09:15 IST")
        c = nse.clock(at("2026-11-27T08:00"), [{"date": "2026-11-27", "name": "test holiday"}])
        self.assertIn("test holiday", c["state"])


if __name__ == "__main__":
    unittest.main()
