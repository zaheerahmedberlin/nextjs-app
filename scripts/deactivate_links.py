"""Deactivate Imou DE products whose page was verified dead (404) on Imou's own
store. The server's dead-link check cannot reach Shopify stores (the server's
address is blocked), so the pages were checked from another machine and only the
AWIN product ids (the p=<id> in the affiliate link) are passed in here.

Input: env DEACTIVATE_IDS = comma separated digits. Only products of the vendor
below whose stored link contains pclick.php?p=<id>& are touched; at most
MAX_IDS ids. Default is a dry run; DEACTIVATE_APPLY=1 writes is_active = FALSE
(reversible, nothing is deleted)."""
import os
import re
import sys

from import_awin_feeds import connect

VENDOR = "Imou DE"
MAX_IDS = 400


def main():
    raw = os.environ.get("DEACTIVATE_IDS", "")
    if not re.fullmatch(r"\d{6,15}(,\d{6,15})*", raw):
        sys.exit("DEACTIVATE_IDS must be comma separated digits")
    ids = sorted(set(raw.split(",")))
    if len(ids) > MAX_IDS:
        sys.exit(f"{len(ids)} ids is more than the {MAX_IDS} allowed")
    apply = os.environ.get("DEACTIVATE_APPLY") == "1"
    conn = connect()
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM vendors WHERE name = %s", (VENDOR,))
        vid = cur.fetchone()[0]
        like = [f"%pclick.php?p={i}&%" for i in ids]
        cur.execute("""SELECT id, is_active, in_stock, title FROM products
                       WHERE vendor_id = %s AND url LIKE ANY(%s)""", (vid, like))
        found = cur.fetchall()
        active = [r for r in found if r[1]]
        cur.execute("SELECT count(*) FROM products WHERE vendor_id = %s AND is_active", (vid,))
        before = cur.fetchone()[0]
        print(f"{VENDOR}: {len(ids)} dead AWIN ids given, {len(found)} stored products match, "
              f"{len(active)} of them active; vendor has {before} active products")
        for pid, _, _, title in active[:5]:
            print(f"  e.g. id {pid}: {title[:70]}")
        if apply and active:
            cur.execute("UPDATE products SET is_active = FALSE WHERE id = ANY(%s)", ([r[0] for r in active],))
            conn.commit()
            cur.execute("SELECT count(*) FROM products WHERE vendor_id = %s AND is_active", (vid,))
            print(f"deactivated {len(active)}; vendor now has {cur.fetchone()[0]} active products")
        else:
            print("dry run, nothing written" if not apply else "nothing to deactivate")
    conn.close()


if __name__ == "__main__":
    main()
