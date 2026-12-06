"""Applies the euro prices of the Tsarbomba EU storefront (tsarbomba.com/en-de)
to the stored Tsarbomba products.

Why: the AWIN feed that keeps Tsarbomba up to date labels its prices USD. For
~93% of products the euro storefront shows the same number, but a few differ
(2026-12-06: tb8218d 2,099.99 EUR vs 2,190.99 in the feed). Shopify blocks the
server's address, so a GitHub runner fetches the storefront JSON
(.github/workflows/tsarbomba_eur_prices.yml, right after the nightly sync) and
pipes a small JSON ({"products": [{"handle", "price"}, ...]}) into this script.

Only the price of products already on the site changes; matched by product
handle against the stored affiliate link. Guards: the payload must match at
least half of the stored active products, and a price more than 30% away from
the current one is reported and skipped.
"""
import json
import re
import sys
import urllib.parse

from import_awin_feeds import connect, flush_redis_cache

VENDOR = "Tsarbomba"
MAX_MOVE = 0.30


def handle_of(url):
    m = re.search(r"ued=([^&]+)", url or "")
    page = urllib.parse.unquote(m.group(1)) if m else (url or "")
    return re.sub(r"[?#].*$", "", page).rstrip("/").rsplit("/", 1)[-1]


def main():
    try:
        payload = json.load(sys.stdin)
        eur = {p["handle"]: float(p["price"]) for p in payload["products"] if float(p["price"]) > 0}
    except Exception as e:
        sys.exit(f"bad input on stdin: {e}")

    conn = connect()
    conn.autocommit = False
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM vendors WHERE name = %s", (VENDOR,))
        row = cur.fetchone()
        if not row:
            sys.exit(f"vendor {VENDOR} not found")
        cur.execute("SELECT id, url, price, title FROM products WHERE vendor_id = %s AND is_active", (row[0],))
        stored = cur.fetchall()
        matched = [(i, float(p), eur[handle_of(u)], t) for i, u, p, t in stored if handle_of(u) in eur]
        print(f"{len(eur)} euro prices received; {len(stored)} active stored products, {len(matched)} matched by handle")
        if len(matched) < 0.5 * max(1, len(stored)):
            sys.exit("fewer than half of the stored products matched - looks like wrong data, nothing changed")
        changed = skipped = 0
        for pid, old, new, title in matched:
            if abs(new - old) < 0.005:
                continue
            if abs(new - old) > MAX_MOVE * old:
                print(f"  SKIPPED (more than {int(MAX_MOVE * 100)}% away): {title[:50]} {old:.2f} -> {new:.2f}")
                skipped += 1
                continue
            cur.execute("""UPDATE products SET price = %s, updated_at = now(),
                               old_price = CASE WHEN old_price IS NOT NULL AND old_price <= %s THEN NULL ELSE old_price END
                           WHERE id = %s""", (new, new, pid))
            print(f"  {title[:50]}: {old:.2f} -> {new:.2f}")
            changed += 1
        conn.commit()
        print(f"{changed} prices changed, {skipped} skipped, {len(matched) - changed - skipped} already equal")
    conn.close()
    if changed:
        flush_redis_cache()


if __name__ == "__main__":
    main()
