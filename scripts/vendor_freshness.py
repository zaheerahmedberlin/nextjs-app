"""Read-only report: which vendors' products are not being refreshed?

Found 2026-12-06: 0815 and Contorion (never refreshed since August), GERMENS,
isinwheel.DE, Tsarbomba and Sparkle (failing syncs for weeks) were all stale
without anything turning red. This lists every vendor with active products,
how it is kept up to date, when anything of it last changed and how much of it
has not changed for a week / a month.

updated_at is bumped by the importers (and by the manual refresher only when a
price or stock changes), so a vendor with stable prices can look older than it
is; read "source" together with the dates. 'NOBODY' = no feed_url and no refresh
script: nothing updates it automatically.
"""
from import_awin_feeds import connect

MANUAL_REFRESH = {"0815 DE", "Contorion DE"}               # refresh_manual_vendors.py
SHOPIFY_FEED = {"Tsarbomba", "Sparkle GmbH"}               # refresh_shopify_vendors.py (AWIN feed)


def main():
    conn = connect()
    conn.set_session(readonly=True)
    with conn.cursor() as cur:
        cur.execute("""
            SELECT v.name, (v.feed_url IS NOT NULL AND v.feed_url <> '') AS has_feed, v.is_active,
                   count(*) FILTER (WHERE p.is_active) AS active,
                   count(*) FILTER (WHERE p.is_active AND p.in_stock) AS in_stock,
                   max(p.updated_at) FILTER (WHERE p.is_active) AS last_update,
                   count(*) FILTER (WHERE p.is_active AND p.in_stock AND p.updated_at < now() - interval '7 days') AS old7,
                   count(*) FILTER (WHERE p.is_active AND p.in_stock AND p.updated_at < now() - interval '30 days') AS old30
            FROM vendors v JOIN products p ON p.vendor_id = v.id
            GROUP BY v.id, v.name, v.feed_url, v.is_active
            HAVING count(*) FILTER (WHERE p.is_active) > 0""")
        rows = cur.fetchall()
    conn.close()

    out = []
    for name, has_feed, v_active, active, in_stock, last, old7, old30 in rows:
        if name in MANUAL_REFRESH:
            source = "manual refresher"
        elif name in SHOPIFY_FEED:
            source = "AWIN feed (script)"
        elif has_feed:
            source = "feed"
        else:
            source = "NOBODY"
        share7 = old7 / in_stock if in_stock else 0.0
        out.append((share7, name, source, active, in_stock, last, old7, old30, v_active))
    out.sort(key=lambda r: (r[2] != "NOBODY", -r[0], r[1]))

    print(f"{'vendor':28} {'source':18} {'active':>7} {'instock':>8} {'last change':16} {'>7d':>6} {'>30d':>6}  flag")
    flagged = 0
    for share7, name, source, active, in_stock, last, old7, old30, v_active in out:
        flag = ""
        if source == "NOBODY":
            flag = "NOT REFRESHED"
        elif share7 > 0.2:
            flag = "MANY STALE"
        elif last is not None and (last.tzinfo and (__import__("datetime").datetime.now(last.tzinfo) - last).days > 3):
            flag = "NO CHANGE >3d"
        if not v_active:
            flag = (flag + " vendor inactive").strip()
        flagged += bool(flag)
        print(f"{name[:28]:28} {source:18} {active:>7} {in_stock:>8} {str(last)[:16]:16} {old7:>6} {old30:>6}  {flag}")
    print(f"\n{len(out)} vendors with active products, {flagged} flagged")


if __name__ == "__main__":
    main()
