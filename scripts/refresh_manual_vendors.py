#!/usr/bin/env python3
"""
Price refresh for shops that were imported once by hand and are not in the
nightly AWIN sync (0815 DE, Contorion DE).

Those imports applied one-off scoping and category decisions, so this never
inserts products and never touches titles, images or categories. For products
already stored it updates:
  - price
  - in_stock (false once a product has left the feed, true again if it returns;
    is_active is left to check_dead_links.py and manual decisions)
  - ean
It also reports how many EANs the offer-comparison pilot shops share.

Default is a read-only report; --apply writes. A shop is skipped, with nothing
written, if its feed looks truncated or most of its products seem to vanish.

Usage:
    python scripts/refresh_manual_vendors.py [--apply]
"""
import argparse
import collections
import itertools
import csv
import gzip
import io
import os
import re
import sys
import urllib.request

from psycopg2.extras import execute_values

from import_awin_feeds import BATCH_SIZE, EAN_VENDORS, connect, flush_redis_cache, row_ean

# min_rows: well below the feed sizes seen on 2026-12-04 (158k / 584k).
VENDORS = {
    "0815 DE": {"fid": 113358, "min_rows": 100_000},
    "Contorion DE": {"fid": 32189, "min_rows": 350_000},
}
# Share of a shop's currently available products that may disappear in one run.
# High on purpose: the first run catches up on months without any refresh.
MAX_MISSING_SHARE = 0.6
FEED_URL = ("https://productdata.awin.com/datafeed/download/apikey/{key}/language/de/fid/{fid}/"
            "columns/aw_deep_link,search_price,currency,ean,product_GTIN/format/csv/delimiter/%2C/"
            "compression/gzip/adultcontent/1/")


class UnsafeFeed(Exception):
    pass


def awin_product_id(url):
    m = re.search(r"[?&]p=([0-9]+)", url or "")
    return m.group(1) if m else None


def read_feed(feed_url, wanted):
    """Return (row count, {product id: (price or None, ean or None)}) for the
    wanted ids. A cut-off download raises while decompressing."""
    found, rows = {}, 0
    req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        text = io.TextIOWrapper(gzip.GzipFile(fileobj=resp), encoding="utf-8", errors="replace", newline="")
        for row in csv.DictReader(text):
            rows += 1
            if rows % 100_000 == 0:
                # Keeps the SSH session this runs under from looking idle.
                print(f"  ...{rows} feed rows read", flush=True)
            key = awin_product_id(row.get("aw_deep_link"))
            if key not in wanted:
                continue
            try:
                price = round(float(row.get("search_price") or 0), 2)
            except ValueError:
                price = 0.0
            if (row.get("currency") or "EUR").strip() not in ("", "EUR"):
                price = 0.0
            found[key] = (price if price > 0 else None, row_ean(row))
    return rows, found


def plan_changes(stored, found):
    """stored: rows of (id, url, price, in_stock, is_active, ean).
    Returns (changed rows as (id, price, in_stock, ean), report counters, EANs)."""
    changes, eans = [], set()
    c = collections.Counter()
    for pid, url, price, in_stock, is_active, ean in stored:
        c["stored"] += 1
        key = awin_product_id(url)
        if not key:
            c["no_id"] += 1
            continue
        price = float(price)
        feed_price, feed_ean = found.get(key, (None, None))
        # No usable EUR price counts as gone: we cannot vouch for the old one.
        available = feed_price is not None
        new_price = feed_price if available else price
        new_ean = feed_ean or ean
        if is_active:
            c["was_available"] += bool(in_stock)
            c["gone"] += bool(in_stock) and not available
            c["back"] += (not in_stock) and available
            if available:
                c["current"] += 1
                if abs(new_price - price) > 0.005:
                    c["price_changed"] += 1
                    c["price_up"] += new_price > price
                if new_ean:
                    eans.add(new_ean)
        if abs(new_price - price) > 0.005 or available != bool(in_stock) or new_ean != ean:
            changes.append((pid, new_price, available, new_ean))
    return changes, c, eans


def write_changes(conn, changes):
    for i in range(0, len(changes), BATCH_SIZE):
        with conn.cursor() as cur:
            # updated_at moves only when price or availability really changed.
            execute_values(cur, """
                UPDATE products AS p SET
                    price = v.price, in_stock = v.in_stock, ean = v.ean,
                    updated_at = CASE WHEN p.price IS DISTINCT FROM v.price
                                        OR p.in_stock IS DISTINCT FROM v.in_stock
                                      THEN now() ELSE p.updated_at END
                FROM (VALUES %s) AS v(id, price, in_stock, ean)
                WHERE p.id = v.id
            """, changes[i:i + BATCH_SIZE], template="(%s,%s::numeric,%s,%s::text)", page_size=BATCH_SIZE)
        conn.commit()


def refresh_vendor(conn, name, feed_url, min_rows, apply):
    """Returns the EANs of the shop's available products."""
    with conn.cursor() as cur:
        cur.execute("""SELECT p.id, p.url, p.price, p.in_stock, p.is_active, p.ean FROM products p
                       JOIN vendors v ON v.id = p.vendor_id WHERE v.name = %s""", (name,))
        stored = cur.fetchall()
    conn.commit()
    if not stored:
        raise UnsafeFeed("no stored products")

    rows, found = read_feed(feed_url, {awin_product_id(r[1]) for r in stored} - {None})
    changes, c, eans = plan_changes(stored, found)

    print(f"{name}: {c['stored']} stored, {rows} feed rows, {c['no_id']} without a product id (left alone)")
    print(f"  available and still in feed: {c['current']} | newly gone: {c['gone']} | back again: {c['back']}")
    print(f"  price changes: {c['price_changed']} (higher: {c['price_up']})")
    print(f"  available products with a valid EAN: {len(eans)} distinct")

    if rows < min_rows:
        raise UnsafeFeed(f"only {rows} feed rows, expected at least {min_rows}")
    if c["was_available"] and c["gone"] / c["was_available"] > MAX_MISSING_SHARE:
        raise UnsafeFeed(f"{c['gone']} of {c['was_available']} products would disappear")

    if apply:
        write_changes(conn, changes)
        print(f"  {len(changes)} products updated")
    else:
        print(f"  report only: {len(changes)} products would be updated")
    return eans


def stored_eans(conn, name):
    with conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT p.ean FROM products p JOIN vendors v ON v.id = p.vendor_id
                       WHERE v.name = %s AND p.is_active AND p.in_stock AND p.ean <> ''""", (name,))
        eans = {r[0] for r in cur.fetchall()}
    conn.commit()
    return eans


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write changes (default: report only)")
    args = parser.parse_args()
    key = os.environ.get("AWIN_FEED_APIKEY")
    if not key:
        sys.exit("AWIN_FEED_APIKEY is not set")

    by_vendor, failed = {}, []
    for name, cfg in VENDORS.items():
        # Fresh connection per shop, so one failure does not stop the other.
        try:
            conn = connect()
            conn.set_session(readonly=not args.apply)
            by_vendor[name] = refresh_vendor(conn, name, FEED_URL.format(key=key, fid=cfg["fid"]),
                                             cfg["min_rows"], args.apply)
            conn.close()
        except Exception as e:
            # urllib errors can quote the URL, which contains the API key.
            print(f"  ERROR {name}, nothing further written: {str(e).replace(key, '***')}")
            failed.append(name)

    conn = connect()
    for name in sorted(EAN_VENDORS - set(VENDORS)):
        by_vendor[name] = stored_eans(conn, name)
        print(f"{name}: {len(by_vendor[name])} distinct EANs stored")
    conn.close()
    counts = collections.Counter(e for eans in by_vendor.values() for e in eans)
    print(f"\nEANs offered by 2+ pilot shops: {sum(n > 1 for n in counts.values())}")
    for a_name, b_name in itertools.combinations(sorted(by_vendor), 2):
        print(f"  {a_name} + {b_name}: {len(set(by_vendor[a_name]) & set(by_vendor[b_name]))}")

    if args.apply:
        flush_redis_cache()
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
