"""Portfolio optimizer: the mix of today's holdings that best balances risk and return.

Long-only mean-variance optimization with a cap on each holding. Risk comes
from daily returns in the base currency. Past average returns are a poor guide
to future ones, so each holding's expected return is pulled halfway toward the
average of them all. Informational only: the result is a set of target weights
for the rebalancing calculator, and nothing here places orders.

Holdings that can't be judged from prices (balance-only accounts, recent
listings, tickers without history) keep their current weight, and the rest are
optimized within the share of the portfolio they already take up.
"""
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

import portfolio_analytics
import rebalance

PERIODS = ("1Y", "3Y", "5Y")
GOALS = {"risk": "Lowest risk", "sharpe": "Best return for the risk", "target": "Target return"}
SHRINK = 0.5  # how far expected returns are pulled toward their average
MIN_HISTORY = pd.DateOffset(months=6)  # less than this says too little about a holding's risk
STALE = pd.Timedelta(days=10)  # no price for this long: halted or delisted, so its risk would look like zero
TAIL = 0.05  # value at risk: the loss exceeded on 1 day in 20
TILTS = 10.0 ** np.arange(-4, 2.01, 0.15)  # how much return counts against risk, along the frontier


# ---- Solver ------------------------------------------------------------------

def solve(cov: np.ndarray, mean: np.ndarray, tilt: float, cap: float, start: np.ndarray) -> np.ndarray:
    """Weights w minimizing w'cov w / 2 - tilt * mean'w with sum(w) = 1 and 0 <= w <= cap.

    A primal active-set method: exact, and quick from a nearby `start` (which must be allowed).
    """
    n = len(mean)
    w = start.copy()
    gain = tilt * mean
    scale = np.diag(cov).mean() + np.abs(gain).max()
    low, high = w <= 1e-12, w >= cap - 1e-12
    w[low], w[high] = 0.0, cap
    for step in range(50 * n + 200):
        free = ~(low | high)
        if free.any():
            fixed = ~free
            rhs = np.column_stack([gain[free] - cov[np.ix_(free, fixed)] @ w[fixed], np.ones(free.sum())])
            a, b = np.linalg.solve(cov[np.ix_(free, free)], rhs).T
            nu = (1 - w[fixed].sum() - a.sum()) / b.sum()
            move = np.zeros(n)
            move[free] = a + nu * b - w[free]
            # Go as far toward the free holdings' best mix as the limits allow.
            reach = np.full(n, np.inf)
            down, up = move < -1e-15, move > 1e-15
            reach[down] = -w[down] / move[down]
            reach[up] = (cap - w[up]) / move[up]
            block = int(np.argmin(reach))
            if reach[block] < 1 - 1e-12:
                w += max(reach[block], 0.0) * move
                low[block], high[block] = down[block], up[block]
                w[block] = 0.0 if low[block] else cap
                continue
            w += move
        # Would moving a holding off its limit help?
        slope = cov @ w - gain
        if not free.any():
            i = int(np.argmax(np.where(high, slope, -np.inf)))
            j = int(np.argmin(np.where(low, slope, np.inf)))
            if not high.any() or not low.any() or slope[i] <= slope[j] + 1e-10 * scale:
                break
            high[i] = low[j] = False
            continue
        worse = np.where(low, nu - slope, 0.0) + np.where(high, slope - nu, 0.0)
        candidates = np.flatnonzero(worse > 1e-10 * scale)
        if not len(candidates):
            break
        # The worst first; after many steps the lowest-numbered, which can't go round in circles.
        pick = candidates[0] if step > 10 * n + 50 else int(np.argmax(worse))
        low[pick] = high[pick] = False
    w = np.clip(w, 0.0, cap)
    return w / w.sum()


@dataclass
class Market:
    """What the solver knows about the holdings; yearly figures, as fractions."""

    tickers: list
    returns: np.ndarray  # daily, one column per holding
    mean: np.ndarray
    cov: np.ndarray


@dataclass
class Mix:
    weights: np.ndarray
    expected: float
    volatility: float
    sharpe: float | None


def estimate(returns: pd.DataFrame, shrink: float = SHRINK) -> Market:
    days = portfolio_analytics.TRADING_DAYS
    raw = returns.mean().to_numpy() * days
    cov = np.atleast_2d(np.cov(returns.to_numpy(), rowvar=False)) * days
    # A whisper of extra variance keeps the maths solvable when two holdings move identically.
    cov = cov + np.eye(len(raw)) * max(np.diag(cov).mean(), 1e-12) * 1e-8
    return Market(list(returns.columns), returns.to_numpy(), raw + (raw.mean() - raw) * shrink, cov)


def describe(m: Market, weights: np.ndarray, rate: float) -> Mix:
    expected = float(weights @ m.mean)
    volatility = float(np.sqrt(max(weights @ m.cov @ weights, 0.0)))
    return Mix(weights, expected, volatility, (expected - rate) / volatility if volatility > 1e-9 else None)


def highest_return(m: Market, cap: float) -> np.ndarray:
    """As much as the cap allows in the highest expected returns."""
    weights = np.zeros(len(m.mean))
    left = 1.0
    for i in np.argsort(-m.mean, kind="stable"):
        weights[i] = min(cap, left)
        left = max(left - cap, 0.0)
    return weights


class Frontier:
    """Mixes from lowest risk to highest expected return, and the searches along them."""

    def __init__(self, m: Market, cap: float, rate: float):
        self.m, self.cap, self.rate = m, cap, rate
        n = len(m.mean)
        self.low = describe(m, solve(m.cov, m.mean, 0.0, cap, np.full(n, 1 / n)), rate)
        self.grid = []
        weights = self.low.weights
        for tilt in TILTS:
            weights = solve(m.cov, m.mean, tilt, cap, weights)
            self.grid.append(describe(m, weights, rate))
        self.top = describe(m, highest_return(m, cap), rate)
        self.points = [self.low]
        for mix in [*self.grid, self.top]:
            if mix.expected > self.points[-1].expected + 1e-7:
                self.points.append(mix)

    def at(self, tilt: float) -> Mix:
        near = self.grid[int(np.argmin(np.abs(np.log(TILTS / tilt))))]
        return describe(self.m, solve(self.m.cov, self.m.mean, tilt, self.cap, near.weights), self.rate)

    def best_sharpe(self) -> Mix | None:
        """The highest return above the risk-free rate per unit of risk; None when no mix beats the rate."""
        if self.top.expected <= self.rate:
            return None

        def score(mix):
            return -np.inf if mix.sharpe is None else mix.sharpe

        best = int(np.argmax([score(g) for g in self.grid]))
        lo, hi = np.log(TILTS[max(best - 1, 0)]), np.log(TILTS[min(best + 1, len(TILTS) - 1)])
        for _ in range(25):
            a, b = lo + (hi - lo) / 3, hi - (hi - lo) / 3
            if score(self.at(np.exp(a))) < score(self.at(np.exp(b))):
                lo = a
            else:
                hi = b
        return max([self.at(np.exp((lo + hi) / 2)), self.grid[best], self.low, self.top], key=score)

    def for_return(self, target: float) -> Mix | None:
        """The lowest-risk mix expected to earn `target`; None when it's out of reach."""
        if target <= self.low.expected:
            return self.low
        if target > self.top.expected + 1e-9:
            return None
        if target >= self.grid[-1].expected:
            return self.top
        lo, hi = np.log(TILTS[0]) - 10, np.log(TILTS[-1])
        for _ in range(40):
            mid = (lo + hi) / 2
            if self.at(np.exp(mid)).expected >= target:
                hi = mid
            else:
                lo = mid
        return self.at(np.exp(hi))


# ---- The portfolio -----------------------------------------------------------

@dataclass
class Risk:
    """A mix's figures, in %."""

    expected: float
    volatility: float
    sharpe: float | None
    max_drawdown: float  # negative; over the period, rebalanced daily
    value_at_risk: float  # one day's loss exceeded on 1 day in 20, positive
    risk_share: np.ndarray  # each holding's part of the variance


@dataclass
class Optimization:
    base: str
    scope: str
    goal: str
    period: str
    start: pd.Timestamp
    end: pd.Timestamp
    cap: float  # %, as used
    cap_raised: bool  # the cap asked for couldn't fit 100%
    rows: pd.DataFrame  # Ticker, Current %, Suggested %, Change, Expected %, Volatility %, Current risk %, Suggested risk %
    current: Risk
    suggested: Risk | None  # None when the goal can't be met
    frontier: list  # (volatility %, expected %)
    return_range: tuple  # lowest-risk mix's expected return and the highest reachable, %
    share: float  # % of the scope's value that was optimized; the rest is `kept`
    kept: dict = field(default_factory=dict)  # holding -> why it keeps its weight
    shortened_by: dict = field(default_factory=dict)  # ticker -> first price date, when it cut the period short
    targets: dict = field(default_factory=dict)  # group -> % for the rebalancing calculator


def _daily_returns(positions: pd.DataFrame, figures, history: pd.DataFrame, period: str):
    """(daily returns in base, kept, shortened_by) for the holdings that can be judged."""
    close = portfolio_analytics._field(history, "Close")
    kept = {}
    priced = []
    for p in positions.itertuples(index=False):
        if p.Ticker in figures.balance_tickers:
            kept[p.Ticker] = "balance only, holdings unknown"
        elif p.Ticker not in close or not close[p.Ticker].notna().any():
            kept[p.Ticker] = "no price history"
        else:
            priced.append(p)
    if not priced:
        return None, kept, {}
    tickers = [p.Ticker for p in priced]
    traded = close.loc[close[tickers].notna().any(axis=1)]
    # Crypto also trades on weekends, when everything else would look riskless.
    traded = traded.loc[traded.index.day_of_week < 5]
    last = traded.index[-1]
    first_dates = {}
    for p in priced:
        series = traded[p.Ticker]
        first = series.first_valid_index()
        if first is None or first > last - MIN_HISTORY:
            kept[p.Ticker] = "under six months of prices"
        elif series.last_valid_index() < last - STALE:
            kept[p.Ticker] = "no recent prices"
        elif portfolio_analytics._fx_series(close, p.Currency, figures.base, traded.index) is None:
            kept[p.Ticker] = "no exchange rate history"
        else:
            first_dates[p.Ticker] = first
    if not first_dates:
        return None, kept, {}
    asked = max(portfolio_analytics.period_start(last, period), traded.index[0])
    shortened = {t: d for t, d in first_dates.items() if d > asked + pd.Timedelta(days=7)}
    start = max([asked, *shortened.values()])
    index = traded.index[traded.index >= start]
    values = pd.DataFrame({
        p.Ticker: traded[p.Ticker].ffill().reindex(index) * portfolio_analytics._fx_series(close, p.Currency, figures.base, index)
        for p in priced if p.Ticker in first_dates
    }).dropna()
    return values.pct_change().dropna(), kept, shortened


def _risk(m: Market, mix: Mix) -> Risk:
    daily = m.returns @ mix.weights
    growth = np.concatenate([[1.0], np.cumprod(1 + daily)])
    variance = mix.volatility ** 2
    return Risk(
        expected=mix.expected * 100,
        volatility=mix.volatility * 100,
        sharpe=mix.sharpe,
        max_drawdown=float((growth / np.maximum.accumulate(growth) - 1).min()) * 100,
        value_at_risk=max(-float(np.quantile(daily, TAIL)), 0.0) * 100,
        risk_share=mix.weights * (m.cov @ mix.weights) / variance * 100 if variance > 0 else np.zeros(len(mix.weights)),
    )


def _round_to(weights: np.ndarray, total: float, digits: int = 2) -> np.ndarray:
    """`weights` (fractions) as percentages of `total`, rounded so they still add up to it."""
    unit = 10.0 ** -digits
    exact = weights * total / unit
    floor = np.floor(exact + 1e-9)
    spare = int(round(total / unit - floor.sum()))
    order = np.argsort(-(exact - floor), kind="stable")
    floor[order[:max(spare, 0)]] += 1
    return np.round(floor * unit, digits)


def optimize(
    figures, history: pd.DataFrame, goal: str = "sharpe", period: str = "3Y", cap: float = 25.0,
    rate: float = 2.5, target: float | None = None, scope: str = rebalance.ALL_ACCOUNTS,
) -> Optimization:
    """Suggested weights for the holdings in `scope`. `cap`, `rate` and `target` are in %.

    Raises ValueError when there aren't two holdings to choose between.
    """
    positions = figures.by_ticker() if scope == rebalance.ALL_ACCOUNTS else figures.positions[figures.positions["Account"] == scope]
    returns, kept, shortened = _daily_returns(positions, figures, history, period)
    if returns is None or returns.shape[1] < 2:
        why = f" Left out: {', '.join(f'{t} ({r})' for t, r in kept.items())}." if kept else ""
        raise ValueError(f"The optimizer needs at least two holdings with six months of prices.{why}")
    m = estimate(returns)
    n = len(m.tickers)
    allowed = max(cap / 100, 1 / n)
    frontier = Frontier(m, allowed, rate / 100)

    values = positions.set_index("Ticker")["Value"]
    held = values.reindex(m.tickers).to_numpy(dtype=float)
    share = float(held.sum() / values.sum() * 100)
    current = describe(m, held / held.sum(), rate / 100)
    if goal == "risk":
        best = frontier.low
    elif goal == "target":
        best = frontier.for_return((target if target is not None else 0.0) / 100)
    else:
        best = frontier.best_sharpe()

    now = _risk(m, current)
    after = _risk(m, best) if best else None
    rows = pd.DataFrame({
        "Ticker": m.tickers,
        "Current %": current.weights * 100,
        "Suggested %": best.weights * 100 if best else np.nan,
        "Change": (best.weights - current.weights) * 100 if best else np.nan,
        "Expected %": m.mean * 100,
        "Volatility %": np.sqrt(np.diag(m.cov)) * 100,
        "Current risk %": now.risk_share,
        "Suggested risk %": after.risk_share if after else np.nan,
    }).sort_values(["Suggested %", "Current %"], ascending=False, ignore_index=True)

    targets = {}
    if best:
        # Kept holdings go in at their current weight, which the calculator reads as "no trade".
        exact = values / values.sum() * 100
        targets = {t: round(float(exact[t]), 1) for t in kept}
        targets.update(zip(m.tickers, (float(v) for v in _round_to(best.weights, share))))

    return Optimization(
        base=figures.base, scope=scope, goal=goal, period=period,
        start=returns.index[0], end=returns.index[-1],
        cap=allowed * 100, cap_raised=allowed > cap / 100 + 1e-9,
        rows=rows, current=now, suggested=after,
        frontier=[(p.volatility * 100, p.expected * 100) for p in frontier.points],
        return_range=(frontier.low.expected * 100, frontier.top.expected * 100),
        share=share, kept=kept, shortened_by=shortened, targets=targets,
    )
