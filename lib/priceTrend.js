// lib/priceTrend.js
// Which price hint (if any) a product earns from its last 30 days of history.
// min/max cover the days *before* today and are null when there is too little
// history (see the price_30d_min/max subqueries).
//   "low"    — at or below the 30-day low, and it really was more expensive
//   "stable" — never moved; calling that a "lowest price" would be misleading
export function priceTrend(price, min, max) {
  if (price == null || min == null || max == null) return null;
  const p = parseFloat(price), lo = parseFloat(min), hi = parseFloat(max);
  if (p <= lo && hi > p) return "low";
  if (p === lo && p === hi) return "stable";
  return null;
}
