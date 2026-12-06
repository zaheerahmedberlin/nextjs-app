#!/usr/bin/env python3
"""
Daily refresh for Tsarbomba and Sparkle GmbH (Shopify shops accepted on AWIN).

Until 2026-12 this read each shop's public Shopify /products.json. Since
2026-12-03 Shopify answers every JSON request from the server with HTTP 429
(an address-level limit; the same URLs work from a laptop, and no header, path
or retry helps -- see the shopify-probe job). So the data now comes from the
shops' AWIN product feeds (Darwin format, refreshed daily by AWIN).

Feed rows are per VARIANT; the site keeps ONE listing per product page. Rows
are grouped by product page (link without ?variant=) and matched to the stored
products by the same affiliate link the Shopify version wrote
(awin1.com/cread.php?...&ued=<product page>), so existing products are updated
in place. Price and stock come from the first in-stock variant; a product is in
stock if any variant is. Existing titles, descriptions, images and categories
are left alone; new products get them from the feed.

--dry-run          do everything in a transaction that is rolled back: prints what
                   would be inserted/updated/retired, writes nothing
--retire-missing   also mark active in-stock products whose page is no longer in
                   the feed out of stock (hidden from lists, row stays; with
                   --apply it writes, otherwise it only reports)
"""
import argparse
import csv
import gzip
import html
import io
import os
import re
import sys
import urllib.parse
import urllib.request

import psycopg2

from import_awin_feeds import flush_redis_cache

DATABASE_URL = os.environ.get("RAILWAY_DATABASE_URL") or os.environ.get("DATABASE_URL")
AWIN_AFFID = 2988023
FEED_URL = "https://ui.awin.com/productdata-darwin-download/publisher/2988023/{key}/1/feed/{fid}.csv.gz"


def connect():
    return psycopg2.connect(
        DATABASE_URL,
        keepalives=1,
        keepalives_idle=60,
        keepalives_interval=10,
        keepalives_count=5,
        connect_timeout=30,
    )


def affiliate_url(awin_mid, product_url):
    encoded = urllib.parse.quote(product_url, safe="")
    return f"https://www.awin1.com/cread.php?awinmid={awin_mid}&awinaffid={AWIN_AFFID}&ued={encoded}"


# ── Feed rows -> one product per product page ───────────────────────────────
def parse_price(value):
    """'389.99 USD' -> 389.99; anything unusable -> 0.0"""
    try:
        return float((value or "").split()[0])
    except (ValueError, IndexError):
        return 0.0


def page_of(link):
    """Product page URL without the ?variant=... part."""
    return re.sub(r"[?#].*$", "", (link or "").strip())


def base_title(titles):
    """Feed titles are '<product title> - <variant>'. Product title = what all
    variants share before their last ' - '."""
    stripped = [t.rsplit(" - ", 1)[0] if " - " in t else t for t in titles]
    first = stripped[0]
    return first if all(s == first for s in stripped) else min(stripped, key=len)


def group_products(rows):
    """Feed rows (feed order) -> list of products, one per product page."""
    pages = {}
    for r in rows:
        page = page_of(r.get("link"))
        if page:
            pages.setdefault(page, []).append(r)
    products = []
    for page, variants in pages.items():
        handle = page.rstrip("/").rsplit("/", 1)[-1]
        in_stock_rows = [v for v in variants if (v.get("availability") or "").strip() == "in_stock"]
        chosen = in_stock_rows[0] if in_stock_rows else variants[0]
        products.append({
            "page": page,
            "handle": handle,
            "title": html.unescape(base_title([(v.get("title") or "").strip() for v in variants])),
            "description": html.unescape((chosen.get("description") or "").strip()),
            "image": (chosen.get("image_link") or "").strip(),
            "price": parse_price(chosen.get("price")),
            "in_stock": bool(in_stock_rows),
            "category_text": (variants[0].get("google_product_category") or "").strip(),
        })
    return products


def download_feed(feed_id, key):
    url = FEED_URL.format(key=key, fid=feed_id)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
    except Exception as e:
        raise RuntimeError(f"feed {feed_id} download failed: {str(e).replace(key, '***')}") from None
    try:
        text = gzip.decompress(raw).decode("utf-8-sig", "replace")
    except Exception:
        text = raw.decode("utf-8-sig", "replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "link" not in rows[0] or "title" not in rows[0]:
        raise RuntimeError(f"feed {feed_id} has no usable rows/columns")
    return rows


# ── Tsarbomba — single category, no product_type taxonomy ──────────────────
def tsarbomba_category(_product):
    return 79  # Uhren

def tsarbomba_skip(product):
    t = product["title"].lower()
    # Payment links are checkout helpers, "for display only" items are not for sale.
    return "payment link" in t or "for display only" in t


# ── Sparkle GmbH — Schmuck subtree keyed by AWIN's google_product_category ──
SPARKLE_CATEGORY_WORDS = [  # (word in category text, category id)
    ("earring", 81), ("necklace", 82), ("bracelet", 83),
    ("ring", 84), ("anklet", 85), ("jewellery sets", 86),
]

def sparkle_category(product):
    cat = product["category_text"].lower()
    for word, cid in SPARKLE_CATEGORY_WORDS:
        if word in cat.split(">")[-1]:
            return cid
    return 80  # Schmuck (fallback, e.g. body jewellery)

def sparkle_skip(product):
    # Only jewellery: gift cards, cleaning cloths, shopping totes, packaging
    # are in the feed too (the old Shopify version excluded them by product_type).
    return "jewellery & watches" not in product["category_text"].lower()


VENDORS = [
    {
        "name": "Tsarbomba",
        "base_url": "https://tsarbomba.com",
        "awin_mid": 109230,
        "feed_id": "F5294",
        "category_fn": tsarbomba_category,
        "skip_fn": tsarbomba_skip,
    },
    {
        "name": "Sparkle GmbH",
        "base_url": "https://www.heyhappiness.com",
        "awin_mid": 111366,
        "feed_id": "F2916",
        "category_fn": sparkle_category,
        "skip_fn": sparkle_skip,
    },
]


def get_vendor_id(cur, vendor_name):
    cur.execute("SELECT id FROM vendors WHERE name = %s", (vendor_name,))
    row = cur.fetchone()
    return row[0] if row else None


def refresh_vendor(vendor_conf, key, retire, apply, dry_run=False):
    name = vendor_conf["name"]
    print(f"\nProcessing {name}...")
    conn = connect()
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            vendor_id = get_vendor_id(cur, name)
            if not vendor_id:
                print(f"  ERROR: vendor '{name}' not found in DB, skipping")
                return None

            print(f"  Downloading AWIN feed {vendor_conf['feed_id']}...")
            rows = download_feed(vendor_conf["feed_id"], key)
            products = group_products(rows)
            print(f"  {len(rows)} feed rows -> {len(products)} product pages")

            cur.execute("SELECT url, id, is_active FROM products WHERE vendor_id = %s", (vendor_id,))
            existing = {u: (i, a) for u, i, a in cur.fetchall()}

            ins = upd = skp = 0
            seen_urls = set()
            for p in products:
                if vendor_conf["skip_fn"](p) or not p["title"] or p["price"] <= 0:
                    skp += 1
                    continue
                url = affiliate_url(vendor_conf["awin_mid"], p["page"])
                seen_urls.add(url)
                if url in existing:
                    pid, active = existing[url]
                    # price/stock only; text, image and category stay as they are.
                    # old_price is dropped when it no longer exceeds the price.
                    cur.execute("""
                        UPDATE products SET price = %s, in_stock = %s, updated_at = now(),
                            old_price = CASE WHEN old_price IS NOT NULL AND old_price <= %s THEN NULL ELSE old_price END
                        WHERE id = %s""", (p["price"], p["in_stock"], p["price"], pid))
                    upd += 1
                else:
                    cur.execute("""
                        INSERT INTO products
                          (title, description, image, url, price, currency, vendor_id, category_id,
                           external_id, in_stock, is_active, search_vector)
                        VALUES (%s,%s,%s,%s,%s,'EUR',%s,%s,%s,%s,true,
                          to_tsvector('german', unaccent(coalesce(%s,'') || ' ' || coalesce(%s,''))))
                        ON CONFLICT (external_id, vendor_id) DO NOTHING""",
                        (p["title"], p["description"], p["image"], url, p["price"], vendor_id,
                         vendor_conf["category_fn"](p), "awin:" + p["handle"], p["in_stock"],
                         p["title"], p["description"]))
                    ins += 1
            (conn.rollback if dry_run else conn.commit)()
            print(f"  {name}: {ins} {'would be ' if dry_run else ''}inserted, {upd} updated, {skp} skipped"
                  + ("  [DRY RUN, nothing written]" if dry_run else ""))

            # Products the feed no longer lists (not touched above).
            cur.execute("SELECT id, url, title FROM products WHERE vendor_id = %s AND is_active AND in_stock", (vendor_id,))
            stale = [(i, t) for i, u, t in cur.fetchall() if u not in seen_urls and u in existing]
            print(f"  {len(stale)} active in-stock products are no longer in the feed")
            if retire:
                if len(seen_urls) < 0.5 * max(1, len([1 for u in existing if existing[u][1]])):
                    print("  retire skipped: feed has less than half of the stored products (looks truncated)")
                else:
                    for i, t in stale[:5]:
                        print(f"    e.g. id {i}: {t[:70]}")
                    if apply and stale and not dry_run:
                        cur.execute("UPDATE products SET in_stock = FALSE WHERE id = ANY(%s)", ([i for i, _ in stale],))
                        conn.commit()
                        print(f"  marked {len(stale)} products out of stock")
            return ins + upd
    except Exception as e:
        print(f"  ERROR processing {name}: {e}".replace(key, "***"))
        conn.rollback()
        return None  # None = vendor failed; main() exits 1 at the end
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--retire-missing", action="store_true")
    parser.add_argument("--apply", action="store_true", help="with --retire-missing: write")
    parser.add_argument("--dry-run", action="store_true", help="write nothing, only report")
    args = parser.parse_args()
    key = os.environ.get("AWIN_FEED_APIKEY")
    if not key:
        sys.exit("AWIN_FEED_APIKEY is not set")

    total = 0
    failed = []
    for vendor_conf in VENDORS:
        count = refresh_vendor(vendor_conf, key, args.retire_missing, args.apply, args.dry_run)
        if count is None:
            failed.append(vendor_conf["name"])
        else:
            total += count
    print(f"\nDone — {total} products imported/updated across Shopify vendors (AWIN feeds)")
    if not args.dry_run:
        flush_redis_cache()
    if failed:
        print(f"Failed vendors (not updated this run): {', '.join(failed)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
