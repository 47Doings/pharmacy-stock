"""Season-aware demand forecast, tested against the 28-day average.

Learns from 2023-2024 only, then is judged on 2025, which it never saw.
Run from the ledger folder (needs ../events.csv and ../truth.csv).
"""

import csv
import math
import random
from datetime import date, timedelta

import lightgbm as lgb
import numpy as np

from forecast import SAFETY_DAYS, check, daily_demand, daily_history
from set_drugs_data import LEAD_DAYS

START = date(2023, 1, 1)
TEST_FROM = (date(2025, 1, 1) - START).days
DRUGS = list(LEAD_DAYS)


def features(history, day, drug):
    """Only what is known on that day. Used for training AND forecasting."""
    month_avg, _ = daily_demand(history)
    if not month_avg:
        return None, None
    week = [used for used, stock in history[-7:] if stock > 0]
    week_avg = sum(week) / len(week) if week else month_avg
    angle = 2 * math.pi * (START + timedelta(days=day)).timetuple().tm_yday / 365.25
    row = [
        math.sin(angle), math.cos(angle),
        math.sin(2 * angle), math.cos(2 * angle),
        week_avg / month_avg,
        DRUGS.index(drug),
    ]
    return row, month_avg


def load_histories():
    events = {}
    with open("../events.csv") as f:
        for r in csv.DictReader(f):
            events.setdefault(r["drug"], []).append(
                (date.fromisoformat(r["date"]), r["type"], int(r["quantity"]))
            )
    end = max(e[-1][0] for e in events.values())
    return {drug: daily_history(rows, end) for drug, rows in events.items()}


def examples(histories, first, last):
    """(inputs, answer) pairs whose answers all fall between first and last.

    The answer is how demand over the coming delivery period compares with
    the current average: 1.5 means "50% busier than lately".
    """
    X, y, base = [], [], []
    for drug, history in histories.items():
        horizon = LEAD_DAYS[drug] + SAFETY_DAYS
        for day in range(max(first, 28), min(last, len(history)) - horizon):
            row, month_avg = features(history[: day + 1], day, drug)
            coming = [u for u, s in history[day + 1 : day + 1 + horizon] if s > 0]
            if row and len(coming) >= 7:
                X.append(row)
                y.append(sum(coming) / len(coming) / month_avg)
                base.append(month_avg)
    return np.array(X), np.array(y), np.array(base)


def train(histories):
    X, y, _ = examples(histories, 0, TEST_FROM)
    params = {
        "objective": "huber",
        "learning_rate": 0.03,
        "num_leaves": 15,
        "min_data_in_leaf": 100,
        "seed": 47,
        "deterministic": True,
        "num_threads": 1,
        "verbosity": -1,
    }
    data = lgb.Dataset(X, y, categorical_feature=[5])
    return lgb.train(params, data, num_boost_round=300)


def run(demands, drug, model, safety, seed, cache):
    """Order by the alert rule for 3 years; score only 2025."""
    lead = LEAD_DAYS[drug]
    rng = random.Random(seed)  # same supplier delays for every method
    delays = [rng.randint(5, 20) if rng.random() < 0.15 else 0 for _ in demands]
    stock = round(sum(demands[:28]) / 28 * 45)
    history, order, short, unmet, shelf = [], None, 0, 0, 0
    # check() has a fixed cushion, so a bigger one is added to the lead time
    extra = safety - SAFETY_DAYS
    for day, wanted in enumerate(demands):
        if order and day >= order[0]:
            stock += order[1]
            order = None
        given = min(wanted, stock)
        stock -= given
        history.append((given, stock))
        if day >= TEST_FROM:
            short += wanted > given
            unmet += wanted - given
            shelf += stock

        demand, _ = daily_demand(history)
        # both methods behave the same before 2025
        if model and day >= TEST_FROM and demand:
            row, month_avg = features(history, day, drug)
            key = tuple(row)
            if key not in cache:
                cache[key] = model.predict(np.array([row]), num_threads=1)[0]
            demand = month_avg * cache[key]

        due = order[2] - day if order else None
        action, _ = check(stock, demand, lead + extra, due)
        if action == "order" and day >= 6:
            order = (day + lead + delays[day], round(demand * 45), day + lead)
    return short, unmet, shelf / (len(demands) - TEST_FROM)


def main(seeds=50):
    histories = load_histories()
    model = train(histories)

    X, y, base = examples(histories, TEST_FROM, 10_000)
    print("2025 forecast error, in units a day (lower is better)")
    print(f"  28-day average  {np.mean(np.abs(base - y * base)):.2f}")
    print(f"  model           {np.mean(np.abs(model.predict(X) * base - y * base)):.2f}\n")

    demand = {}
    with open("../truth.csv") as f:
        for r in csv.DictReader(f):
            demand.setdefault(r["drug"], []).append(int(r["true_demand"]))

    print("ordering through 2025")
    cache = {}
    for label, use_model, safety in [
        ("average, 7 day cushion", None, 7),
        ("average, 10 day cushion", None, 10),
        ("average, 14 day cushion", None, 14),
        ("model, 7 day cushion", model, 7),
    ]:
        totals = [0, 0, 0]
        for seed in range(seeds):
            for n, drug in enumerate(DRUGS):
                result = run(demand[drug], drug, use_model, safety, seed * 100 + n, cache)
                totals = [t + r for t, r in zip(totals, result)]
        short, unmet, shelf = (t / seeds for t in totals)
        print(
            f"  {label:24} short days {short:5.0f}   unmet units {unmet:6.0f}"
            f"   average packs held {shelf:6.0f}"
        )


if __name__ == "__main__":
    main()