"""Which forecaster is best? Judged by short days at the SAME average stock.

Each simulated pharmacy gets its own history: learn from the first years,
score on the last. 'tune' pharmacies are for trying ideas. 'final'
pharmacies are only for the last check.

    python experiment.py tune
    python experiment.py final
Needs simulator.py one folder up.
"""

import math
import random
import sys
from datetime import date, timedelta

import numpy as np

sys.path.insert(0, "..")
import simulator
from forecast import SAFETY_DAYS, check, daily_demand

START = simulator.START
CUSHIONS = [3, 5, 7, 10, 14, 18]

# chosen on the tuning pharmacies, before looking at the final ones
MODEL, HARMONICS, SMOOTH, WINDOW = "shared season model", 6, 10, 56


def make_world(seed, years):
    random.seed(seed)
    simulator.DAYS = years * 365
    world = {}
    for name, settings in simulator.DRUGS.items():
        _, truth = simulator.simulate_drug(name, *settings)
        # (true demand, dispensed, closing stock) per day
        world[name] = [(t[2], t[3], t[4]) for t in truth]
    return world


def waves(day):
    angle = 2 * math.pi * (START + timedelta(days=day)).timetuple().tm_yday / 365.25
    row = [1.0]
    for k in (1, 2, 3, 4):
        row += [math.sin(k * angle), math.cos(k * angle)]
    return row


def seasonal(curve, window):
    """Recent demand, adjusted by how the season is about to change."""

    def forecast(history, day, horizon):
        good = [u for u, s in history[-window:] if s > 0]
        if len(good) < 7:
            return average(history, day, horizon)
        recent = sum(good) / len(good)
        past = curve[max(0, day - window + 1) : day + 1].mean()
        future = curve[day + 1 : day + 1 + horizon].mean()
        return recent * future / past

    return forecast


def shared_season(seen, harmonics, smooth):
    """One seasonal shape learned from all drugs; each drug gets a strength."""

    def wave(day):
        angle = 2 * math.pi * (START + timedelta(days=day)).timetuple().tm_yday / 365.25
        return [f(k * angle) for k in range(1, harmonics + 1) for f in (math.sin, math.cos)]

    length = len(next(iter(seen.values())))
    X = np.array([wave(d) for d in range(length)])
    relative = {}
    for name, history in seen.items():
        good = np.array([s > 0 for _, s in history])
        used = np.array([u for u, _ in history], dtype=float)
        # how far above or below normal each day was; spikes are capped
        level = np.median(used[good])
        relative[name] = (np.where(good, np.clip(used / level - 1, -1, 1), 0), good)

    # start with every drug equal, then let seasonal drugs count for more
    strength = {name: 1.0 for name in seen}
    for _ in range(10):
        top = sum(strength[n] * rel for n, (rel, _) in relative.items())
        bottom = sum(strength[n] ** 2 * good for n, (_, good) in relative.items())
        target = top / np.maximum(bottom, 1e-9)
        A = np.column_stack([np.ones(length), X])
        penalty = smooth * np.eye(A.shape[1])
        penalty[0, 0] = 0
        weights = np.linalg.solve(A.T @ A + penalty, A.T @ target)
        shape = A @ weights - weights[0]
        for n, (rel, good) in relative.items():
            fit = np.polyfit(shape[good], rel[good], 1)[0]
            strength[n] = max(fit, 0.0)
        scale = max(strength.values()) or 1.0
        strength = {n: v / scale for n, v in strength.items()}

    future = np.array([wave(d) for d in range(length + 500)]) @ weights[1:]
    curves = {}
    for n, (rel, good) in relative.items():
        slope = max(np.polyfit(shape[good], rel[good], 1)[0], 0.0)
        curves[n] = np.maximum(1 + slope * future, 0.2)
    return curves


def average(history, day, horizon):
    return daily_demand(history[-120:])[0]


def longer_average(history, day, horizon):
    good = [u for u, s in history[-56:] if s > 0]
    return sum(good) / len(good) if len(good) >= 7 else average(history, day, horizon)


def perfect(name):
    """Cheats: knows the simulator's real season. Cannot foresee spikes."""
    base, strength, _ = simulator.DRUGS[name]
    curve = np.array(
        [base * simulator.season(START + timedelta(days=d), strength) for d in range(4500)]
    )
    return lambda history, day, horizon: curve[day + 1 : day + 1 + horizon].mean()


def run(rows, name, forecaster, cushion, test_from, seed):
    lead = simulator.DRUGS[name][2]
    rng = random.Random(seed)
    delays = [rng.randint(5, 20) if rng.random() < 0.15 else 0 for _ in rows]
    stock = round(sum(r[0] for r in rows[:28]) / 28 * 45)
    history, order, short, shelf = [], None, 0, 0
    for day, (wanted, _, _) in enumerate(rows):
        if order and day >= order[0]:
            stock += order[1]
            order = None
        given = min(wanted, stock)
        stock -= given
        history.append((given, stock))
        if day >= test_from:
            short += wanted > given
            shelf += stock
        if order or day < 6:
            continue
        use = forecaster if day >= test_from else average
        demand = use(history, day, lead + cushion)
        action, _ = check(stock, demand, lead + cushion - SAFETY_DAYS)
        if action == "order":
            order = (day + lead + delays[day], round(demand * 45))
    return short, shelf / (len(rows) - test_from)


def main(split, years=3):
    seeds = range(100, 112) if split == "tune" else range(500, 540)
    names = ["average", "average, 56 days", MODEL, "perfect (cheats)"]
    totals = {n: np.zeros((len(CUSHIONS), 2)) for n in names}
    test_from = (years - 1) * 365

    for seed in seeds:
        world = make_world(seed, years)
        seen = {n: [(r[1], r[2]) for r in rows[:test_from]] for n, rows in world.items()}
        curves = shared_season(seen, HARMONICS, SMOOTH)
        for i, (drug, rows) in enumerate(world.items()):
            methods = {
                "average": average,
                "average, 56 days": longer_average,
                MODEL: seasonal(curves[drug], WINDOW),
                "perfect (cheats)": perfect(drug),
            }
            for name in names:
                for c, cushion in enumerate(CUSHIONS):
                    totals[name][c] += run(rows, drug, methods[name], cushion, test_from, seed * 100 + i)

    for name in names:
        totals[name] /= len(seeds)
    # compare everyone at the stock the average holds with a 10 day cushion
    target = totals["average"][CUSHIONS.index(10), 1]
    print(f"{split}: {years - 1} years of history, all at {target:.0f} packs held")
    for name in names:
        short, held = totals[name][:, 0], totals[name][:, 1]
        print(f"  {name:26} short days {np.interp(target, held, short):6.1f}")


if __name__ == "__main__":
    split = sys.argv[1] if len(sys.argv) > 1 else "tune"
    for years in (3, 6):
        main(split, years)