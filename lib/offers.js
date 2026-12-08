import { query } from "@/lib/db";

// Offer comparison by EAN: the same product (same EAN) at other shops.
// Only shows a plausible match. A shop sometimes reuses an EAN for another
// pack size or a bundle, which shows up as a price far from the others.
export const MAX_PRICE_RATIO = 3;
export const MAX_OFFERS = 6;

// Pure helper (no DB), so it can be tested on its own.
// `others` = rows {id, vendor, price, ...} from other shops, in stock.
export function pickComparableOffers(price, others) {
  const own = parseFloat(price);
  if (!(own > 0)) return [];
  const best = new Map(); // one offer per shop: the cheapest
  for (const o of others) {
    const p = parseFloat(o.price);
    if (!(p > 0)) continue;
    if (p > own * MAX_PRICE_RATIO || p < own / MAX_PRICE_RATIO) continue;
    const prev = best.get(o.vendor);
    if (!prev || p < parseFloat(prev.price)) best.set(o.vendor, o);
  }
  return [...best.values()]
    .sort((a, b) => parseFloat(a.price) - parseFloat(b.price))
    .slice(0, MAX_OFFERS);
}

export async function getOtherOffers(product) {
  if (!product.ean) return [];
  const result = await query(
    `SELECT p.id, p.title, p.price, p.url, p.updated_at, v.name AS vendor, v.source AS vendor_source
     FROM products p
     JOIN vendors v ON v.id = p.vendor_id
     WHERE p.ean = $1
       AND p.id <> $2
       AND p.vendor_id IS DISTINCT FROM (SELECT vendor_id FROM products WHERE id = $2)
       AND p.is_active = TRUE
       AND p.in_stock = TRUE
       AND p.price > 0
     LIMIT 50`,
    [product.ean, product.id]
  );
  return pickComparableOffers(product.price, result.rows);
}
