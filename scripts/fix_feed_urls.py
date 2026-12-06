"""Repairs the stored feed_url of vendors whose AWIN feed download fails (404),
and reports duplicates for them.

Found 2026-12-06: GERMENS DE and isinwheel.DE answered HTTP 404 on every
nightly sync for weeks (products last updated 15-17 Nov), while AWIN's feed
list shows both programmes as active with fresh feeds under NEW feed ids.

Default is read-only. Per vendor it prints:
  * a duplicates check of the products on the site (always),
  * the stored URL (key masked) and whether it still downloads,
  * AWIN's current feed, and what importing the replacement would do:
    how many feed links match products already on the site (-> updated, no
    duplicates), how many would be new, how many stored products are not in
    the feed.
With --apply it replaces the stored URL only when the replacement was
actually downloaded and looks like a valid product feed. The replacement keeps
the key out of the database: it stores the {AWIN_FEED_APIKEY} placeholder that
import_awin_feeds.py expands at run time.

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

from psycopg2.extras import execute_values

from import_awin_feeds import connect, flush_redis_cache

VENDORS = ["GERMENS DE", "isinwheel.DE"]
# Vendors whose importer logic needs the in_stock column (see "track_stock"
# in import_awin_feeds.py VENDOR_OVERRIDES).
NEEDS_IN_STOCK = {"GERMENS DE"}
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


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def probe(url, key):
    """(ok, message, rows): does this URL download a valid product feed?"""
    real = url.replace("{AWIN_FEED_APIKEY}", key)
    try:
        raw = fetch(real)
    except Exception as e:
        return False, mask(str(e), key), []
    try:
        text = gzip.decompress(raw).decode("utf-8-sig", "replace")
    except Exception:
        text = raw.decode("utf-8-sig", "replace")
    reader = csv.DictReader(io.StringIO(text))
    header = reader.fieldnames or []
    rows = list(reader)
    darwin = "title" in header and "product_name" not in header
    if not darwin and not REQUIRED_HEADER.issubset(header):
        return False, f"downloaded, but header is missing columns: {sorted(REQUIRED_HEADER - set(header))}", []
    return True, f"downloads fine: {len(rows)} rows ({'Darwin' if darwin else 'classic'} format)", rows


def awin_feeds(key):
    text = fetch(FEED_LIST.format(pub=PUBLISHER, key=key)).decode("utf-8", "replace")
    return list(csv.DictReader(io.StringIO(text)))


def with_in_stock_column(url):
    """Make sure a classic feed URL asks for the in_stock column."""
    m = re.search(r"/columns/([^/]+)/", url)
    if not m or "in_stock" in m.group(1).split(","):
        return url
    return url[:m.end(1)] + ",in_stock" + url[m.end(1):]


def duplicates_report(cur, vid):
    """Read-only duplicate check of what is on the site for one vendor."""
    cur.execute("""
        SELECT count(*) FILTER (WHERE is_active),
               count(*) FILTER (WHERE is_active AND in_stock),
               count(DISTINCT url) FILTER (WHERE is_active),
               count(*) FILTER (WHERE created_at >= now() - interval '3 days'),
               max(updated_at)
        FROM products WHERE vendor_id = %s""", (vid,))
    active, in_stock, urls, new3d, last_upd = cur.fetchone()
    cur.execute("""
        SELECT count(*), coalesce(sum(n - 1), 0) FROM (
            SELECT count(*) n FROM products
            WHERE vendor_id = %s AND is_active
            GROUP BY lower(title), price HAVING count(*) > 1) g""", (vid,))
    groups, extra = cur.fetchone()
    cur.execute("""
        SELECT count(*), coalesce(sum(n - 1), 0) FROM (
            SELECT count(*) n FROM products
            WHERE vendor_id = %s AND is_active AND image IS NOT NULL
            GROUP BY image, price HAVING count(*) > 1) g""", (vid,))
    img_groups, img_extra = cur.fetchone()
    print(f"  on the site: {active} active ({in_stock} in stock), {urls} distinct links, "
          f"{new3d} created in the last 3 days, last updated {last_upd}")
    print(f"  duplicate check: {groups} groups of same title+price ({extra} extra rows); "
          f"{img_groups} groups of same image+price ({img_extra} extra rows); "
          f"{active - urls} rows sharing a link")


def import_preview(cur, vid, rows, needs_stock):
    """What importing `rows` would do, matched on link like the importer."""
    cur.execute("SELECT url, is_active, in_stock FROM products WHERE vendor_id = %s", (vid,))
    stored = {u: (a, s) for u, a, s in cur.fetchall()}
    feed = {}
    for r in rows:
        link = (r.get("aw_deep_link") or "").strip()
        if link:
            feed[link] = (r.get("in_stock") or "").strip().lower() in ("1", "true", "yes")
    matched = [u for u in feed if u in stored]
    new = [u for u in feed if u not in stored]
    new_added = [u for u in new if feed[u]] if needs_stock else new
    missing = [u for u, (a, s) in stored.items() if a and u not in feed]
    print(f"  import preview: {len(feed)} feed links; {len(matched)} match products already on the site "
          f"(updated in place, no duplicates); {len(new)} not on the site yet, of which "
          f"{len(new_added)} would be added{' (out-of-stock ones are skipped)' if needs_stock else ''}")
    print(f"  stored active products whose link is NOT in the new feed: {len(missing)} (left untouched)")
    if needs_stock:
        print(f"  in stock in feed: {sum(feed.values())} of {len(feed)}")
    if stored and not matched:
        print("  WARNING: no feed link matches a stored product - a plain import would create all-new rows "
              "next to the old ones (duplicates); the relink step below avoids that")


def norm_title(t):
    return re.sub(r"\s+", " ", (t or "").lower()).strip()


def plan_relink(cur, vid, rows):
    """AWIN re-created these feeds with all-new product ids, so no new link
    matches a stored one and a plain import would add every product again next
    to the old, stale copy. Pair products by exact title instead: when a title
    occurs once in the feed, the lowest-id stored product with that title gets
    the new link (-> the import then updates it in place; price history and
    alerts keep their product id). Extra stored copies of the same title are
    existing duplicates and are left for retire-missing."""
    cur.execute("SELECT id, title, url FROM products WHERE vendor_id = %s AND is_active ORDER BY id", (vid,))
    stored = {}
    for pid, title, url in cur.fetchall():
        stored.setdefault(norm_title(title), []).append((pid, url))
    feed = {}
    for r in rows:
        feed.setdefault(norm_title(r.get("product_name")), []).append((r.get("aw_deep_link") or "").strip())
    cur.execute("SELECT url FROM products WHERE vendor_id = %s", (vid,))
    used = {u for (u,) in cur.fetchall()}
    pairs = []
    for t, links in feed.items():
        if len(links) == 1 and links[0] and links[0] not in used and t in stored:
            pairs.append((stored[t][0][0], links[0]))
    return pairs


def retire_missing(cur, vid, name, key, stored_url, apply):
    """After a successful import: active, in-stock products whose link is not in
    the vendor's current feed any more were not touched by the import and are
    stale. Marks them out of stock (hidden from lists and search, page stays,
    reversible); never deletes."""
    ok, msg, rows = probe(stored_url, key)
    if not ok:
        print(f"  retire-missing skipped, feed does not download: {msg}")
        return 0
    links = {(r.get("aw_deep_link") or "").strip() for r in rows}
    cur.execute("SELECT id, url, title FROM products WHERE vendor_id = %s AND is_active AND in_stock", (vid,))
    stale = [(i, t) for i, u, t in cur.fetchall() if u not in links]
    print(f"  retire-missing: {len(stale)} active in-stock products have a link that is not in the current feed")
    for i, t in stale[:3]:
        print(f"    e.g. id {i}: {t[:70]}")
    if apply and stale:
        cur.execute("UPDATE products SET in_stock = FALSE WHERE id = ANY(%s)", ([i for i, _ in stale],))
        print(f"  marked {len(stale)} products out of stock")
    return len(stale)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the repaired feed_url (and relink matching products)")
    parser.add_argument("--retire-missing", action="store_true",
                        help="after the import: mark products no longer in the feed out of stock (with --apply: write)")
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
            duplicates_report(cur, vid)
            print(f"  stored feed_url: {mask(stored or '', key)}")
            ok, msg, _ = probe(stored, key) if stored else (False, "no feed_url stored", [])
            print(f"  stored URL: {msg}")
            if ok:
                print("  nothing to repair")
                if args.retire_missing:
                    retire_missing(cur, vid, name, key, stored, args.apply)
                    conn.commit()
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
            needs_stock = name in NEEDS_IN_STOCK
            if needs_stock:
                new = with_in_stock_column(new)
            new_ok, new_msg, new_rows = probe(new, key)
            print(f"  replacement: {mask(new, key)}\n  replacement test: {new_msg}")
            if not new_ok:
                problems += 1
                continue
            if needs_stock and new_rows and "in_stock" not in new_rows[0]:
                print("  replacement has no in_stock column - not changing")
                problems += 1
                continue
            import_preview(cur, vid, new_rows, needs_stock)
            pairs = plan_relink(cur, vid, new_rows)
            print(f"  relink by title: {len(pairs)} stored products would get their new feed link "
                  f"(then updated in place by the import instead of duplicated)")
            if args.apply:
                # One transaction: relink + new feed_url, so a nightly import
                # that starts right after can never see the new URL without
                # the relinked products.
                if pairs:
                    execute_values(cur, """
                        UPDATE products AS p SET url = v.url
                        FROM (VALUES %s) AS v(id, url) WHERE p.id = v.id
                    """, pairs, page_size=1000)
                cur.execute("UPDATE vendors SET feed_url = %s WHERE id = %s", (new, vid))
                conn.commit()
                print(f"  RELINKED {len(pairs)} products, UPDATED feed_url")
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
