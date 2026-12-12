"""Read-only: run the product-page indexing decision (same rules as lib/seoIndexing.js)
for a few real products and print how many sitemap URLs there will be. Writes nothing."""
from import_awin_feeds import connect

WHERE = """g.ean IS NOT NULL AND g.is_active = TRUE AND g.in_stock = TRUE AND g.price > 0
          AND g.image IS NOT NULL AND g.image <> '' AND v.is_active = TRUE"""
conn = connect()
cur = conn.cursor()
cur.execute(f"""
    WITH grp AS (
      SELECT g.ean, count(DISTINCT g.vendor_id) shops, min(g.id) primary_id, min(g.price) lo, max(g.price) hi,
             count(*) n
      FROM products g JOIN vendors v ON v.id = g.vendor_id
      WHERE {WHERE} GROUP BY g.ean
      HAVING count(DISTINCT g.vendor_id) >= 2 AND max(g.price) <= min(g.price) * 3
    )
    SELECT count(*), sum(n), count(*) FILTER (WHERE shops >= 3) FROM grp""")
pages, products, three = cur.fetchone()
print(f"sitemap would list {pages} canonical product pages; {products} product pages share them ({three} at 3+ shops)")
cur.execute(f"""
    WITH grp AS (
      SELECT g.ean, count(DISTINCT g.vendor_id) shops, min(g.id) primary_id, min(g.price) lo, max(g.price) hi
      FROM products g JOIN vendors v ON v.id = g.vendor_id
      WHERE {WHERE} GROUP BY g.ean
      HAVING count(DISTINCT g.vendor_id) >= 2 AND max(g.price) <= min(g.price) * 3
    )
    SELECT primary_id, shops, lo, hi, (SELECT title FROM products WHERE id = primary_id) FROM grp ORDER BY hi - lo DESC LIMIT 6""")
for pid, shops, lo, hi, title in cur.fetchall():
    print(f"  canonical /produkt/{pid}  {shops} shops  {float(lo):.2f}-{float(hi):.2f}  {title[:60]}")
conn.close()
