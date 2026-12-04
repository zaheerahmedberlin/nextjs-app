#!/usr/bin/env python3
"""
EAN report / backfill for shops that were imported once by hand and are not in
the nightly sync (0815 DE, Contorion DE).

Default is read-only: it reports how many stored products are still in today's
feed, how many prices differ, and how many EANs the pilot shops share.
--write-ean fills products.ean and changes nothing else (no price, category,
title or timestamp).
"""
import collections
import csv
import gzip
import io
import os
import re
import sys
import urllib.request

import psycopg2
from psycopg2.extras import execute_values

from import_awin_feeds import BATCH_SIZE, EAN_VENDORS, row_ean

FEED_IDS = {"0815 DE": 113358, "Contorion DE": 32189}
FEED_URL = ("https://productdata.awin.com/datafeed/download/apikey/{key}/language/de/fid/{fid}/"
            "columns/aw_deep_link,search_price,ean,product_GTIN/format/csv/delimiter/%2C/"
            "compression/gzip/adultcontent/1/")


def awin_product_id(url):
    m = re.search(r"[?&]p=([0-9]+)", url or "")
    return m.group(1) if m else None


def check_vendor(conn, vendor_name, feed_url, write_ean):
    """Compare one shop's stored products with its feed. Returns the EANs of
    its active products."""
    with conn.cursor() as cur:
        cur.execute("""SELECT p.id, p.url, p.price, p.is_active FROM products p
                       JOIN vendors v ON v.id = p.vendor_id WHERE v.name = %s""", (vendor_name,))
        stored = collections.defaultdict(list)
        total = active = 0
        for pid, url, price, is_active in cur.fetchall():
            total += 1
            active += bool(is_active)
            key = awin_product_id(url)
            if key:
                stored[key].append((pid, float(price), is_active))

    found = {}
    req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        text = io.TextIOWrapper(gzip.GzipFile(fileobj=resp), encoding="utf-8", errors="replace", newline="")
        for row in csv.DictReader(text):
            key = awin_product_id(row.get("aw_deep_link"))
            if key in stored:
                try:
                    price = float(row.get("search_price") or 0)
                except ValueError:
                    price = 0.0
                found[key] = (price, row_ean(row))

    in_feed = differs = higher = 0
    updates, eans = [], set()
    for key, (price, ean) in found.items():
        for pid, old_price, is_active in stored[key]:
            if is_active:
                in_feed += 1
                if price > 0 and abs(price - old_price) > 0.005:
                    differs += 1
                    higher += price > old_price
                if ean:
                    eans.add(ean)
            if ean:
                updates.append((pid, ean))

    print(f"{vendor_name}: {total} stored, {active} active")
    print(f"  active and still in feed: {in_feed} | no longer in feed: {active - in_feed}")
    print(f"  price differs from feed: {differs} (feed higher than site: {higher})")
    print(f"  active products with a valid EAN: {len(eans)} distinct")

    if write_ean and updates:
        for i in range(0, len(updates), BATCH_SIZE):
            with conn.cursor() as cur:
                execute_values(cur, """UPDATE products AS p SET ean = v.ean
                                       FROM (VALUES %s) AS v(id, ean) WHERE p.id = v.id""",
                               updates[i:i + BATCH_SIZE])
            conn.commit()
        print(f"  EAN written to {len(updates)} products")
    return eans


def stored_eans(conn, vendor_name):
    with conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT p.ean FROM products p JOIN vendors v ON v.id = p.vendor_id
                       WHERE v.name = %s AND p.is_active AND p.in_stock AND p.ean <> ''""", (vendor_name,))
        return {r[0] for r in cur.fetchall()}


def main():
    write_ean = "--write-ean" in sys.argv[1:]
    key = os.environ.get("AWIN_FEED_APIKEY")
    if not key:
        sys.exit("AWIN_FEED_APIKEY is not set")
    conn = psycopg2.connect(os.environ.get("RAILWAY_DATABASE_URL") or os.environ["DATABASE_URL"])
    conn.set_session(readonly=not write_ean)
    by_vendor = {}
    for name, fid in FEED_IDS.items():
        by_vendor[name] = check_vendor(conn, name, FEED_URL.format(key=key, fid=fid), write_ean)
        conn.commit()
    for name in sorted(EAN_VENDORS - set(FEED_IDS)):
        by_vendor[name] = stored_eans(conn, name)
        print(f"{name}: {len(by_vendor[name])} distinct EANs stored")

    counts = collections.Counter(e for eans in by_vendor.values() for e in eans)
    print(f"\nEANs offered by 2+ pilot shops: {sum(c > 1 for c in counts.values())}")
    print(f"EANs offered by all {len(by_vendor)}: {sum(c == len(by_vendor) for c in counts.values())}")
    conn.close()


if __name__ == "__main__":
    main()
