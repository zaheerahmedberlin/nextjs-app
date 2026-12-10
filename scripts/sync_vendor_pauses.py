"""One-time catch-up: vendors that were deactivated BEFORE "deactivating a vendor
pauses its products" existed still have visible products. For every inactive
vendor, switch its active products off and mark them paused_by_vendor, exactly as
lib/vendorState.js setVendorActive() does going forward (so reactivating the vendor
restores them). Default is a dry run that only prints what it would do;
SYNC_APPLY=1 writes. Reversible: reactivating the vendor restores the products."""
import os

from import_awin_feeds import connect


def main():
    apply = os.environ.get("SYNC_APPLY") == "1"
    conn = connect()
    with conn.cursor() as cur:
        cur.execute("""
            SELECT v.id, v.name, v.paused_reason,
                   count(p.id) FILTER (WHERE p.is_active) AS active_products
            FROM vendors v LEFT JOIN products p ON p.vendor_id = v.id
            WHERE NOT v.is_active
            GROUP BY v.id ORDER BY active_products DESC, v.name""")
        rows = cur.fetchall()
        print(f"{len(rows)} inactive vendors")
        total = 0
        for vid, name, reason, active in rows:
            print(f"  {name:<30} paused_reason={reason or '-':<14} active products still visible: {active}")
            total += active
            if apply and active:
                cur.execute("""UPDATE products SET is_active = FALSE, paused_by_vendor = TRUE
                               WHERE vendor_id = %s AND is_active""", (vid,))
        print(f"total products {'paused' if apply else 'that would be paused'}: {total}")
        if apply:
            conn.commit()
    conn.close()


if __name__ == "__main__":
    main()
