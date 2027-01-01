"""Tests for optimizer.py and POST /optimize, on made-up price histories.

Run: python -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolation  # noqa: E402,F401
sys.path.insert(0, str(ROOT))

import optimizer  # noqa: E402
import portfolio_analytics  # noqa: E402
import portfolio_metrics  # noqa: E402
import portfolio_service  # noqa: E402
from api.index import app  # noqa: E402
from portfolio_metrics import Quote  # noqa: E402
from test_api import clean_env  # noqa: E402

# ticker -> (yearly return, yearly volatility, currency)
ASSETS = {
    "BOND.TO": (0.03, 0.05, "CAD"), "BANK.TO": (0.08, 0.17, "CAD"),
    "TECH": (0.15, 0.30, "USD"), "WORLD.TO": (0.07, 0.14, "CAD"), "NEW.TO": (0.10, 0.20, "CAD"),
}
VALUE = {"BOND.TO": 1000, "BANK.TO": 3000, "TECH": 4000, "WORLD.TO": 2000}


def make_history(symbols=None, days=1300, late=None, seed=1):
    """Daily closes sharing one market factor; `late` maps a ticker to how many days of prices it has."""
    rng = np.random.default_rng(seed)
    index = pd.bdate_range(end="2026-10-20", periods=days)
    market = rng.standard_normal(days)
    close = {}
    for t, (mean, vol, _) in ASSETS.items():
        noise = 0.6 * market + 0.8 * rng.standard_normal(days)
        prices = 100 * np.exp(np.cumsum(mean / 252 + vol / np.sqrt(252) * noise))
        close[t] = pd.Series(prices, index=index)
        if late and t in late:
            close[t].iloc[: days - late[t]] = np.nan
    close["USDCAD=X"] = pd.Series(1.4, index=index)
    close["CADUSD=X"] = pd.Series(1 / 1.4, index=index)
    return pd.concat({"Close": pd.DataFrame(close), "Dividends": pd.DataFrame(0.0, index=index, columns=list(close))}, axis=1)


def figures(extra=(), accounts=None):
    rows = [{"Ticker": t, "Account": (accounts or {}).get(t, "TFSA"), "Currency": ASSETS[t][2], "Value": float(v)} for t, v in {**VALUE, **dict(extra)}.items() if t in ASSETS]
    rows += [{"Ticker": t, "Account": "RRSP", "Currency": "CAD", "Value": float(v)} for t, v in dict(extra).items() if t not in ASSETS]
    positions = pd.DataFrame(rows)
    return SimpleNamespace(positions=positions, by_ticker=lambda: positions, base="CAD", balance_tickers=[t for t, _ in extra if t not in ASSETS])


class SolverTest(unittest.TestCase):
    def test_two_assets_match_the_formula(self):
        cov = np.array([[0.04, 0.006], [0.006, 0.01]])
        w = optimizer.solve(cov, np.zeros(2), 0.0, 1.0, np.array([0.5, 0.5]))
        expected = (0.01 - 0.006) / (0.04 + 0.01 - 2 * 0.006)
        self.assertAlmostEqual(w[0], expected, places=10)

    def test_meets_the_optimality_conditions(self):
        """On random problems of many sizes: allowed weights, and no swap between two holdings helps."""
        rng = np.random.default_rng(7)
        for trial in range(150):
            n = int(rng.integers(2, 40))
            factors = rng.standard_normal((n + 5 if trial % 3 else max(n // 2, 1), n)) * rng.uniform(0.02, 0.4, n)
            cov = factors.T @ factors / len(factors) + np.eye(n) * 1e-9
            mean = rng.normal(0.06, 0.05, n)
            cap = float(rng.choice([1.0, 1 / n, rng.uniform(1 / n, 1)]))
            tilt = float(10 ** rng.uniform(-4, 2)) if trial % 5 else 0.0
            w = optimizer.solve(cov, mean, tilt, cap, np.full(n, 1 / n))
            self.assertAlmostEqual(w.sum(), 1, places=9)
            self.assertTrue((w >= 0).all() and (w <= cap + 1e-9).all())
            slope = cov @ w - tilt * mean
            # Moving weight from i to j gains slope[i] - slope[j]; i must hold some and j have room.
            give, take = slope[w > 1e-9], slope[w < cap - 1e-9]
            if len(give) and len(take):
                self.assertLess(give.max() - take.min(), 1e-6 * (np.diag(cov).mean() + tilt * np.abs(mean).max()), f"trial {trial}")


class OptimizeTest(unittest.TestCase):
    def setUp(self):
        self.history = make_history()

    def test_goals(self):
        risk, sharpe = (optimizer.optimize(figures(), self.history, goal, cap=60) for goal in ("risk", "sharpe"))
        self.assertLess(risk.suggested.volatility, risk.current.volatility)
        self.assertLessEqual(risk.suggested.volatility, sharpe.suggested.volatility + 1e-9)
        self.assertGreater(sharpe.suggested.sharpe, sharpe.current.sharpe)
        self.assertGreaterEqual(sharpe.suggested.sharpe, risk.suggested.sharpe)
        for o in (risk, sharpe):
            self.assertAlmostEqual(o.rows["Suggested %"].sum(), 100)
            self.assertAlmostEqual(o.rows["Suggested risk %"].sum(), 100)
            self.assertAlmostEqual(o.rows["Change"].sum(), 0)
            self.assertLessEqual(o.rows["Suggested %"].max(), 60 + 1e-6)
            self.assertAlmostEqual(sum(o.targets.values()), 100)

    def test_best_sharpe_beats_every_random_mix(self):
        o = optimizer.optimize(figures(), self.history, "sharpe", cap=50, rate=2)
        returns, _, _ = optimizer._daily_returns(figures().positions, figures(), self.history, "3Y")
        m = optimizer.estimate(returns)
        mixes = np.random.default_rng(3).dirichlet(np.ones(4) * 0.7, 20000)
        mixes = mixes[mixes.max(axis=1) <= 0.5]
        best = max(optimizer.describe(m, w, 0.02).sharpe for w in mixes)
        self.assertGreaterEqual(o.suggested.sharpe, best)
        self.assertLess(o.suggested.sharpe - best, 0.02)

    def test_target_return(self):
        low, high = optimizer.optimize(figures(), self.history, "risk", cap=60).return_range
        aim = (low + high) / 2
        o = optimizer.optimize(figures(), self.history, "target", cap=60, target=aim)
        self.assertAlmostEqual(o.suggested.expected, aim, places=4)
        top = optimizer.optimize(figures(), self.history, "target", cap=60, target=high)
        self.assertAlmostEqual(top.suggested.expected, high, places=6)
        beyond = optimizer.optimize(figures(), self.history, "target", cap=60, target=high + 1)
        self.assertIsNone(beyond.suggested)
        self.assertEqual(beyond.targets, {})

    def test_no_mix_beats_a_high_risk_free_rate(self):
        self.assertIsNone(optimizer.optimize(figures(), self.history, "sharpe", rate=45).suggested)

    def test_a_cap_too_low_to_fit_is_raised(self):
        o = optimizer.optimize(figures(), self.history, "risk", cap=10)
        self.assertTrue(o.cap_raised)
        self.assertAlmostEqual(o.cap, 25)
        np.testing.assert_allclose(o.rows["Suggested %"], 25, atol=1e-6)

    def test_holdings_it_cannot_judge_keep_their_weight(self):
        history = make_history(late={"NEW.TO": 60})
        o = optimizer.optimize(figures([("NEW.TO", 1000), ("Managed", 9000)]), history, "risk", cap=60)
        self.assertEqual(set(o.kept), {"NEW.TO", "Managed"})
        self.assertAlmostEqual(o.share, 50)
        self.assertEqual((o.targets["NEW.TO"], o.targets["Managed"]), (5, 45))
        self.assertAlmostEqual(sum(o.targets.values()), 100)
        self.assertEqual(o.shortened_by, {})

    def test_a_later_listing_shortens_the_period(self):
        o = optimizer.optimize(figures([("NEW.TO", 1000)]), make_history(late={"NEW.TO": 300}), "risk")
        self.assertEqual(list(o.shortened_by), ["NEW.TO"])
        self.assertGreater(o.start, pd.Timestamp("2025-08-01"))

    def test_a_halted_holding_is_not_mistaken_for_a_safe_one(self):
        history = self.history.copy()
        history.loc[history.index[-40]:, ("Close", "TECH")] = np.nan
        o = optimizer.optimize(figures(), history, "risk")
        self.assertEqual(o.kept, {"TECH": "no recent prices"})

    def test_weekend_prices_are_ignored(self):
        weekend = pd.date_range("2022-01-01", "2026-10-20")
        extra = self.history.reindex(weekend)
        extra[("Close", "TECH")] = extra[("Close", "TECH")].ffill()
        a = optimizer.optimize(figures(), extra, "risk", period="1Y").current.volatility
        b = optimizer.optimize(figures(), self.history, "risk", period="1Y").current.volatility
        self.assertAlmostEqual(a, b, places=6)

    def test_one_account(self):
        o = optimizer.optimize(figures(accounts={"BANK.TO": "RRSP", "TECH": "RRSP"}), self.history, "risk", scope="RRSP")
        self.assertEqual(set(o.rows["Ticker"]), {"BANK.TO", "TECH"})

    def test_needs_two_holdings(self):
        with self.assertRaisesRegex(ValueError, "at least two holdings"):
            optimizer.optimize(figures(accounts={"TECH": "RRSP"}), self.history, scope="RRSP")


class OptimizeApiTest(unittest.TestCase):
    HOLDINGS = [{"ticker": t, "shares": v / 100, "avgBuyPrice": 50, "account": "TFSA"} for t, v in VALUE.items()]

    def setUp(self):
        quotes = {t: Quote(price=100.0, previous_close=99.0, currency=c, name=t, quote_type="EQUITY") for t, (_, _, c) in ASSETS.items()}
        for p in [
            clean_env(),
            mock.patch.object(portfolio_metrics, "fetch_quotes", side_effect=lambda ts: {t: quotes.get(t) for t in ts}),
            mock.patch.object(portfolio_metrics, "fetch_fx", side_effect=lambda cs, b: {c: 1.4 if c == "USD" else 1.0 for c in cs}),
            mock.patch.object(portfolio_analytics, "fetch_history", side_effect=make_history),
        ]:
            p.start()
            self.addCleanup(p.stop)
        portfolio_service.clear_caches()
        self.addCleanup(portfolio_service.clear_caches)
        self.client = TestClient(app)

    def post(self, path="optimize", **body):
        return self.client.post(f"/api/py/{path}", json={"holdings": self.HOLDINGS, **body})

    def test_suggestion_feeds_the_rebalancer(self):
        managed = {"ticker": "Managed Fund", "balance": 5000, "currency": "CAD", "account": "RRSP"}
        r = self.post(holdings=[*self.HOLDINGS, managed], goal="risk", maxWeight=50)
        self.assertEqual(r.status_code, 200, r.text)
        o = r.json()
        self.assertEqual(o["kept"], [{"ticker": "Managed Fund", "reason": "balance only, holdings unknown"}])
        self.assertEqual(set(o["rows"][0]), {"ticker", "currentPct", "suggestedPct", "change", "expectedPct", "volatilityPct", "currentRiskPct", "suggestedRiskPct"})
        plan = self.post("rebalance", holdings=[*self.HOLDINGS, managed], targets=o["targets"]).json()["plan"]
        self.assertIsNone(plan["targetsScaledFrom"])
        self.assertNotIn("Managed Fund", [t["ticker"] for t in plan["trades"]])
        after = {g["group"]: g["afterPct"] for g in plan["groups"]}
        for ticker, target in o["targets"].items():
            self.assertAlmostEqual(after[ticker], target, delta=0.06)

    def test_bad_requests(self):
        self.assertEqual(self.post(goal="target").status_code, 422)
        self.assertEqual(self.post(maxWeight=0).status_code, 422)
        self.assertEqual(self.post(period="1M").status_code, 422)
        self.assertEqual(self.post(scope="RRSP").status_code, 422)
        r = self.post(holdings=self.HOLDINGS[:1])
        self.assertEqual(r.status_code, 422)
        self.assertIn("at least two holdings", r.json()["detail"])


if __name__ == "__main__":
    unittest.main()
