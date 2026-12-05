"""Let the alert rule do the ordering over the simulated demand.

Same patients each time; only the way demand is averaged changes.
Run from the ledger folder after simulator.py has made truth.csv.
"""

import csv
import random

from forecast import (
    PRODUCT_WINDOW,
    SAFETY_DAYS,
    WINDOW,
    check,
    daily_demand,
    order_quantity,
)
from set_drugs_data import LEAD_DAYS


def run(demands, lead_days, skip_empty_days, seed, product=False):
    rng = random.Random(seed)  # same supplier delays for both methods
    delays = [rng.randint(5, 20) if rng.random() < 0.15 else 0 for _ in demands]
    stock = round(sum(demands[:28]) / 28 * 45)
    history, order, short, unmet, shelf = [], None, 0, 0, 0
    for day, wanted in enumerate(demands):
        if order and day >= order[0]:
            stock += order[1]
            order = None
        given = min(wanted, stock)
        stock -= given
        short += wanted > given
        unmet += wanted - given
        shelf += stock
        history.append((given, stock))
        window = PRODUCT_WINDOW if product else WINDOW
        demand, _ = daily_demand(history, skip_empty_days, window)
        due = order[2] - day if order else None
        action, _ = check(stock, demand, lead_days, due)
        if action == "order" and len(history) >= 7:
            if product:
                quantity = order_quantity(stock, demand, lead_days, SAFETY_DAYS)
            else:
                quantity = round(demand * 45)
            order = (day + lead_days + delays[day], quantity, day + lead_days)
    return short, unmet, shelf / len(demands)


def main():
    demand = {}
    with open("../truth.csv") as f:
        for row in csv.DictReader(f):
            demand.setdefault(row["drug"], []).append(int(row["true_demand"]))

    for label, skip, product in [
        ("naive average", False, False),
        ("skip empty days", True, False),
        ("what alerts do", True, True),
    ]:
        totals = [0, 0, 0]
        for seed in range(50):
            for n, (drug, demands) in enumerate(demand.items()):
                result = run(demands, LEAD_DAYS[drug], skip, seed * 100 + n, product)
                totals = [t + r for t, r in zip(totals, result)]
        short, unmet, shelf = (t / 50 for t in totals)
        print(
            f"{label:16} short days {short:6.0f}   unmet units {unmet:7.0f}"
            f"   average packs held {shelf:6.0f}"
        )


if __name__ == "__main__":
    main()