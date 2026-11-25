#!/usr/bin/env python3
"""
Syncs Boost's live Green Bean catalog (boost.stronghold.coffee) into
green_bean_inventory.db's `beans` table.

Boost is NOT the single source of truth for a bean's full metadata (see
cukru-boost-roasting skill) -- Marcin curates country/region/variety/farm
by hand once a bean exists locally. This script's only job is to make sure
a bean that appears in Boost's catalog but is NOT YET known locally gets
auto-created, so new deliveries (e.g. a fresh short code like "BS1817")
show up in the webapp without someone noticing roasts failing to sync and
asking for it manually.

For a brand-new code (not yet in `beans`):
  - insert it with country/processing straight from Boost, status='active'
  - seed one 'delivery' stock_movement for Boost's reported totalAmount
    (only when positive) so current_stock_kg starts in the right ballpark
  - recompute_bean_stats() for it

For an ALREADY-KNOWN code:
  - only backfill boost_bean_cd if it was still NULL (first time we see the
    live link) -- never touch full_name/country/region/variety/processing/
    farm/status, all of which may have been hand-corrected by Marcin and
    must not be silently overwritten by Boost's own (often sparser) data.

Safe to run repeatedly (idempotent) -- matches purely on `code`.

Usage:
  python3 boost_beans_sync.py             # normal run, prints only if something changed
  python3 boost_beans_sync.py --quiet     # suppress the "nothing changed" line too
"""
import os
import sys
import sqlite3
import argparse
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common.config import INV_DB_PATH as INV_DB  # noqa: E402
from boost_build_db import login_and_get_cookies, BASE_URL  # noqa: E402
from inventory_sync import recompute_bean_stats  # noqa: E402

WARSAW_TZ = ZoneInfo("Europe/Warsaw")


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
    now_iso = datetime.now(WARSAW_TZ).isoformat()

    for item in catalog:
        nickname = (item.get("nickname") or "").strip()
        if not nickname:
            continue
        boost_cd = item.get("rstryGrnBeanCd")
        country = (item.get("prodNationName") or "").strip().title() or None
        processing = (item.get("prcsName") or "").strip() or None
        total_amount = item.get("totalAmount") or 0

        if nickname not in known:
            inv_cur.execute(
                "INSERT INTO beans (code, full_name, country, processing, status, boost_bean_cd, source_note) "
                "VALUES (?, ?, ?, ?, 'active', ?, 'auto-dodane z katalogu Boost')",
                (nickname, nickname, country, processing, boost_cd),
            )
            if total_amount and total_amount > 0:
                inv_cur.execute(
                    "INSERT INTO stock_movements (bean_code, movement_type, amount_kg, movement_date, notes, source) "
                    "VALUES (?, 'delivery', ?, ?, 'stan początkowy wg katalogu Boost', 'boost_api')",
                    (nickname, total_amount, now_iso),
                )
            added.append(nickname)
        elif known[nickname] is None and boost_cd:
            inv_cur.execute("UPDATE beans SET boost_bean_cd=? WHERE code=?", (boost_cd, nickname))
            linked.append(nickname)

    inv_conn.commit()

    for code in added:
        recompute_bean_stats(inv_conn, code)
    inv_conn.commit()
    inv_conn.close()

    if added:
        print(f"Magazyn: dodano {len(added)} nowych ziaren z katalogu Boost: {', '.join(added)}")
    if linked:
        print(f"Magazyn: podlinkowano boost_bean_cd dla {len(linked)} istniejących ziaren: {', '.join(linked)}")
    if not added and not linked and not quiet:
        print("Magazyn: katalog Boost bez zmian (brak nowych ziaren).")

    return added, linked


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--quiet", action="store_true", help="Suppress output when nothing changed")
    args = parser.parse_args()
    sync_beans(quiet=args.quiet)


if __name__ == "__main__":
    main()
