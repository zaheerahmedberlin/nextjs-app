"""Read-only: for the vendors that no job refreshes ("NOBODY" in vendor-freshness),
which AWIN feeds exist, and what would importing each one do to the products
already on the site (link matches = updated in place, title matches = relink
candidates, new rows, stored products not in the feed). Writes nothing; never
prints the API key."""
import csv
import gzip
import io
import os
import re
import sys

from fix_feed_urls import (PUBLISHER, awin_feeds, duplicates_report, fetch, mask, norm_title)
from import_awin_feeds import connect

VENDORS = [
    "Amazgifts DE", "Stan Ray EU", "Imou DE", "100% Pure DE/AT", "Dress'n'Design", "Van Tjalle en Jasper NL",
    "SIRUI Optical", "Venchi DE", "Acer Gadget Partner-Newease", "Happy Lamps DE", "Indevolt DE", "ieGeek DE",
    "Kurtens", "LIKA", "Life Extension DACH", "Nutrientify",
]
CLASSIC = ("https://productdata.awin.com/datafeed/download/apikey/{key}/language/de/fid/{fid}/columns/"
           "aw_deep_link,product_name,aw_image_url,merchant_image_url,description,merchant_category,"
           "search_price,currency,in_stock,aw_product_id,ean,product_GTIN/format/csv/delimiter/%2C/"
           "compression/gzip/adultcontent/1/")
DARWIN = "https://ui.awin.com/productdata-darwin-download/publisher/{pub}/{key}/1/feed/{fid}.csv.gz"


def load(key, fid):
    url = (DARWIN.format(pub=PUBLISHER, key=key, fid=fid) if str(fid).startswith("F")
           else CLASSIC.format(key=key, fid=fid))
    raw = fetch(url)
    try:
        text = gzip.decompress(raw).decode("utf-8-sig", "replace")
    except Exception:
        text = raw.decode("utf-8-sig", "replace")
    return list(csv.DictReader(io.StringIO(text)))


def main():
    key = os.environ.get("AWIN_FEED_APIKEY")
    if not key:
        sys.exit("AWIN_FEED_APIKEY is not set")
    feeds = awin_feeds(key)
    conn = connect()
    with conn.cursor() as cur:
        for name in VENDORS:
            print(f"\n== {name}")
            cur.execute("SELECT id, awin_merchant_id, feed_url FROM vendors WHERE name = %s", (name,))
            row = cur.fetchone()
            if not row:
                print("  vendor not found")
                continue
            vid, mid, stored_feed = row
            print(f"  merchant id {mid}, stored feed_url: {'yes' if stored_feed else 'none'}")
            duplicates_report(cur, vid)
            cands = [f for f in feeds if mid and str(f.get("Advertiser ID")) == str(mid)]
            active = [f for f in cands if (f.get("Membership Status") or "").lower() == "active"]
            if not active:
                print(f"  NO active AWIN feed ({len(cands)} listed, status: "
                      f"{sorted({f.get('Membership Status') for f in cands}) or 'not in list'})")
                continue
            cur.execute("SELECT url, title, is_active FROM products WHERE vendor_id = %s", (vid,))
            stored = cur.fetchall()
            stored_urls = {u for u, _, _ in stored}
            stored_titles = {}
            for u, t, a in stored:
                stored_titles.setdefault(norm_title(t), []).append(u)
            for f in active:
                fid = f["Feed ID"]
                label = (f"feed {fid} ({f.get('Datafeed Format')}, {f.get('Language')}, "
                         f"{f.get('No of products')} products, imported {str(f.get('Last Imported'))[:10]})")
                try:
                    rows = load(key, fid)
                except Exception as e:
                    print(f"  {label}: download failed: {mask(str(e), key)}")
                    continue
                links = [(r.get("aw_deep_link") or "").strip() for r in rows]
                titles = [norm_title(r.get("product_name") or r.get("title")) for r in rows]
                linkset = {l for l in links if l}
                matched = len(linkset & stored_urls)
                by_title = sum(1 for l, t in zip(links, titles)
                               if l and l not in stored_urls and t in stored_titles)
                new = len(linkset) - matched - by_title
                gone = sum(1 for u, _, a in stored if a and u not in linkset)
                ean = sum(1 for r in rows if (r.get("ean") or r.get("product_GTIN") or r.get("gtin") or "").strip())
                print(f"  {label}: {len(rows)} rows downloaded")
                print(f"    link matches {matched} | title-only matches {by_title} (relink) | new {new} | "
                      f"stored active not in feed {gone} | rows with EAN {ean}")
    conn.close()


if __name__ == "__main__":
    main()
