"""Does the self-selecting forecaster behave sensibly?

For each simulated pharmacy: decide() sees only the first years of records,
then all three forecasters order for the next, unseen year:
  average   the 56-day average
  model     the season model, always
  selected  whichever decide() picked

Compared at the same average stock, so nobody wins by holding more.

    python select_test.py tune
    python select_test.py final
Needs simulator.py one folder up, and experiment.py.
"""

import sys
from datetime import timedelta

import numpy as np

import experiment as x
import simulator
from season import average_demand, decide, learn, season_demand

SCENARIOS = [
    ("seasonal drugs, 2 years of records", 3, True),
    ("seasonal drugs, 5 years of records", 6, True),
    ("no seasonal drugs, 5 years of records", 6, False),
]
real_drugs = dict(simulator.DRUGS)


def main(split):
    seeds = range(100, 112) if split == "tune" else range(500, 540)
    for label, years, seasonal in SCENARIOS:
        simulator.DRUGS = (
            real_drugs if seasonal else {k: (b, 0.0, d) for k, (b, _, d) in real_drugs.items()}
        )
        test_from = (years - 1) * 365
        totals = {n: np.zeros((len(x.CUSHIONS), 2)) for n in ("average", "model", "selected")}
        picked = 0
        for seed in seeds:
            world = x.make_world(seed, years)
            histories = {
                n: (x.START, [(r[1], r[2]) for r in rows[:test_from]]) for n, rows in world.items()
            }
            as_of = x.START + timedelta(days=test_from - 1)
            horizons = {n: simulator.DRUGS[n][2] + 7 for n in world}
            choice = decide(histories, horizons, as_of)
            picked += choice["method"] == "season"
            model = learn(histories, as_of + timedelta(days=1))
            for i, (drug, rows) in enumerate(world.items()):
                methods = {
                    "average": lambda h, d, hz: average_demand(h),
                    "model": lambda h, d, hz, n=drug: season_demand(
                        model, n, h, x.START + timedelta(days=d), hz
                    ),
                }
                curves = {}
                for name, forecaster in methods.items():
                    curves[name] = np.array(
                        [x.run(rows, drug, forecaster, c, test_from, seed * 100 + i) for c in x.CUSHIONS]
                    )
                curves["selected"] = curves["model" if choice["method"] == "season" else "average"]
                for name in totals:
                    totals[name] += curves[name]
        n = len(seeds)
        target = totals["average"][x.CUSHIONS.index(10), 1] / n
        print(f"{split}: {label}. Season model chosen in {picked} of {n} pharmacies.")
        for name, t in totals.items():
            short = np.interp(target, t[:, 1] / n, t[:, 0] / n)
            print(f"  {name:9} short days {short:6.1f}   (at {target:.0f} packs held)")
    simulator.DRUGS = real_drugs


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "tune")