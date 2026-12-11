"""Read-only: how many product pages show a REAL multi-shop comparison (same EAN at
2+ shops, in stock, plausible prices), i.e. the pages that are worth letting Google
index. Writes nothing."""
from import_awin_feeds import connect

conn = connect()
cur = conn.cursor()
cur.execute("""
    WITH base AS (
      SELECT p.id, p.ean, p.vendor_id, p.price, p.title, p.image, v.name AS vendor
      FROM products p JOIN vendors v ON v.id = p.vendor_id
      WHERE p.is_active AND p.in_stock AND p.price > 0 AND p.ean IS NOT NULL
        AND v.is_active AND (p.image IS NOT NULL AND p.image <> '')
    ), g AS (
      SELECT ean, count(DISTINCT vendor_id) AS shops, min(price) AS lo, max(price) AS hi
      FROM base GROUP BY ean HAVING count(DISTINCT vendor_id) >= 2
    )
    SELECT count(DISTINCT g.ean), count(*) ,
           count(*) FILTER (WHERE g.hi <= g.lo * 3),
           count(DISTINCT g.ean) FILTER (WHERE g.shops >= 3),
           count(*) FILTER (WHERE g.hi > g.lo * 1.05 AND g.hi <= g.lo * 3)
    FROM g JOIN base b ON b.ean = g.ean
""")
eans, prods, plausible, eans3, with_spread = cur.fetchone()
print(f"EANs sold by 2+ shops: {eans}; product pages among them: {prods}")
print(f"  of which prices within 3x of each other (plausible): {plausible}")
print(f"  EANs at 3+ shops: {eans3}; pages with a real price difference (>5%): {with_spread}")
cur.execute("""
    WITH base AS (
      SELECT p.id, p.ean, p.vendor_id, p.price, p.title, v.name AS vendor
      FROM products p JOIN vendors v ON v.id = p.vendor_id
      WHERE p.is_active AND p.in_stock AND p.price > 0 AND p.ean IS NOT NULL AND v.is_active
        AND p.image IS NOT NULL AND p.image <> ''
    ), g AS (SELECT ean FROM base GROUP BY ean HAVING count(DISTINCT vendor_id) >= 2)
    SELECT b.vendor, count(*) FROM base b JOIN g ON g.ean = b.ean GROUP BY b.vendor ORDER BY 2 DESC LIMIT 12
""")
print("by shop:", ", ".join(f"{v} {n}" for v, n in cur.fetchall()))
cur.execute("""
    WITH base AS (
      SELECT p.id, p.ean, p.vendor_id, p.price, p.title, v.name AS vendor
      FROM products p JOIN vendors v ON v.id = p.vendor_id
      WHERE p.is_active AND p.in_stock AND p.price > 0 AND p.ean IS NOT NULL AND v.is_active
        AND p.image IS NOT NULL AND p.image <> ''
    )
    SELECT ean, count(DISTINCT vendor_id) s, min(price), max(price), min(title)
    FROM base GROUP BY ean HAVING count(DISTINCT vendor_id) >= 3 ORDER BY s DESC, max(price) DESC LIMIT 8
""")
for ean, s, lo, hi, t in cur.fetchall():
    print(f"  {s} shops {float(lo):>8.2f} - {float(hi):>8.2f}  {t[:70]}")
conn.close()
