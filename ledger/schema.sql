CREATE TABLE IF NOT EXISTS events (
    id           BIGSERIAL PRIMARY KEY,
    event_id     TEXT        NOT NULL UNIQUE,
    drug         TEXT        NOT NULL,
    type         TEXT        NOT NULL CHECK (type IN ('count', 'receipt', 'dispense')),
    quantity     INTEGER     NOT NULL CHECK (quantity >= 0),
    occurred_at  TIMESTAMPTZ NOT NULL,
    recorded_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS events_drug_time ON events (drug, occurred_at, id);

-- the ledger is append-only: mistakes are fixed with a new count, not by editing
CREATE OR REPLACE FUNCTION no_changes() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'events are append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS events_append_only ON events;
CREATE TRIGGER events_append_only
    BEFORE UPDATE OR DELETE ON events
    FOR EACH ROW EXECUTE FUNCTION no_changes();

CREATE TABLE IF NOT EXISTS drugs (
    drug       TEXT PRIMARY KEY,
    lead_days  INTEGER NOT NULL CHECK (lead_days > 0)
);

CREATE TABLE IF NOT EXISTS orders (
    order_id    TEXT PRIMARY KEY,
    drug        TEXT    NOT NULL,
    quantity    INTEGER NOT NULL CHECK (quantity > 0),
    ordered_on  DATE    NOT NULL,
    closed      BOOLEAN NOT NULL DEFAULT FALSE
);

ALTER TABLE drugs ADD COLUMN IF NOT EXISTS
    cushion_days INTEGER NOT NULL DEFAULT 7 CHECK (cushion_days >= 0);

CREATE TABLE IF NOT EXISTS users (
    username      TEXT PRIMARY KEY,
    password_hash TEXT        NOT NULL,
    role          TEXT        NOT NULL CHECK (role IN ('admin', 'staff')),
    active        BOOLEAN     NOT NULL DEFAULT TRUE,
    failed        INTEGER     NOT NULL DEFAULT 0,
    locked_until  TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    username    TEXT        NOT NULL REFERENCES users,
    expires_at  TIMESTAMPTZ NOT NULL
);

-- who did it (empty for entries made before logins existed)
ALTER TABLE events ADD COLUMN IF NOT EXISTS recorded_by TEXT;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS ordered_by TEXT;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS closed_by TEXT;

-- which forecast method the alerts use, and the evidence for it
CREATE TABLE IF NOT EXISTS forecast_choice (
    decided_on  DATE PRIMARY KEY,
    method      TEXT  NOT NULL CHECK (method IN ('average', 'season')),
    reason      TEXT  NOT NULL,
    evidence    JSONB,
    model       JSONB
);