#!/usr/bin/env python3
"""
One-time backfill: anonymize click_events rows that were never going to be
billable (every network-vendor click recorded before #46, plus any bot/
duplicate click already filtered out) instead of leaving their ip_hash/
user_agent to sit untouched for up to 90 days until the regular weekly
cleanup (cleanup_click_events.py) reaches them. Safe to run more than
once — a second run finds nothing left to anonymize.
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
        WHERE is_billable IS NOT TRUE
          AND (ip_hash IS NOT NULL OR user_agent IS NOT NULL)
    """)
    anonymized = cur.rowcount
    conn.commit()

    cur.close()
    conn.close()
    print(f"Done — {anonymized} non-billable click_events rows anonymized (ip_hash/user_agent cleared)")

if __name__ == "__main__":
    main()
