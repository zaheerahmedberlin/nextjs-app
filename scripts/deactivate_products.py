"""Deactivate products of ONE allow-listed vendor whose page was verified dead
(404, or redirects to the shop's home page) from another machine. Input env:
DEACTIVATE_SPEC = "<vendor name>|<id,id,...>" (internal product ids). Only
products of that vendor are touched; default is a dry run, DEACTIVATE_APPLY=1
writes is_active = FALSE (reversible, nothing is deleted)."""
import os
import re
import sys

from import_awin_feeds import connect

ALLOWED = {"Dress'n'Design", "Kurtens", "Life Extension DACH", "Nutrientify"}
MAX_IDS = 500


def main():
    spec = os.environ.get("DEACTIVATE_SPEC", "")
    vendor, _, raw = spec.partition("|")
    if vendor not in ALLOWED:
        sys.exit(f"vendor not allowed: {vendor!r}")
    if not re.fullmatch(r"\d{1,9}(,\d{1,9})*", raw):
        sys.exit("ids must be comma separated digits")
    ids = sorted({int(x) for x in raw.split(",")})
    if len(ids) > MAX_IDS:
        sys.exit("too many ids")
    apply = os.environ.get("DEACTIVATE_APPLY") == "1"
    conn = connect()
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM vendors WHERE name = %s", (vendor,))
        vid = cur.fetchone()[0]
        cur.execute("SELECT id, title FROM products WHERE vendor_id = %s AND id = ANY(%s) AND is_active", (vid, ids))
        active = cur.fetchall()
        cur.execute("SELECT count(*) FROM products WHERE vendor_id = %s AND is_active", (vid,))
        before = cur.fetchone()[0]
        print(f"{vendor}: {len(ids)} ids given, {len(active)} are active products of this vendor; vendor has {before} active")
        for pid, t in active[:4]:
            print(f"  e.g. id {pid}: {t[:70]}")
        if apply and active:
            cur.execute("UPDATE products SET is_active = FALSE WHERE id = ANY(%s) AND vendor_id = %s", ([r[0] for r in active], vid))
            conn.commit()
            cur.execute("SELECT count(*) FROM products WHERE vendor_id = %s AND is_active", (vid,))
            print(f"deactivated {len(active)}; vendor now has {cur.fetchone()[0]} active")
        else:
            print("dry run, nothing written" if not apply else "nothing to deactivate")
    conn.close()


if __name__ == "__main__":
    main()
