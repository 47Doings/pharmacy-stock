"""The run-out rule. Plain Python, used by both the API and the backtest."""

from datetime import timedelta

WINDOW = 28       # the old window, kept so earlier tests still compare
PRODUCT_WINDOW = 56  # what the alerts use
CYCLE_DAYS = 45   # days of use each order covers
MIN_DAYS = 7      # fewer good days than this = low confidence
MAX_LOOKBACK = 90
SAFETY_DAYS = 7   # cushion for late suppliers and busy weeks


def daily_history(events, as_of):
    """events: (date, type, quantity) for ONE drug, oldest first.

    Returns [(dispensed, closing_stock)] for every day up to as_of.
    """
    events = [e for e in events if e[0] <= as_of]
    if not events:
        return []
    history, stock, i, day = [], 0, 0, events[0][0]
    while day <= as_of:
        used = 0
        while i < len(events) and events[i][0] == day:
            _, kind, quantity = events[i]
            if kind == "count":
                stock = quantity
            elif kind == "receipt":
                stock += quantity
            else:
                stock -= quantity
                used += quantity
            i += 1
        history.append((used, stock))
        day += timedelta(days=1)
    return history


def daily_demand(history, skip_empty_days=True, window=WINDOW):
    """Average use per day. Returns (average or None, low_confidence).

    A day that ended with nothing on the shelf only shows the least that
    people wanted, so it is left out.
    """
    good = []
    for age, (used, stock) in enumerate(reversed(history[-MAX_LOOKBACK:])):
        if age >= window and len(good) >= MIN_DAYS:
            break
        if stock > 0 or not skip_empty_days:
            good.append(used)
    if not good:
        return None, True
    return sum(good) / len(good), len(good) < MIN_DAYS


def check(stock, demand, lead_days, days_until_order=None, cushion=SAFETY_DAYS):
    """What should the pharmacist do? Returns (action, days_left).

    days_until_order is None if nothing is on the way, and negative if the
    order is overdue.
    """
    if demand is None:
        return "check", None
    if demand == 0:
        return ("check" if stock <= 0 else "ok"), None
    days_left = max(stock, 0) / demand
    if days_until_order is None:
        return ("order" if days_left <= lead_days + cushion else "ok"), days_left
    if days_until_order < 0 or days_left < days_until_order:
        return "chase_order", days_left
    return "ok", days_left


def order_quantity(stock, demand, lead_days, cushion, on_order=0):
    """Enough for the delivery wait, the cushion and the next CYCLE_DAYS."""
    need = demand * (lead_days + cushion + CYCLE_DAYS)
    return max(0, round(need - max(stock, 0) - on_order))