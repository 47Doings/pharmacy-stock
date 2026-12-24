# Pharmacy stock

An early-warning system for pharmacy stock. It answers one question: **which drugs will run out before a new order can arrive?**

A pharmacist sees a list like this, most urgent first:

> **Zinc tablets**: order 1,004. 3 days left, delivery takes 14.

The forecast behind it is a 56-day average. When a pharmacy has at least 2 years of records, the system also trains a season-aware model and uses it **only if it beats the average on that pharmacy's own recent months**. The screen always says which method is in use and why.

> **Status: a working prototype, tested on simulated data only.** It has not been used in a real pharmacy. See [Not ready for real use yet](#not-ready-for-real-use-yet).

## What it does

- **Ledger.** Every dispense, delivery and shelf count is an event. Events can't be edited or deleted, and sending the same event twice (a retry after a network drop) saves it once.
- **Stock.** Last shelf count, plus receipts, minus dispenses since then. A drug that was never counted, or has gone negative, is flagged "count it".
- **Alerts.** For each drug: days of stock left, against delivery time plus a cushion you set per drug. Each alert says how many packs to order and how many days you would be without it even if you order today.
- **Orders.** Mark an alert as ordered. The system then knows an order is on the way, and says "chase the order" if it will arrive too late.
- **Logins.** Staff can record, order and receive. Admins can also add drugs, change delivery times and cushions, and see who recorded what.
- **Screen.** Alerts, Record (keyboard-only entry for a counter computer), Stock, and Activity for admins.

## How the forecast works

**Demand** is the average dispensed per day over the last 56 days, **counting only days the drug was on the shelf**. A day that ended with nothing left only shows the least people wanted, and including it would make demand look lower exactly when stock is short.

**Which forecast is used** is decided by `decide()` in `ledger/season.py`:

1. Under 2 years of records: use the average. There isn't enough to learn from or to test.
2. Otherwise, train the season model on everything **before the last 180 days**.
3. Every week of those 180 days, forecast demand over the coming delivery period with both methods and compare with what was really dispensed.
4. The model is used only if it is at least **5% closer** overall and beats the average on most drugs that show a seasonal pattern.
5. If it wins, it is retrained on all records. The decision, with its evidence, is saved and re-checked every 30 days.

The season model learns one yearly shape shared by all drugs in the pharmacy, then how strongly each drug follows it. It adjusts a drug's recent level by how the season is about to change.

## Results (simulated data)

`select_test.py final` simulates 40 pharmacies the models never influenced. Each pharmacy's records are split: the selector sees the earlier years, and all three forecasters then order for the next unseen year. Short days (days a drug ran out), compared at the same average stock level:

| Situation | 56-day average | Season model always | Selected by the system |
|---|---|---|---|
| Seasonal drugs, 2 years of records | 73.7 | 73.9 | 72.3 |
| Seasonal drugs, 5 years of records | 75.2 | 70.8 | 70.9 |
| No seasonal drugs, 5 years of records | 60.3 | 65.7 | 60.3 |

- With 5 years of records, the selector gets the model's gain (about 6% fewer short days).
- Where there is no seasonality, it never picks the model, which would have done worse.
- With 2 years, the model and the average are level. The selector's small lead there is probably luck.

Other findings from the experiments:

- Skipping empty days when averaging cut short days from 396 to 316 over 3 simulated years, at the cost of holding about 13% more stock (`backtest.py`).
- A LightGBM model (`model.py`) lost to the plain average at the same stock level, so it is not used.

I built the seasons and spikes into the simulator, so these numbers show the mechanism working, not how a real pharmacy will behave.

## Setup

You need Python 3 and Docker.

```
pharmacy-stock/
├── simulator.py          makes fake pharmacy records
└── ledger/               the app
```

**1. Make the fake records** (from the project folder)

```
python simulator.py
```

It should print `10572 events written`. This creates `events.csv` and `truth.csv`.

**2. Set up the app** (from `ledger/`)

```
python -m venv .venv
.venv\Scripts\Activate.ps1          # Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env              # Mac/Linux: cp .env.example .env
```

Edit `.env` and set your own password in **both** lines:

```
POSTGRES_PASSWORD=your-password
DATABASE_URL=postgresql://pharmacy:your-password@127.0.0.1:15432/pharmacy
COOKIE_SECURE=0
```

Postgres only reads the password the first time its data folder is created. If you change it later, either change it inside the database or run `docker compose down -v` (this **deletes the data**) and start again.

**3. Start the database, create an admin, start the server**

```
docker compose up -d
python create_user.py yourname admin
uvicorn main:app
```

Passwords need at least 10 characters. Nothing shows on screen as you type them.

**4. Load the fake records** (second terminal, venv active, in `ledger/`)

```
python load_events.py
python set_drugs.py
```

Both ask for your name and password. The first takes about a minute and ends with `{'saved': 10572}`. Running it again changes nothing and reports duplicates. `set_drugs.py` needs an admin.

**5. Open http://127.0.0.1:8000** and sign in.

The fake records run from 1 January 2023 to 30 December 2025. Set **Practice date** (bottom of the side menu) to **30 December 2025**. Without it the app thinks nothing has been recorded for a year and says so.

Try 30 June 2025 to see the system keep the plain average, then go back to 30 December 2025 to see it switch to the season model.

Add more users with `python create_user.py kofi staff`. Switch one off with `python create_user.py kofi off`.

## Experiments

Run these from `ledger/`. They need `../simulator.py`, and `numpy`.

| Command | What it does |
|---|---|
| `python backtest.py` | Compares averaging methods over 3 simulated years |
| `python select_test.py tune` / `final` | Tests the self-selecting forecast on simulated pharmacies |
| `python experiment.py tune` / `final` | The earlier comparison of forecasting methods |
| `python model.py` | LightGBM against the average. Needs `pip install -r requirements-model.txt` |

## Main API endpoints

| Endpoint | Who | What |
|---|---|---|
| `POST /login`, `POST /logout`, `GET /me` | everyone | Sign in and out |
| `GET /alerts?as_of=YYYY-MM-DD` | signed in | What to order, with the forecast method in use |
| `GET /stock` | signed in | Stock for each drug |
| `POST /events` | signed in | Record a dispense, receipt or count |
| `POST /orders`, `POST /orders/{id}/receive` | signed in | Place an order, mark it arrived |
| `PUT /drugs/{name}` | admin | Set delivery time and cushion |
| `GET /activity` | admin | The last 100 entries and who made them |

`http://127.0.0.1:8000/docs` lists everything and lets you try it.

## Not ready for real use yet

- **Only simulated data.** The forecast has never met a real pharmacy.
- **No HTTPS.** Set `COOKIE_SECURE=1` once it is served over HTTPS.
- **No backups**, and the database password and settings need proper handling for a deployment.
- **No expiry dates or batches.** An expired pack still counts as stock.
- **No corrections** beyond recording a new shelf count. Staff can record a count, so check the activity log.
- **No offline mode.** Recording needs the server running.
- **No importing** from whatever a pharmacy already uses.
- **Shortages caused by money or an empty supplier** can't be fixed by a warning, only seen earlier.

## Ideas for later

- Expiry dates and batches
- Offline recording
- Importing a pharmacy's existing records
- Re-testing the season model on real records, and keeping it only if it wins