// lib/staleHistory.js
// 0815 DE and Contorion DE were not refreshed between mid-August and
// 2026-12-05, so their history from that period recorded outdated prices. It
// stays in the database but is not shown or used for price badges.
// Safe to delete from 2027-01-06, when the 30-day window has moved past it.
const FIRST_TRUSTED_DAY = "2026-12-06";

// SQL condition for a price_history row; `h` is that table's name or alias.
export const trustedHistory = (h) => `(${h}.recorded_at >= DATE '${FIRST_TRUSTED_DAY}'
  OR NOT EXISTS (SELECT 1 FROM products sp JOIN vendors sv ON sv.id = sp.vendor_id
                 WHERE sp.id = ${h}.product_id AND sv.name IN ('0815 DE', 'Contorion DE')))`;
