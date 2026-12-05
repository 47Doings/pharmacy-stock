"""Send the simulator's events.csv to the API. Safe to run more than once."""

import csv
import sys
from collections import Counter

from script_client import signed_in_client

path = sys.argv[1] if len(sys.argv) > 1 else "../events.csv"
results = Counter()

with open(path) as f, signed_in_client() as api:
    for number, row in enumerate(csv.DictReader(f), 1):
        reply = api.post(
            "/events",
            json={
                "event_id": f"sim-{row['event_id']}",
                "drug": row["drug"],
                "type": row["type"],
                "quantity": int(row["quantity"]),
                "occurred_at": f"{row['date']}T12:00:00Z",
            },
        )
        reply.raise_for_status()
        results[reply.json()["status"]] += 1
        if number % 500 == 0:
            print(number, "sent")

print(dict(results))
