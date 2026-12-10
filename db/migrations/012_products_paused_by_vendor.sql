-- Migration 012: products.paused_by_vendor
--
-- When a vendor is deactivated (admin toggle, soft delete, or an automatic
-- out-of-credit pause) all of its products are switched off with
-- is_active = FALSE -- every listing, search, product page, comparison box,
-- sitemap and newsletter query already hides inactive products. This flag
-- records WHICH products were switched off because of the vendor, so that
-- reactivating the vendor restores exactly those and never a product that
-- was deactivated for another reason (dead link, retired, hand-paused).
--
-- Constant default: no table rewrite. The partial index is empty until a
-- vendor is deactivated, so it stays tiny.
ALTER TABLE products ADD COLUMN IF NOT EXISTS paused_by_vendor BOOLEAN NOT NULL DEFAULT FALSE;
CREATE INDEX IF NOT EXISTS idx_products_paused_by_vendor ON products (vendor_id) WHERE paused_by_vendor;
