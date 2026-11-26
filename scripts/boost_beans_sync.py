#!/usr/bin/env python3
"""
Syncs Boost's live Green Bean catalog (boost.stronghold.coffee) into
green_bean_inventory.db's `beans` table AND keeps current_stock_kg
reconciled against Boost's own reported totalAmount for every bean,
new or already known -- one unified mechanism, one source of truth
for "how much of this bean do we have", refreshed hourly.

Boost is NOT the single source of truth for a bean's DESCRIPTIVE metadata
(see cukru-boost-roasting skill) -- Marcin curates country/region/variety/
farm by hand once a bean exists locally, and this script never touches
those fields for an already-known bean. But Boost IS treated as the
source of truth for the QUANTITY, same as the manual '✎ koryguj' button --
both go through inventory_sync.adjust_bean_stock(), which always records
a single 'adjustment' stock_movement for the delta and recomputes, never
a raw overwrite. This means an hourly Boost reconciliation and a manual
correction behave identically and never fight each other -- whichever
ran most recently just wins with one more adjustment row, and the full
history of both is visible in the bean's movement log.

For a brand-new code (not yet in `beans`):
  - insert it with country/processing straight from Boost, status='active'
  - adjust_bean_stock() to Boost's totalAmount (source='boost_api', seeds
    the starting quantity from 0)

For an ALREADY-KNOWN code:
  - backfill boost_bean_cd if it was still NULL (first time we see the
    live link) -- never touch full_name/country/region/variety/processing/
    farm/status, all of which may have been hand-corrected by Marcin
  - adjust_bean_stock() to Boost's totalAmount (source='boost_api_reconcile')
    -- a no-op when Boost's number already matches what's computed locally,
    so a bean nobody touched in Boost doesn't accumulate pointless rows

Safe to run repeatedly (idempotent) -- matches purely on `code`, and
adjust_bean_stock() itself no-ops on a zero delta.

Usage:
  python3 boost_beans_sync.py             # normal run, prints only if something changed
  python3 boost_beans_sync.py --quiet     # suppress the "nothing changed" line too
"""
import os
import sys
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common.config import INV_DB_PATH as INV_DB  # noqa: E402
from boost_build_db import login_and_get_cookies, BASE_URL  # noqa: E402
from inventory_sync import adjust_bean_stock  # noqa: E402


def fetch_boost_catalog():
    import httpx
    cookies = login_and_get_cookies()
    resp = httpx.get(
        f"{BASE_URL}/rstry/bean/green/status/list.sq",
        params={"rc": "w0", "beanNickname": ""},
        cookies=cookies,
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json().get("rstryGrnBeans", [])


def sync_beans(quiet=False):
    catalog = fetch_boost_catalog()

    inv_conn = sqlite3.connect(INV_DB)
    inv_cur = inv_conn.cursor()

    known = {r[0]: r[1] for r in inv_cur.execute("SELECT code, boost_bean_cd FROM beans").fetchall()}

    added = []
    linked = []
    reconciled = []

    for item in catalog:
        nickname = (item.get("nickname") or "").strip()
        if not nickname:
            continue
        boost_cd = item.get("rstryGrnBeanCd")
        country = (item.get("prodNationName") or "").strip().title() or None
        processing = (item.get("prcsName") or "").strip() or None
        total_amount = item.get("totalAmount")
        if total_amount is None:
            continue

        if nickname not in known:
            inv_cur.execute(
                "INSERT INTO beans (code, full_name, country, processing, status, boost_bean_cd, "
                "current_stock_kg, source_note) VALUES (?, ?, ?, ?, 'active', ?, 0, 'auto-dodane z katalogu Boost')",
                (nickname, nickname, country, processing, boost_cd),
            )
            inv_conn.commit()
            delta = adjust_bean_stock(
                inv_conn, nickname, total_amount,
                notes="stan początkowy wg katalogu Boost", source="boost_api",
            )
            added.append(nickname)
        else:
            if known[nickname] is None and boost_cd:
                inv_cur.execute("UPDATE beans SET boost_bean_cd=? WHERE code=?", (boost_cd, nickname))
                inv_conn.commit()
                linked.append(nickname)
            delta = adjust_bean_stock(
                inv_conn, nickname, total_amount,
                notes="synchronizacja ilości z katalogu Boost (co 1h)", source="boost_api_reconcile",
            )
            if delta is not None:
                reconciled.append((nickname, delta))

    inv_conn.close()

    if added:
        print(f"Magazyn: dodano {len(added)} nowych ziaren z katalogu Boost: {', '.join(added)}")
    if linked:
        print(f"Magazyn: podlinkowano boost_bean_cd dla {len(linked)} istniejących ziaren: {', '.join(linked)}")
    if reconciled:
        details = ", ".join(f"{code} ({delta:+.3f}kg)" for code, delta in reconciled)
        print(f"Magazyn: skorygowano ilość dla {len(reconciled)} ziaren wg Boost: {details}")
    if not added and not linked and not reconciled and not quiet:
        print("Magazyn: katalog Boost bez zmian.")

    return added, linked, reconciled


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--quiet", action="store_true", help="Suppress output when nothing changed")
    args = parser.parse_args()
    sync_beans(quiet=args.quiet)


if __name__ == "__main__":
    main()
