-- Migration 009: vendors.source — AWIN/network vs. direct-CPC vendor
--
-- Free text on purpose, no CHECK/ENUM: new networks (belboon, webgains, ...)
-- just get added as a new string from the admin UI, never a migration.
-- The one rule that matters everywhere this is read: source = 'direct' is
-- the only value that is ever billed or has its credit touched. Everything
-- else is a network's own affiliate link — that network tracks and pays
-- commission off its own ledger, not ours.
--
-- Every vendor onboarded so far came in through an AWIN feed, a hand import,
-- or a Shopify/JSON-LD scrape — none of them a real negotiated CPC deal —
-- so the backfill is 'awin' for all of them. No vendor is 'direct' yet;
-- that only happens as an explicit admin step once a real deal exists.
ALTER TABLE vendors ADD COLUMN IF NOT EXISTS source VARCHAR(50) NOT NULL DEFAULT 'awin';
UPDATE vendors SET source = 'awin' WHERE source IS NULL;
