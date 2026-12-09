-- Migration 010: click_events documentation catch-up + billing columns
--
-- click_events has existed in production since the coupon system (see
-- 005_coupons.sql's comment) but was never given its own CREATE TABLE
-- migration — this is IF NOT EXISTS purely to document the real shape for
-- a fresh DB; it changes nothing on an existing production table.
CREATE TABLE IF NOT EXISTS click_events (
  id          BIGSERIAL PRIMARY KEY,
  product_id  BIGINT REFERENCES products(id),
  vendor_id   INT REFERENCES vendors(id),
  product_url TEXT,
  ip_hash     TEXT,
  user_agent  TEXT,
  clicked_at  TIMESTAMPTZ DEFAULT NOW()
);

-- is_billable: whether this click counts toward a direct vendor's credit.
-- Always FALSE/NULL for network (AWIN etc.) vendors — they're never billed
-- off this table — and for a direct-vendor click that failed the dedupe
-- or bot-user-agent check. The row itself is never dropped either way, so
-- a billing dispute can always be answered from the raw data instead of
-- "trust us, we filtered it."
-- charged_rate_eur: the vendor's billing_rate at the moment of this click,
-- snapshotted onto the row — so a later rate change doesn't retroactively
-- change what an old click was charged.
ALTER TABLE click_events ADD COLUMN IF NOT EXISTS is_billable      BOOLEAN DEFAULT FALSE;
ALTER TABLE click_events ADD COLUMN IF NOT EXISTS charged_rate_eur NUMERIC(10,4);

-- Dedupe lookup (same vendor+product+visitor within a short window) and the
-- purge job's age scan both filter on these columns — without an index each
-- is a full table scan, which only gets worse as click_events grows.
CREATE INDEX IF NOT EXISTS idx_click_events_dedupe ON click_events (vendor_id, product_id, ip_hash, clicked_at);
CREATE INDEX IF NOT EXISTS idx_click_events_clicked_at ON click_events (clicked_at);
