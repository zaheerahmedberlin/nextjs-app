"""Connect vendors that no job refreshes to their AWIN product feed.

Default is read-only: downloads each feed and checks it (valid header, all
prices in EUR, most stored links match the feed, so an import updates products
in place instead of creating duplicates). With --apply, vendors.feed_url is set
(placeholder for the API key, never the key itself) ONLY for vendors whose
checks pass. Undo: UPDATE vendors SET feed_url = NULL WHERE name = ...
"""
import argparse
import csv
import gzip
import io
import os
import sys

from fix_feed_urls import fetch, mask
from import_awin_feeds import connect

# vendor name -> AWIN feed id (classic format)
# vendor name -> (feed id, minimum share of stored active products matched by link)
MIN_LINK_MATCH = 0.85  # default share of stored active products whose link is in the feed

# vendor name -> (feed id, minimum share of stored active products matched by link)
FEEDS = {
    "100% Pure DE/AT": ("93600", MIN_LINK_MATCH),
    "Imou DE": ("115907", MIN_LINK_MATCH),
    "Van Tjalle en Jasper NL": ("83659", MIN_LINK_MATCH),
    # Feeds that list only buyable items: products not in them are retired afterwards
    "Stan Ray EU": ("116641", 0.2),
    "Venchi DE": ("96660", 0.3),
    # AWIN last imported these two feeds on 2026-05-15; prices equal ours, so nothing is lost and
    # they refresh automatically when AWIN does.
    "Amazgifts DE": ("95497", MIN_LINK_MATCH),
    "Indevolt DE": ("101582", MIN_LINK_MATCH),
}
COLUMNS = ("aw_deep_link,product_name,aw_image_url,merchant_image_url,description,merchant_category,"
           "search_price,currency,in_stock,aw_product_id")
URL = ("https://productdata.awin.com/datafeed/download/apikey/{key}/language/de/fid/{fid}/columns/" + COLUMNS +
       "/format/csv/delimiter/%2C/compression/gzip/adultcontent/1/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    key = os.environ.get("AWIN_FEED_APIKEY")
    if not key:
        sys.exit("AWIN_FEED_APIKEY is not set")
    conn = connect()
    with conn.cursor() as cur:
        for name, (fid, min_share) in FEEDS.items():
            print(f"\n== {name} (feed {fid})")
            cur.execute("SELECT id, feed_url FROM vendors WHERE name = %s", (name,))
            row = cur.fetchone()
            if not row:
                print("  vendor not found"); continue
            vid, current = row
            if current:
                print("  already has a feed_url, leaving it"); continue
            try:
                raw = fetch(URL.format(key=key, fid=fid))
                text = gzip.decompress(raw).decode("utf-8-sig", "replace")
            except Exception as e:
                print(f"  download failed: {mask(str(e), key)}"); continue
            rows = list(csv.DictReader(io.StringIO(text)))
            need = {"aw_deep_link", "product_name", "search_price", "currency", "in_stock"}
            if not rows or not need.issubset(rows[0].keys()):
                print("  feed header is missing columns, not connecting"); continue
            currencies = {(r.get("currency") or "").strip().upper() for r in rows}
            instock = sum((r.get("in_stock") or "").strip().lower() in ("1", "true", "yes") for r in rows)
            links = {(r.get("aw_deep_link") or "").strip() for r in rows}
            cur.execute("SELECT url FROM products WHERE vendor_id = %s AND is_active", (vid,))
            stored = [u for (u,) in cur.fetchall()]
            matched = sum(u in links for u in stored)
            share = matched / len(stored) if stored else 0
            print(f"  {len(rows)} rows, currencies {sorted(currencies)}, {instock} flagged in stock; "
                  f"{matched} of {len(stored)} stored products match by link ({share:.0%})")
            problems = []
            if currencies != {"EUR"}:
                problems.append(f"prices not all EUR: {sorted(currencies)}")
            if share < min_share:
                problems.append(f"only {share:.0%} of stored links match")
            if problems:
                print("  NOT connecting: " + "; ".join(problems)); continue
            if args.apply:
                cur.execute("UPDATE vendors SET feed_url = %s WHERE id = %s AND (feed_url IS NULL OR feed_url = '')",
                            (URL.format(key="{AWIN_FEED_APIKEY}", fid=fid), vid))
                conn.commit()
                print("  connected: feed_url stored (key placeholder only)")
            else:
                print("  checks pass (run with --apply to connect)")
    conn.close()


if __name__ == "__main__":
    main()
