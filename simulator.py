"""Fake hospital pharmacy data.

All numbers here are made-up assumptions, not real hospital figures.

Writes two files:
  events.csv  what the system is allowed to see (opening counts, dispenses, deliveries)
  truth.csv   what really happened, including demand nobody recorded
"""

import csv
import math
import random
from datetime import date, timedelta

START = date(2023, 1, 1)
DAYS = 3 * 365  # 3 years: learn from 2, test on the 3rd
SEED = 47

# name: (normal daily demand, season strength, delivery days)
DRUGS = {
    "artemether_lumefantrine": (20, 0.9, 21),
    "paracetamol": (60, 0.3, 14),
    "amoxicillin": (30, 0.2, 14),
    "ors_sachets": (15, 0.4, 14),
    "amlodipine": (25, 0.0, 21),
    "metformin": (22, 0.0, 21),
    "salbutamol_inhaler": (5, 0.2, 28),
    "ceftriaxone_inj": (8, 0.1, 21),
    "oxytocin_inj": (4, 0.0, 14),
    "zinc_tablets": (12, 0.3, 14),
}


def season(day: date, strength: float) -> float:
    """Two bumps a year, a few weeks after southern Ghana's rains."""
    doy = day.timetuple().tm_yday
    major = math.exp(-(((doy - 190) / 35) ** 2))  # around early July
    minor = math.exp(-(((doy - 310) / 30) ** 2))  # around early November
    return 1 + strength * (major + 0.6 * minor)


def poisson(mean: float) -> int:
    """Random whole number of patients around an average."""
    if mean > 50:
        return max(0, round(random.gauss(mean, math.sqrt(mean))))
    limit, k, p = math.exp(-mean), 0, 1.0
    while True:
        p *= random.random()
        if p <= limit:
            return k
        k += 1


def simulate_drug(name, base, strength, lead_days):
    stock = base * 45
    pending = None  # (arrival date, quantity)
    recent = [base] * 28  # what the pharmacist saw go out
    spike_left, spike_size = 0, 1.0
    events, truth = [(START, name, "count", stock)], []

    for i in range(DAYS):
        day = START + timedelta(days=i)

        if pending and day >= pending[0]:
            stock += pending[1]
            events.append((day, name, "receipt", pending[1]))
            pending = None

        # rare sudden spike (outbreak, substitute drug, outreach)
        if spike_left == 0 and random.random() < 0.004:
            spike_left = random.randint(7, 21)
            spike_size = random.uniform(1.5, 3.0)
        multiplier = spike_size if spike_left else 1.0
        spike_left = max(0, spike_left - 1)

        demand = poisson(base * season(day, strength) * multiplier)
        dispensed = min(demand, stock)  # can't give out what you don't have
        stock -= dispensed
        if dispensed:
            events.append((day, name, "dispense", dispensed))

        recent = recent[1:] + [dispensed]

        # how a busy pharmacy might reorder: by eye, sometimes late
        average = max(sum(recent) / len(recent), 1)
        trigger_days = lead_days * random.uniform(0.7, 1.3)
        if pending is None and stock <= average * trigger_days:
            delay = random.randint(5, 20) if random.random() < 0.15 else 0
            arrival = day + timedelta(days=lead_days + delay)
            pending = (arrival, round(average * 45))

        truth.append((day, name, demand, dispensed, stock, int(demand > dispensed)))

    return events, truth


def write(path, header, rows):
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def main():
    random.seed(SEED)
    all_events, all_truth = [], []
    for name, settings in DRUGS.items():
        events, truth = simulate_drug(name, *settings)
        all_events += events
        all_truth += truth

    all_events.sort(key=lambda e: e[0])
    write(
        "events.csv",
        ["event_id", "date", "drug", "type", "quantity"],
        [(i, *e) for i, e in enumerate(all_events, 1)],
    )
    write(
        "truth.csv",
        ["date", "drug", "true_demand", "dispensed", "closing_stock", "short"],
        all_truth,
    )

    print(f"{len(all_events)} events written\n")
    print(f"{'drug':26}{'short days':>11}{'unmet units':>13}")
    for name in DRUGS:
        rows = [r for r in all_truth if r[1] == name]
        short = sum(r[5] for r in rows)
        unmet = sum(r[2] - r[3] for r in rows)
        print(f"{name:26}{short:>11}{unmet:>13}")


if __name__ == "__main__":
    main()
