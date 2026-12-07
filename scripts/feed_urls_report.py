"""Read-only: for every vendor with a feed_url, print the stored feed id / format
(API key masked) and how many active in-stock products it has. Writes nothing."""
import re

from import_awin_feeds import connect


def describe(url):
    m = re.search(r"/fid/(\d+)", url) or re.search(r"/feed/F?(\d+)", url)
    kind = "darwin" if "darwin" in url else ("classic" if "/datafeed/download/" in url else "other")
    cols = re.search(r"/columns/([^/]+)/", url)
    return f"{kind} feed id {m.group(1) if m else '?'}" + (f", {len(cols.group(1).split(','))} columns" if cols else "")


conn = connect()
cur = conn.cursor()
cur.execute("""SELECT v.id, v.name, v.feed_url,
                      (SELECT COUNT(*) FROM products p WHERE p.vendor_id = v.id AND p.is_active AND p.in_stock)
               FROM vendors v WHERE v.feed_url IS NOT NULL AND v.feed_url <> '' ORDER BY 4 DESC""")
for vid, name, url, n in cur.fetchall():
    print(f"{vid:>4} {name:<28} {n:>6} in stock  {describe(url)}")
conn.close()
