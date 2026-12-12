// app/sitemap.js — dynamically built from real DB data. Served directly at
// the standard /sitemap.xml by Next.js's file convention.
//
// Simplified 2026-09-20 from a 27-file split (app/sitemap-index/route.js +
// generateSitemaps() chunking into /sitemap/0.xml.../26.xml) back down to
// this single file. That split existed only because of Google's 50,000-
// URL-per-file cap, which mattered when the sitemap carried ~505,000
// individual /produkt/ pages. Those are now noindex and removed from the
// sitemap entirely (see the "noindex all product pages" commit) — with
// only ~270 category + static URLs left, a single file is standard,
// simpler, and won't approach the cap for a very long time even as the
// catalog grows. Old /sitemap/0.xml.../26.xml URLs (and the sitemap-index
// route) are gone; robots.js now points only at /sitemap.xml.
import { query } from "@/lib/db";
import { buildCategoryTree } from "@/lib/categoryTree";
import { COMPARABLE_WHERE, MIN_SHOPS, MAX_PRICE_RATIO } from "@/lib/seoIndexing";

const BASE_URL = "https://www.preisgucken.de";

export const revalidate = 3600; // regenerate hourly so new categories appear without a deploy

export default async function sitemap() {
  // Audited 2026-09-20 against the real app/ directory (find app -maxdepth
  // 2 -name "page.jsx") after a user question about the sitemap's page
  // count exposed that 5 real, live, index/follow pages had never been in
  // this list at all: agb, cookie-einstellungen, gutscheine,
  // affiliate-programm, and haendler-registrierung (the vendor
  // registration page) — all verified 200 + "index, follow" before adding.
  // Every page under app/ that isn't kategorie/produkt/api/admin/vendor
  // should be listed here; re-run that find command to check for drift if
  // new top-level pages get added later.
  const staticPages = [
    { url: BASE_URL,                                  lastModified: new Date(), changeFrequency: "daily",   priority: 1.0 },
    { url: `${BASE_URL}/ueber-uns`,                   lastModified: new Date(), changeFrequency: "monthly", priority: 0.5 },
    { url: `${BASE_URL}/so-funktioniert-es`,          lastModified: new Date(), changeFrequency: "monthly", priority: 0.6 },
    { url: `${BASE_URL}/kategorien`,                   lastModified: new Date(), changeFrequency: "daily",   priority: 0.7 },
    { url: `${BASE_URL}/gutscheine`,                  lastModified: new Date(), changeFrequency: "weekly",  priority: 0.6 },
    { url: `${BASE_URL}/affiliate-programm`,          lastModified: new Date(), changeFrequency: "monthly", priority: 0.4 },
    { url: `${BASE_URL}/haendler-registrierung`,      lastModified: new Date(), changeFrequency: "monthly", priority: 0.4 },
    { url: `${BASE_URL}/kontakt`,                     lastModified: new Date(), changeFrequency: "yearly",  priority: 0.4 },
    { url: `${BASE_URL}/impressum`,                   lastModified: new Date(), changeFrequency: "yearly",  priority: 0.3 },
    { url: `${BASE_URL}/datenschutz`,                 lastModified: new Date(), changeFrequency: "yearly",  priority: 0.3 },
    { url: `${BASE_URL}/agb`,                         lastModified: new Date(), changeFrequency: "yearly",  priority: 0.3 },
    { url: `${BASE_URL}/cookie-einstellungen`,        lastModified: new Date(), changeFrequency: "yearly",  priority: 0.3 },
  ];

  // Note: intentionally not wrapped in try/catch — a DB failure here must
  // throw so Next.js's ISR keeps serving the last known-good cached sitemap
  // instead of caching an incomplete one (missing all category URLs) for
  // the next revalidate window.
  // Only categories that really list products (own + all descendants + linked
  // categories, in stock). About 100 active categories were empty parents or
  // leftovers: listing them in the sitemap sends Google to pages with no
  // content, which reads as thin/soft-404 pages and drags down the whole set.
  const categoryRes = await query(
    `SELECT c.id, c.slug, c.parent_id, c.sort_order,
            COUNT(p.id)::int AS own_count, MAX(p.updated_at) AS last_updated
     FROM categories c
     LEFT JOIN products p ON p.category_id = c.id AND p.is_active = TRUE AND p.in_stock = TRUE
     WHERE c.is_active = TRUE AND c.slug != 'sonstiges'
     GROUP BY c.id, c.slug, c.parent_id, c.sort_order
     ORDER BY c.sort_order`
  );
  const linkRes = await query(`SELECT category_id, linked_category_id FROM category_links`);
  const rolled = new Map(); // id -> product count including all descendants
  const walk = (nodes) => nodes.forEach((n) => { rolled.set(n.id, n.productCount); walk(n.children); });
  walk(buildCategoryTree(categoryRes.rows.map((r) => ({ id: r.id, parentId: r.parent_id, productCount: r.own_count }))));
  const linkedExtra = new Map();
  for (const l of linkRes.rows) linkedExtra.set(l.category_id, (linkedExtra.get(l.category_id) || 0) + (rolled.get(l.linked_category_id) || 0));
  categoryRes.rows = categoryRes.rows.filter((r) => (rolled.get(r.id) || 0) + (linkedExtra.get(r.id) || 0) > 0);
  const categoryPages = categoryRes.rows.map((r) => ({
    url:             `${BASE_URL}/kategorie/${r.slug}`,
    lastModified:    r.last_updated ? new Date(r.last_updated) : new Date(),
    changeFrequency: "daily",
    priority:        0.8,
  }));

  // Product pages with a real multi-shop comparison: one canonical page per
  // product (lowest id of the EAN group), see lib/seoIndexing.js. Capped well
  // below the 50,000-URL file limit. A failure here must not cost the category
  // URLs, so it falls back to none.
  let productPages = [];
  try {
    const prodRes = await query(
      `SELECT min(p.id) AS id, max(p.updated_at) AS last_updated
       FROM products p JOIN vendors v ON v.id = p.vendor_id
       WHERE ${COMPARABLE_WHERE}
       GROUP BY p.ean
       HAVING count(DISTINCT p.vendor_id) >= ${MIN_SHOPS} AND max(p.price) <= min(p.price) * ${MAX_PRICE_RATIO}
       ORDER BY max(p.updated_at) DESC
       LIMIT 45000`
    );
    productPages = prodRes.rows.map((r) => ({
      url:             `${BASE_URL}/produkt/${r.id}`,
      lastModified:    r.last_updated ? new Date(r.last_updated) : new Date(),
      changeFrequency: "daily",
      priority:        0.5,
    }));
  } catch (e) {
    console.error("sitemap: product comparison pages skipped:", e.message);
  }

  return [...staticPages, ...categoryPages, ...productPages];
}
