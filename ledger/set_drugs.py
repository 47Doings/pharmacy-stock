"""Set the simulator's delivery times (in days) for each drug."""

from script_client import signed_in_client
from set_drugs_data import LEAD_DAYS

with signed_in_client() as api:
    for drug, days in LEAD_DAYS.items():
        api.put(f"/drugs/{drug}", json={"lead_days": days}).raise_for_status()

print(f"set {len(LEAD_DAYS)} drugs")