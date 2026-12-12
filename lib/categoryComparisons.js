// "Aktuelle Preisvergleiche" block on a category page: products of this category
// (incl. subcategories) that are sold by two or more shops at plausible prices,
// biggest price difference first. Gives Google a crawl path to the indexable
// comparison pages (see lib/seoIndexing.js) and tells shoppers where comparing pays.
import { query } from "@/lib/db";
import { COMPARABLE_WHERE, MIN_SHOPS, MAX_PRICE_RATIO } from "@/lib/seoIndexing";

export async function getCategoryComparisons(catIds, limit = 12) {
  const res = await query(
    `SELECT min(p.id) AS id, min(p.title) AS title, min(p.price) AS lo, max(p.price) AS hi,
            count(DISTINCT p.vendor_id)::int AS shops
     FROM products p JOIN vendors v ON v.id = p.vendor_id
     WHERE ${COMPARABLE_WHERE} AND p.category_id = ANY($1)
     GROUP BY p.ean
     HAVING count(DISTINCT p.vendor_id) >= ${MIN_SHOPS} AND max(p.price) <= min(p.price) * ${MAX_PRICE_RATIO}
     ORDER BY (max(p.price) - min(p.price)) DESC
     LIMIT $2`,
    [catIds, limit]
  );
  return res.rows.map((r) => ({ id: r.id, title: r.title, lo: parseFloat(r.lo), hi: parseFloat(r.hi), shops: r.shops }));
}
