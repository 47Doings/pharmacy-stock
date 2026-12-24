"""Season-aware demand forecast, and the check that decides whether to use it.

The pharmacy's alerts use a plain 56-day average. This module learns the
yearly pattern from the pharmacy's own records, then tests the model against
the average on recent months it was NOT trained on. The model is used only
if it clearly wins. See decide().
"""

from datetime import date, timedelta

import numpy as np

from forecast import PRODUCT_WINDOW, daily_demand

HARMONICS = 6          # how wiggly the yearly curve may be
SMOOTH = 10            # keeps the curve from chasing noise
RECENT_DAYS = 56       # recent level, same window the average uses
MIN_HISTORY_DAYS = 730  # under 2 years: not enough to learn or to test
HOLDOUT_DAYS = 180     # the recent months the model is tested on
CHECK_EVERY = 7        # test a forecast every week of the holdout
MIN_GOOD_DAYS = 60     # a drug needs this many days with stock to be learned
MARGIN = 0.05          # the model must be at least this much closer
RECHECK_DAYS = 30      # decide again after this long

_BASE = date(2000, 1, 1)
_DAYS = 365 * 60


def _wave(days):
    """Smooth yearly wave features for a list of dates."""
    angle = 2 * np.pi * np.array([d.timetuple().tm_yday for d in days]) / 365.25
    cols = []
    for k in range(1, HARMONICS + 1):
        cols += [np.sin(k * angle), np.cos(k * angle)]
    return np.column_stack(cols)


class SeasonModel:
    """One shared yearly shape, and how strongly each drug follows it."""

    def __init__(self, weights, slopes):
        self.weights = [float(w) for w in weights]
        self.slopes = {k: float(v) for k, v in slopes.items()}
        days = [_BASE + timedelta(days=i) for i in range(_DAYS)]
        self._shape = _wave(days) @ np.array(self.weights)

    def to_json(self):
        return {"weights": self.weights, "slopes": self.slopes}

    @classmethod
    def from_json(cls, data):
        return cls(data["weights"], data["slopes"])

    def curve(self, drug, first, last):
        """Seasonal multiplier for each day from first to last (inclusive)."""
        i, j = (first - _BASE).days, (last - _BASE).days
        return np.maximum(1 + self.slopes.get(drug, 0.0) * self._shape[i : j + 1], 0.2)


def _slope(shape, relative, good):
    x = shape[good]
    if len(x) < 2 or np.ptp(x) < 1e-9:
        return 0.0
    return float(np.polyfit(x, relative[good], 1)[0])


def learn(histories, end):
    """Learn from every day before `end`. histories: {drug: (first_day, history)}.

    history is [(dispensed, closing_stock)] for each day from first_day.
    Days that ended with no stock are left out: they hide real demand.
    """
    start = min(first for first, _ in histories.values())
    length = (end - start).days
    if length < MIN_GOOD_DAYS:
        return None
    relative = {}
    for name, (first, history) in histories.items():
        offset = (first - start).days
        used = np.zeros(length)
        good = np.zeros(length, bool)
        for i, (u, stock) in enumerate(history[: max(0, length - offset)]):
            used[offset + i] = u
            good[offset + i] = stock > 0
        if good.sum() < MIN_GOOD_DAYS:
            continue
        level = np.median(used[good])
        if level <= 0:
            continue
        # how far above or below normal each day was; spikes are capped
        relative[name] = (np.where(good, np.clip(used / level - 1, -1, 1), 0.0), good)
    if not relative:
        return None

    X = _wave([start + timedelta(days=i) for i in range(length)])
    A = np.column_stack([np.ones(length), X])
    penalty = SMOOTH * np.eye(A.shape[1])
    penalty[0, 0] = 0
    strength = {name: 1.0 for name in relative}
    for _ in range(10):
        top = sum(strength[n] * rel for n, (rel, _) in relative.items())
        bottom = sum(strength[n] ** 2 * good for n, (_, good) in relative.items())
        target = top / np.maximum(bottom, 1e-9)
        weights = np.linalg.solve(A.T @ A + penalty, A.T @ target)
        shape = X @ weights[1:]
        for n, (rel, good) in relative.items():
            strength[n] = max(_slope(shape, rel, good), 0.0)
        scale = max(strength.values()) or 1.0
        strength = {n: v / scale for n, v in strength.items()}

    slopes = {n: max(_slope(shape, rel, good), 0.0) for n, (rel, good) in relative.items()}
    return SeasonModel(weights[1:], slopes)


def average_demand(history):
    """What the product does without the model."""
    return daily_demand(history, window=PRODUCT_WINDOW)[0]


def season_demand(model, drug, history, as_of, horizon):
    """Recent level, moved by how the season is about to change."""
    recent = [u for u, stock in history[-RECENT_DAYS:] if stock > 0]
    if len(recent) < 7:
        return average_demand(history)
    past = model.curve(drug, as_of - timedelta(days=min(RECENT_DAYS, len(history)) - 1), as_of)
    future = model.curve(drug, as_of + timedelta(days=1), as_of + timedelta(days=horizon))
    return sum(recent) / len(recent) * future.mean() / past.mean()


def evaluate(histories, horizons, as_of):
    """Train on everything before the last HOLDOUT_DAYS, then score both
    methods on forecasts made inside that period.

    Each forecast is judged against what was really dispensed over the
    coming `horizon` days (days with stock only). Errors are shown as a
    share of the drug's normal use, so busy drugs don't drown out quiet ones.
    """
    holdout_start = as_of - timedelta(days=HOLDOUT_DAYS)
    model = learn(histories, holdout_start)
    if model is None:
        return None
    drugs = {}
    for name, (first, history) in histories.items():
        horizon = horizons[name]
        a_err, m_err, actual = [], [], []
        origin = holdout_start
        while origin + timedelta(days=horizon) <= as_of:
            i = (origin - first).days
            if i >= 28:
                coming = [u for u, s in history[i + 1 : i + 1 + horizon] if s > 0]
                avg = average_demand(history[: i + 1])
                if len(coming) >= 7 and avg is not None:
                    mod = season_demand(model, name, history[: i + 1], origin, horizon)
                    real = sum(coming) / len(coming)
                    a_err.append(abs(avg - real))
                    m_err.append(abs(mod - real))
                    actual.append(real)
            origin += timedelta(days=CHECK_EVERY)
        if len(actual) >= 5 and np.mean(actual) > 0:
            normal = float(np.mean(actual))
            drugs[name] = {
                "average_error": float(np.mean(a_err)) / normal,
                "model_error": float(np.mean(m_err)) / normal,
                "seasonal": model.slopes.get(name, 0.0) >= 0.1,
            }
    return drugs


def decide(histories, horizons, as_of):
    """Choose the forecast method. Returns a dict that can be stored as JSON.

    method is "average" or "season". When "season", `model` holds the model
    retrained on all records up to as_of.
    """
    histories = {n: h for n, h in histories.items() if n in horizons}
    base = {"decided_on": as_of.isoformat(), "evidence": None, "model": None}
    if not histories:
        return {**base, "method": "average", "reason": "No drugs with recent records and a delivery time."}

    span = (as_of - min(first for first, _ in histories.values())).days + 1
    if span < MIN_HISTORY_DAYS:
        months = span // 30
        return {
            **base,
            "method": "average",
            "reason": f"Only {months} months of records. The season model needs 2 years to learn and be tested.",
        }

    drugs = evaluate(histories, horizons, as_of)
    if not drugs:
        return {**base, "method": "average", "reason": "Not enough recent records to test the season model."}

    avg = float(np.mean([d["average_error"] for d in drugs.values()]))
    mod = float(np.mean([d["model_error"] for d in drugs.values()]))
    seasonal = [d for d in drugs.values() if d["seasonal"]]
    wins = sum(d["model_error"] < d["average_error"] for d in seasonal)
    evidence = {
        "average_error": avg,
        "model_error": mod,
        "drugs_tested": len(drugs),
        "seasonal_drugs": len(seasonal),
        "seasonal_wins": wins,
        "holdout_days": HOLDOUT_DAYS,
        "per_drug": drugs,
    }
    base["evidence"] = evidence

    if not seasonal:
        return {**base, "method": "average", "reason": "No drug shows a clear yearly pattern, so the simple average is kept."}
    better = (avg - mod) / avg if avg > 0 else 0.0
    months = HOLDOUT_DAYS // 30
    if better >= MARGIN and wins * 2 > len(seasonal):
        model = learn(histories, as_of + timedelta(days=1))
        return {
            **base,
            "method": "season",
            "model": model.to_json(),
            "reason": (
                f"On the last {months} months, forecasts from the season model were "
                f"{better:.0%} closer than the 56-day average."
            ),
        }
    if better < MARGIN:
        why = (
            f"On the last {months} months the season model was not clearly closer "
            f"({better:+.0%} against the 56-day average)."
        )
    else:
        why = (
            f"On the last {months} months the season model won on only {wins} of "
            f"{len(seasonal)} seasonal drugs."
        )
    return {**base, "method": "average", "reason": why + " The simple average is kept."}