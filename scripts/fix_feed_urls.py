"""Repairs the stored feed_url of vendors whose AWIN feed download fails (404).

Found 2026-12-06: GERMENS DE and isinwheel.DE answered HTTP 404 on every
nightly sync for weeks (products last updated 15-17 Nov), while AWIN's feed
list shows both programmes as active with fresh feeds.

Default is read-only: prints each vendor's stored URL (key masked), whether it
still downloads, and what AWIN's feed list says. With --apply it replaces the
stored URL only when the replacement was actually downloaded and looks like a
valid product feed (gzip + the columns the importer needs). The replacement
keeps the key out of the database: it stores the {AWIN_FEED_APIKEY}
placeholder that import_awin_feeds.py expands at run time.

Only touches vendors.feed_url of the vendors listed below. Never prints the
API key.
"""
import argparse
import csv
import gzip
import io
import os
import re
import sys
import urllib.request

from import_awin_feeds import connect, flush_redis_cache

VENDORS = ["GERMENS DE", "isinwheel.DE"]
PUBLISHER = "2988023"
FEED_LIST = "https://ui.awin.com/productdata-darwin-download/publisher/{pub}/{key}/1/feedList"
# Classic AWIN feed columns parse_row() in import_awin_feeds.py reads.
CLASSIC_COLUMNS = ("aw_deep_link,product_name,aw_image_url,merchant_image_url,"
                   "description,merchant_category,search_price,currency,in_stock,aw_product_id")
CLASSIC_URL = ("https://productdata.awin.com/datafeed/download/apikey/{{AWIN_FEED_APIKEY}}/"
               "language/de/fid/{fid}/columns/" + CLASSIC_COLUMNS +
               "/format/csv/delimiter/%2C/compression/gzip/adultcontent/1/")
REQUIRED_HEADER = {"product_name", "aw_deep_link", "search_price"}


def mask(text, key):
    text = text.replace(key, "***")
    text = re.sub(r"(/apikey/)[^/]+", r"\1***", text)
    return re.sub(r"(/publisher/\d+/)[^/]+", r"\1***", text)


def fetch(url, key, limit=None):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read() if limit is None else resp.read(limit)


def probe(url, key):
    """(ok, message): does this URL download a valid classic product feed?"""
    real = url.replace("{AWIN_FEED_APIKEY}", key)
    try:
        raw = fetch(real, key)
    except Exception as e:
        return False, mask(str(e), key)
    try:
        text = gzip.decompress(raw).decode("utf-8-sig", "replace")
    except Exception:
        text = raw.decode("utf-8-sig", "replace")
    reader = csv.reader(io.StringIO(text))
    header = next(reader, [])
    rows = sum(1 for _ in reader)
    darwin = "title" in header and "product_name" not in header
    if not darwin and not REQUIRED_HEADER.issubset(header):
        return False, f"downloaded, but header is missing columns: {sorted(REQUIRED_HEADER - set(header))}"
    return True, f"downloads fine: {rows} rows ({'Darwin' if darwin else 'classic'} format)"


def awin_feeds(key):
    text = fetch(FEED_LIST.format(pub=PUBLISHER, key=key), key).decode("utf-8", "replace")
    return list(csv.DictReader(io.StringIO(text)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the repaired feed_url")
    args = parser.parse_args()
    key = os.environ.get("AWIN_FEED_APIKEY")
    if not key:
        sys.exit("AWIN_FEED_APIKEY is not set")

    feeds = awin_feeds(key)
    conn = connect()
    conn.autocommit = False
    fixed = problems = 0
    with conn.cursor() as cur:
        for name in VENDORS:
            print(f"\n== {name}")
            cur.execute("SELECT id, feed_url, awin_merchant_id FROM vendors WHERE name = %s", (name,))
            row = cur.fetchone()
            if not row:
                print("  vendor not found")
                problems += 1
                continue
            vid, stored, mid = row
            cur.execute("SELECT count(*) FROM products WHERE vendor_id = %s AND is_active", (vid,))
            print(f"  active products on the site now: {cur.fetchone()[0]}")
            print(f"  stored feed_url: {mask(stored or '', key)}")
            ok, msg = probe(stored or "", key) if stored else (False, "no feed_url stored")
            print(f"  stored URL: {msg}")
            if ok:
                print("  nothing to repair")
                continue

            cands = [f for f in feeds if str(f.get("Advertiser ID")) == str(mid)] if mid else []
            if not cands:
                cands = [f for f in feeds if (f.get("Advertiser Name") or "").strip().lower() == name.lower()]
            cands = [f for f in cands if (f.get("Membership Status") or "").lower() == "active"]
            for f in cands:
                print(f"  AWIN feed: id {f['Feed ID']} '{f.get('Feed Name')}' lang {f.get('Language')} "
                      f"last imported {f.get('Last Imported')} products {f.get('No of products')}")
            if len(cands) != 1:
                print(f"  cannot choose automatically ({len(cands)} active AWIN feeds) - not changing")
                problems += 1
                continue

            fid = cands[0]["Feed ID"]
            m = re.search(r"/fid/\d+/", stored or "")
            new = stored[:m.start()] + f"/fid/{fid}/" + stored[m.end():] if m else CLASSIC_URL.format(fid=fid)
            new_ok, new_msg = probe(new, key)
            print(f"  replacement: {mask(new, key)}\n  replacement test: {new_msg}")
            if not new_ok:
                problems += 1
                continue
            if args.apply:
                cur.execute("UPDATE vendors SET feed_url = %s WHERE id = %s", (new, vid))
                conn.commit()
                print("  UPDATED feed_url")
                fixed += 1
            else:
                print("  report only (run with --apply to write)")
    conn.close()
    if fixed:
        flush_redis_cache()
    print(f"\n{fixed} vendor(s) repaired, {problems} problem(s)")
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
