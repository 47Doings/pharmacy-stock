import os
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import psycopg
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from auth import (
    DUMMY_HASH,
    IDLE_MINUTES,
    LOCK_MINUTES,
    MAX_FAILS,
    password_matches,
    token_hash,
)
from forecast import (
    PRODUCT_WINDOW,
    SAFETY_DAYS,
    check,
    daily_demand,
    daily_history,
    order_quantity,
)
from season import RECHECK_DAYS, SeasonModel, decide, season_demand

# settings come from the .env file next to this one (never committed to git)
load_dotenv(Path(__file__).parent / ".env")
DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env")


def connect():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with connect() as db:
        db.execute((Path(__file__).parent / "schema.sql").read_text())
    yield


# everything needs a login unless it is listed here
PUBLIC = {"/", "/login"}


def require_login(request: Request):
    if request.url.path in PUBLIC:
        return
    token = request.cookies.get("session")
    user = None
    if token:
        with connect() as db:
            # each request pushes the sign-out time further on
            user = db.execute(
                """
                UPDATE sessions s SET expires_at = now() + make_interval(mins => %s)
                FROM users u
                WHERE s.token_hash = %s AND s.expires_at > now()
                  AND u.username = s.username AND u.active
                RETURNING u.username, u.role
                """,
                (IDLE_MINUTES, token_hash(token)),
            ).fetchone()
    if not user:
        raise HTTPException(401, "please sign in")
    request.state.user = user


def require_admin(request: Request):
    if request.state.user["role"] != "admin":
        raise HTTPException(403, "only an admin can do that")


app = FastAPI(
    title="Pharmacy ledger", lifespan=lifespan, dependencies=[Depends(require_login)]
)


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


@app.post("/login")
def login(form: Login, response: Response):
    name = form.username.strip().lower()
    token = None
    with connect() as db:
        user = db.execute(
            "SELECT *, COALESCE(locked_until > now(), FALSE) AS locked "
            "FROM users WHERE username = %s FOR UPDATE",
            (name,),
        ).fetchone()
        correct = password_matches(
            form.password, user["password_hash"] if user else DUMMY_HASH
        )
        if user and user["active"] and not user["locked"]:
            if correct:
                token = secrets.token_urlsafe(32)
                db.execute("UPDATE users SET failed = 0 WHERE username = %s", (name,))
                db.execute("DELETE FROM sessions WHERE expires_at <= now()")
                db.execute(
                    "INSERT INTO sessions VALUES (%s, %s, now() + make_interval(mins => %s))",
                    (token_hash(token), name, IDLE_MINUTES),
                )
            else:
                db.execute(
                    """
                    UPDATE users SET
                        failed = CASE WHEN failed + 1 >= %(max)s THEN 0 ELSE failed + 1 END,
                        locked_until = CASE WHEN failed + 1 >= %(max)s
                            THEN now() + make_interval(mins => %(mins)s) END
                    WHERE username = %(name)s
                    """,
                    {"max": MAX_FAILS, "mins": LOCK_MINUTES, "name": name},
                )
    # raised outside the block so the failed attempt stays recorded
    if not token:
        raise HTTPException(
            401, f"Wrong name or password. After {MAX_FAILS} tries, wait {LOCK_MINUTES} minutes."
        )
    response.set_cookie(
        "session",
        token,
        httponly=True,
        samesite="strict",
        secure=os.getenv("COOKIE_SECURE") == "1",  # set to 1 once on HTTPS
    )
    return {"username": name, "role": user["role"]}


@app.post("/logout")
def logout(request: Request, response: Response):
    with connect() as db:
        db.execute(
            "DELETE FROM sessions WHERE token_hash = %s",
            (token_hash(request.cookies["session"]),),
        )
    response.delete_cookie("session")
    return {"status": "signed out"}


@app.get("/me")
def me(request: Request):
    return request.state.user


@app.get("/activity", dependencies=[Depends(require_admin)])
def activity():
    with connect() as db:
        return db.execute(
            "SELECT recorded_at, occurred_at, recorded_by, drug, type, quantity "
            "FROM events ORDER BY id DESC LIMIT 100"
        ).fetchall()


class Event(BaseModel):
    event_id: str = Field(min_length=1, max_length=100)
    drug: str = Field(min_length=1, max_length=100)
    type: Literal["count", "receipt", "dispense"]
    quantity: int = Field(ge=0, le=1_000_000)
    occurred_at: AwareDatetime

    @model_validator(mode="after")
    def only_counts_can_be_zero(self):
        if self.type != "count" and self.quantity == 0:
            raise ValueError("quantity must be above 0")
        return self


@app.post("/events", status_code=201)
def add_event(event: Event, request: Request, response: Response):
    data = event.model_dump()
    user = request.state.user["username"]
    with connect() as db:
        inserted = db.execute(
            """
            INSERT INTO events (event_id, drug, type, quantity, occurred_at, recorded_by)
            VALUES (%(event_id)s, %(drug)s, %(type)s, %(quantity)s, %(occurred_at)s,
                    %(user)s)
            ON CONFLICT (event_id) DO NOTHING
            RETURNING id
            """,
            {**data, "user": user},
        ).fetchone()
        if inserted:
            return {"status": "saved"}

        old = db.execute(
            "SELECT event_id, drug, type, quantity, occurred_at "
            "FROM events WHERE event_id = %s",
            (event.event_id,),
        ).fetchone()

    if old != data:
        raise HTTPException(409, "event_id already used for a different event")
    response.status_code = 200
    return {"status": "duplicate"}


# stock = the latest physical count, plus receipts, minus dispenses since then
STOCK_SQL = """
WITH last_count AS (
    SELECT DISTINCT ON (drug) drug, quantity, occurred_at, id
    FROM events
    WHERE type = 'count'
    ORDER BY drug, occurred_at DESC, id DESC
)
SELECT e.drug,
       COALESCE(c.quantity, 0) + COALESCE(SUM(
           CASE e.type WHEN 'receipt' THEN e.quantity
                       WHEN 'dispense' THEN -e.quantity END
       ) FILTER (
           WHERE c.id IS NULL OR (e.occurred_at, e.id) > (c.occurred_at, c.id)
       ), 0) AS stock,
       c.occurred_at AS last_counted_at
FROM events e
LEFT JOIN last_count c USING (drug)
GROUP BY e.drug, c.quantity, c.occurred_at
ORDER BY e.drug
"""


@app.get("/stock")
def stock():
    with connect() as db:
        rows = db.execute(STOCK_SQL).fetchall()
    # never counted, or below zero, means the records can't be trusted
    for row in rows:
        row["needs_count"] = row["last_counted_at"] is None or row["stock"] < 0
    return rows


class Drug(BaseModel):
    lead_days: int = Field(ge=1, le=365)
    cushion_days: int | None = Field(default=None, ge=0, le=180)  # None = keep


class Order(BaseModel):
    order_id: str = Field(min_length=1, max_length=100)
    drug: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=1_000_000)
    ordered_on: date


@app.put("/drugs/{name}", dependencies=[Depends(require_admin)])
def set_drug(name: str, drug: Drug):
    with connect() as db:
        db.execute(
            """
            INSERT INTO drugs (drug, lead_days, cushion_days)
            VALUES (%(drug)s, %(lead)s, COALESCE(%(cushion)s::int, %(default)s))
            ON CONFLICT (drug) DO UPDATE SET
                lead_days = EXCLUDED.lead_days,
                cushion_days = COALESCE(%(cushion)s::int, drugs.cushion_days)
            """,
            {
                "drug": name,
                "lead": drug.lead_days,
                "cushion": drug.cushion_days,
                "default": SAFETY_DAYS,
            },
        )
    return {"status": "saved"}


@app.post("/orders", status_code=201)
def add_order(order: Order, request: Request, response: Response):
    data = order.model_dump()
    user = request.state.user["username"]
    with connect() as db:
        inserted = db.execute(
            "INSERT INTO orders (order_id, drug, quantity, ordered_on, ordered_by) "
            "VALUES (%(order_id)s, %(drug)s, %(quantity)s, %(ordered_on)s, %(user)s) "
            "ON CONFLICT (order_id) DO NOTHING RETURNING order_id",
            {**data, "user": user},
        ).fetchone()
        if inserted:
            return {"status": "saved"}
        old = db.execute(
            "SELECT order_id, drug, quantity, ordered_on FROM orders "
            "WHERE order_id = %s",
            (order.order_id,),
        ).fetchone()
    if old != data:
        raise HTTPException(409, "order_id already used for a different order")
    response.status_code = 200
    return {"status": "duplicate"}


@app.post("/orders/{order_id}/close")
def close_order(order_id: str, request: Request):
    """Call when the order has arrived (record a receipt too) or is cancelled."""
    with connect() as db:
        row = db.execute(
            "UPDATE orders SET closed = TRUE, closed_by = %s "
            "WHERE order_id = %s AND NOT closed RETURNING order_id",
            (request.state.user["username"], order_id),
        ).fetchone()
    if not row:
        raise HTTPException(404, "no such order")
    return {"status": "closed"}


def current_choice(histories, horizons, as_of):
    """The forecast method in use on as_of. Decided again every RECHECK_DAYS."""
    with connect() as db:
        row = db.execute(
            "SELECT * FROM forecast_choice WHERE decided_on <= %s "
            "ORDER BY decided_on DESC LIMIT 1",
            (as_of,),
        ).fetchone()
        if row and (as_of - row["decided_on"]).days < RECHECK_DAYS:
            return {**row, "decided_on": row["decided_on"].isoformat()}
        fresh = decide(histories, horizons, as_of)
        # only a real test is worth keeping; the quick "too little data" answer is not
        if fresh["evidence"] is not None:
            db.execute(
                "INSERT INTO forecast_choice (decided_on, method, reason, evidence, model) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (decided_on) DO NOTHING",
                (as_of, fresh["method"], fresh["reason"],
                 Jsonb(fresh["evidence"]), Jsonb(fresh["model"]) if fresh["model"] else None),
            )
    return fresh


@app.get("/alerts")
def alerts(as_of: date | None = None, show_all: bool = False):
    as_of = as_of or datetime.now(timezone.utc).date()
    with connect() as db:
        events = db.execute(
            "SELECT drug, (occurred_at AT TIME ZONE 'UTC')::date AS day, type, quantity "
            "FROM events ORDER BY occurred_at, id"
        ).fetchall()
        settings = {r["drug"]: r for r in db.execute("SELECT * FROM drugs")}
        orders = db.execute(
            "SELECT drug, MIN(ordered_on) AS ordered_on, SUM(quantity) AS quantity FROM orders "
            "WHERE NOT closed AND ordered_on <= %s GROUP BY drug",
            (as_of,),
        ).fetchall()
    open_orders = {r["drug"]: r for r in orders}

    by_drug = {}
    for e in events:
        if e["day"] <= as_of:
            by_drug.setdefault(e["drug"], []).append((e["day"], e["type"], e["quantity"]))

    histories = {d: (rows[0][0], daily_history(rows, as_of)) for d, rows in by_drug.items()}
    horizons = {d: settings[d]["lead_days"] + settings[d]["cushion_days"] for d in settings}
    # drugs nobody has recorded lately would only teach the model about silence
    usable = {
        d: h for d, h in histories.items()
        if d in horizons and (as_of - by_drug[d][-1][0]).days <= 7
    }
    choice = current_choice(usable, horizons, as_of)
    model = SeasonModel.from_json(choice["model"]) if choice["method"] == "season" else None

    results = []
    for drug, rows in sorted(by_drug.items()):
        history = histories[drug][1]
        stock = history[-1][1]
        demand, low_confidence = daily_demand(history, window=PRODUCT_WINDOW)
        result = {"drug": drug, "stock": stock, "action": "check", "reason": ""}

        # silence is not the same as no demand: never guess from missing records
        quiet = (as_of - rows[-1][0]).days
        if quiet > 7:
            result["reason"] = f"nothing recorded for {quiet} days"
        elif stock < 0 or not any(r[1] == "count" for r in rows):
            result["reason"] = "stock records can't be trusted, count the shelf"
        elif drug not in settings:
            result["reason"] = "delivery time not set"
        else:
            lead = settings[drug]["lead_days"]
            cushion = settings[drug]["cushion_days"]
            due, on_order = None, 0
            if drug in open_orders:
                arrives = open_orders[drug]["ordered_on"] + timedelta(days=lead)
                due = (arrives - as_of).days
                on_order = open_orders[drug]["quantity"]
            if model:
                demand = season_demand(model, drug, history, as_of, lead + cushion)
            action, days_left = check(stock, demand, lead, due, cushion)
            result["action"] = action
            if days_left is None:
                result["reason"] = "not enough usage to estimate"
            else:
                result["reason"] = (
                    f"about {days_left:.0f} days left at {demand:.1f} a day, "
                    f"delivery takes {lead}, cushion {cushion}"
                )
                if due is not None:
                    result["reason"] += f", order due in {due} days"
                result["days_left"] = round(days_left)
                # days without stock if a fresh order were placed today
                result["gap_days"] = max(0, round(lead - days_left))
                if action == "order":
                    result["order_quantity"] = order_quantity(
                        stock, demand, lead, cushion, on_order
                    )
            result["low_confidence"] = low_confidence
        if show_all or result["action"] != "ok":
            results.append(result)
    # most urgent first: biggest gap, then fewest days left
    rank = {"order": 0, "chase_order": 0, "check": 1, "ok": 2}
    results.sort(
        key=lambda r: (rank[r["action"]], -r.get("gap_days", 0), r.get("days_left", 0))
    )
    forecast = {k: choice[k] for k in ("method", "reason", "decided_on")}
    return {"as_of": as_of, "forecast": forecast, "alerts": results}


class Arrival(BaseModel):
    quantity: int = Field(gt=0, le=1_000_000)
    occurred_at: AwareDatetime


@app.post("/orders/{order_id}/receive")
def receive_order(order_id: str, arrival: Arrival, request: Request):
    """The order arrived: record the stock and close the order together."""
    with connect() as db:
        order = db.execute(
            "UPDATE orders SET closed = TRUE, closed_by = %s "
            "WHERE order_id = %s AND NOT closed RETURNING drug",
            (request.state.user["username"], order_id),
        ).fetchone()
        if not order:
            raise HTTPException(409, "no open order with that id")
        db.execute(
            "INSERT INTO events (event_id, drug, type, quantity, occurred_at, recorded_by) "
            "VALUES (%s, %s, 'receipt', %s, %s, %s)",
            (
                f"order-{order_id}",
                order["drug"],
                arrival.quantity,
                arrival.occurred_at,
                request.state.user["username"],
            ),
        )
    return {"status": "received"}


@app.get("/orders")
def open_orders_list():
    with connect() as db:
        return db.execute(
            "SELECT order_id, drug, quantity, ordered_on FROM orders "
            "WHERE NOT closed ORDER BY ordered_on, drug"
        ).fetchall()


@app.get("/drugs")
def list_drugs():
    with connect() as db:
        return db.execute("SELECT * FROM drugs ORDER BY drug").fetchall()


@app.get("/", include_in_schema=False)
def screen():
    return FileResponse(Path(__file__).parent / "index.html")