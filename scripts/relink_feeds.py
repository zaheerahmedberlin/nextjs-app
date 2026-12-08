"""Connect vendors to a fresh AWIN feed when their stored links no longer match
it but their titles do (the products were onboarded by an old scraper).

Per vendor: download the feed (Darwin/Google format), check it (valid header,
all prices EUR), then pair each feed row with the stored active product of the
same title (only when the title is unique in the feed and the new link is not
already stored). With --apply the paired products get the feed's link in place
(price history, alerts and product ids are kept, so the import then updates
them instead of adding duplicates) and vendors.feed_url is stored with the key
placeholder. Default is read-only. Undo: set vendors.feed_url NULL; old links
are printed to the log (first 5) and are the AWIN links of the old scraper.
"""
import argparse
import csv
import gzip
import io
import os
import re
import sys

from fix_feed_urls import PUBLISHER, fetch, mask
from import_awin_feeds import connect

SPECS = {
    # vendor name: (feed id, minimum share of stored active products matched after relinking)
    "Happy Lamps DE": ("F508", 0.85),
    "SIRUI Optical": ("F4133", 0.6),
    # old per-page rows are retired afterwards (the feed has one row per variant)
    "ieGeek DE": ("F4214", 0.0),
}
DARWIN = "https://ui.awin.com/productdata-darwin-download/publisher/{pub}/{key}/1/feed/{fid}.csv.gz"


def norm(t):
    return re.sub(r"\s+", " ", (t or "").lower()).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    key = os.environ.get("AWIN_FEED_APIKEY")
    if not key:
        sys.exit("AWIN_FEED_APIKEY is not set")
    conn = connect()
    with conn.cursor() as cur:
        for name, (fid, min_share) in SPECS.items():
            print(f"\n== {name} (feed {fid})")
            cur.execute("SELECT id, feed_url FROM vendors WHERE name = %s", (name,))
            row = cur.fetchone()
            if not row:
                print("  vendor not found"); continue
            vid, current = row
            if current:
                print("  already has a feed_url, leaving it"); continue
            try:
                raw = fetch(DARWIN.format(pub=PUBLISHER, key=key, fid=fid))
                try:
                    text = gzip.decompress(raw).decode("utf-8-sig", "replace")
                except Exception:
                    text = raw.decode("utf-8-sig", "replace")
            except Exception as e:
                print(f"  download failed: {mask(str(e), key)}"); continue
            rows = list(csv.DictReader(io.StringIO(text)))
            need = {"title", "aw_deep_link", "price", "image_link"}
            if not rows or not need.issubset(rows[0].keys()):
                print("  feed header is missing columns, not connecting"); continue
            non_eur = sum(1 for r in rows if (r.get("price") or "").split()[-1:] not in (["EUR"],))
            feed_titles = {}
            for r in rows:
                feed_titles.setdefault(norm(r["title"]), []).append((r["aw_deep_link"] or "").strip())
            links = {l for ls in feed_titles.values() for l in ls if l}
            cur.execute("SELECT id, title, url FROM products WHERE vendor_id = %s AND is_active ORDER BY id", (vid,))
            stored = cur.fetchall()
            stored_urls = {u for _, _, u in stored}
            cur.execute("SELECT url FROM products WHERE vendor_id = %s", (vid,))
            used = {u for (u,) in cur.fetchall()}
            by_title = {}
            for pid, t, u in stored:
                if u not in links:
                    by_title.setdefault(norm(t), []).append((pid, u))
            pairs = []
            for t, ls in feed_titles.items():
                if len(ls) == 1 and ls[0] and ls[0] not in used and t in by_title:
                    pairs.append((by_title[t][0][0], by_title[t][0][1], ls[0]))
            direct = sum(1 for _, _, u in stored if u in links)
            share = (direct + len(pairs)) / len(stored) if stored else 0
            new = len(links) - direct - len(pairs)
            print(f"  {len(rows)} rows ({non_eur} not priced in EUR); stored active {len(stored)}: "
                  f"{direct} match by link, {len(pairs)} can be relinked by title, "
                  f"{len(stored) - direct - len(pairs)} stay unmatched; {new} feed rows are new")
            problems = []
            if non_eur:
                problems.append(f"{non_eur} rows are not priced in EUR (the importer skips them)")
            if share < min_share:
                problems.append(f"only {share:.0%} of stored products match (need {min_share:.0%})")
            if problems:
                print("  NOT connecting: " + "; ".join(problems)); continue
            for pid, old, newl in pairs[:3]:
                print(f"    e.g. id {pid}: {old[-40:]} -> {newl[-40:]}")
            if not args.apply:
                print("  checks pass (run with --apply to relink and connect)"); continue
            for pid, old, newl in pairs:
                cur.execute("UPDATE products SET url = %s WHERE id = %s AND vendor_id = %s", (newl, pid, vid))
            cur.execute("UPDATE vendors SET feed_url = %s WHERE id = %s AND (feed_url IS NULL OR feed_url = '')",
                        (DARWIN.format(pub=PUBLISHER, key="{AWIN_FEED_APIKEY}", fid=fid), vid))
            conn.commit()
            print(f"  relinked {len(pairs)} products and stored feed_url (key placeholder only)")
    conn.close()


if __name__ == "__main__":
    main()
