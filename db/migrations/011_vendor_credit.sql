-- Migration 011: prepaid credit ledger for direct-vendor CPC billing.
--
-- credit_balance_eur is a cached running total, kept in sync with
-- vendor_credit_transactions by the app (row-locked, same DB transaction
-- as the debit/top-up insert) — the ledger is the source of truth; the
-- balance column exists so every page that lists vendors doesn't need to
-- SUM() the ledger on every read.
-- paused_reason distinguishes an auto-pause from running out of credit
-- ('out_of_credit') from an admin manually deactivating a vendor for an
-- unrelated reason (is_active = FALSE, paused_reason NULL) — a top-up
-- should only auto-resume the former.
ALTER TABLE vendors ADD COLUMN IF NOT EXISTS credit_balance_eur NUMERIC(10,4) NOT NULL DEFAULT 0;
ALTER TABLE vendors ADD COLUMN IF NOT EXISTS paused_reason TEXT;

-- Append-only, same spirit as click_events — a vendor billing dispute
-- ("why is my balance what it is") should be answerable from here, not
-- from the current balance alone. click_event_id is set for a click_debit
-- row, NULL for a top_up (created_by holds the admin's email instead).
CREATE TABLE IF NOT EXISTS vendor_credit_transactions (
  id             BIGSERIAL PRIMARY KEY,
  vendor_id      INT NOT NULL REFERENCES vendors(id),
  amount_eur     NUMERIC(10,4) NOT NULL, -- positive = top-up, negative = click debit
  reason         TEXT NOT NULL,          -- 'top_up' | 'click_debit'
  click_event_id BIGINT REFERENCES click_events(id),
  created_by     TEXT,                   -- admin email for a top-up, NULL for an automated debit
  created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_vendor_credit_tx_vendor ON vendor_credit_transactions (vendor_id, created_at);
