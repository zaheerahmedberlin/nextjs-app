#!/usr/bin/env python3
"""
One-time backfill: anonymize click_events rows that were never going to be
billable (every network-vendor click recorded before #46, plus any bot/
duplicate click already filtered out) instead of leaving their ip_hash/
user_agent to sit untouched for up to 90 days until the regular weekly
cleanup (cleanup_click_events.py) reaches them. Safe to run more than once.

Skips any row whose vendor has source='direct' — a non-billable row for a
direct vendor (bot or deduped click) is exactly the evidence a billing
dispute would need, user_agent included, and that vendor hasn't had 90
days of retention yet just because this ran. At the point this file was
written no direct vendor existed, so this was a no-op distinction; keep
the filter even once one does.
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
        UPDATE click_events ce
        SET ip_hash = NULL, user_agent = NULL
        WHERE ce.is_billable IS NOT TRUE
          AND (ce.ip_hash IS NOT NULL OR ce.user_agent IS NOT NULL)
          AND NOT EXISTS (
            SELECT 1 FROM vendors v WHERE v.id = ce.vendor_id AND v.source = 'direct'
          )
    """)
    anonymized = cur.rowcount
    conn.commit()

    cur.close()
    conn.close()
    print(f"Done — {anonymized} non-billable click_events rows anonymized (ip_hash/user_agent cleared)")

if __name__ == "__main__":
    main()
