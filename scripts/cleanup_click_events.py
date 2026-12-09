#!/usr/bin/env python3
"""
Weekly privacy cleanup of click_events older than 90 days.

Does NOT delete the rows — vendor_id, product_id, is_billable,
charged_rate_eur and clicked_at are a direct vendor's billing history and
a dispute needs to be answerable from old data, not just recent data.
Only ip_hash and user_agent (the personal-ish fields) get cleared, once
they're old enough that keeping them no longer serves any purpose GDPR
would recognize.
"""
import os
import psycopg2

DATABASE_URL = os.environ.get("RAILWAY_DATABASE_URL") or os.environ.get("DATABASE_URL")

def main():
    print("Connecting to database...")
    conn = psycopg2.connect(
        DATABASE_URL,
        keepalives=1,
        keepalives_idle=60,
        keepalives_interval=10,
        keepalives_count=5,
        connect_timeout=30,
    )
    cur = conn.cursor()

    cur.execute("""
        UPDATE click_events
        SET ip_hash = NULL, user_agent = NULL
        WHERE clicked_at < CURRENT_DATE - INTERVAL '90 days'
          AND (ip_hash IS NOT NULL OR user_agent IS NOT NULL)
    """)
    anonymized = cur.rowcount
    conn.commit()

    cur.close()
    conn.close()
    print(f"Done — {anonymized} old click_events rows anonymized (ip_hash/user_agent cleared)")

if __name__ == "__main__":
    main()
