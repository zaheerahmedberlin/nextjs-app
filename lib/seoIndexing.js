// Which product pages are worth Google's index.
//
// Product pages were set to noindex in 2026-09 (500k near-identical pages
// froze Google's crawl). The pages that DO have something to offer are the ones
// where the same product (same EAN) is sold by two or more shops: a real price
// comparison. Only those are indexable, and only ONE page per product: every other
// copy of the same EAN carries a canonical to it, so the shops' copies do not
// compete with each other.
//
// A product qualifies when, among active, in-stock products with an image at active
// vendors, its EAN is offered by at least MIN_SHOPS different shops and the prices
// are plausible (highest <= MAX_PRICE_RATIO x lowest, the same guard the comparison
// box uses). The canonical page is the one with the lowest product id -- stable,
// unlike "the cheapest", which would flip the canonical whenever prices move.
import { query } from "@/lib/db";

export const MIN_SHOPS = 2;
export const MAX_PRICE_RATIO = 3;

// SQL shared with the sitemap (app/sitemap.js): products usable in a comparison.
export const COMPARABLE_WHERE = `
  p.ean IS NOT NULL AND p.is_active = TRUE AND p.in_stock = TRUE AND p.price > 0
  AND p.image IS NOT NULL AND p.image <> '' AND v.is_active = TRUE`;

// -> { index, canonicalId, shops, lo, hi }   (index false when it does not qualify)
export async function getIndexingDecision(productId) {
  const none = { index: false, canonicalId: productId, shops: 0, lo: null, hi: null };
  const res = await query(
    `SELECT count(DISTINCT g.vendor_id)::int AS shops, min(g.id) AS primary_id,
            min(g.price) AS lo, max(g.price) AS hi,
            bool_or(g.id = $1) AS self_in_group
     FROM products me
     JOIN products g ON g.ean = me.ean
     JOIN vendors v ON v.id = g.vendor_id
     WHERE me.id = $1 AND me.ean IS NOT NULL
       AND ${COMPARABLE_WHERE.replace(/\bp\./g, "g.")}`,
    [productId]
  );
  const r = res.rows[0];
  if (!r || !r.shops || !r.self_in_group) return none; // this page itself is not part of a comparable group
  const lo = parseFloat(r.lo), hi = parseFloat(r.hi);
  if (r.shops < MIN_SHOPS || !(lo > 0) || hi > lo * MAX_PRICE_RATIO) return none;
  return { index: true, canonicalId: Number(r.primary_id), shops: r.shops, lo, hi };
}
