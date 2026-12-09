#!/usr/bin/env python3
# =============================================================================
# backend/tools/sync_toast_menu.py
# =============================================================================
# Refresh SupplyTrain's copy of the Toast menu (toast_menu_entities and
# toast_menu_links) from every store. The Toast Mapping page has the same
# action (POST /api/toast-menu/refresh); this is for the first load and for
# loading saved menu files.
#
#   cd backend
#   python tools/sync_toast_menu.py                 # every store in locations, from Toast
#   python tools/sync_toast_menu.py --json-dir DIR  # read DIR/<store_guid>.json instead
#                                                   # (the files toast_menu_sync.py --save-json writes)
#   python tools/sync_toast_menu.py --dry-run       # read and count, write nothing
#
# Only when EVERY store (locations, not the commissary) was read is anything
# not seen marked "off the menu"; otherwise the refresh only adds and updates.
# =============================================================================
import argparse, glob, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sqlalchemy import text                                   # noqa: E402
from core.database import engine                              # noqa: E402
from features.toast_mapping.toast_menu_service import parse_menus, write_menu, fetch_menus  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--json-dir')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    with engine.connect() as conn:
        stores = [r[0] for r in conn.execute(text(
            "SELECT store_guid::text FROM locations WHERE store_guid IS NOT NULL AND is_commissary IS NOT TRUE"
        )).fetchall()]
    if a.json_dir:
        responses = {}
        for f in sorted(glob.glob(os.path.join(a.json_dir, '*.json'))):
            with open(f, encoding='utf-8') as fh:
                responses[os.path.splitext(os.path.basename(f))[0]] = json.load(fh)
        # a store with no file was not read: then nothing is marked off the menu
        errors = {s: 'no file in --json-dir' for s in stores if s not in responses}
    else:
        responses, errors = fetch_menus(stores)
    for s, e in errors.items():
        print(f'  ! {s}: {e}')
    snap = parse_menus(responses)
    print(f'{len(responses)} store menus read: {len(snap.entities)} menu entries, {len(snap.links)} links')
    if a.dry_run:
        print('dry run: nothing written')
        return
    with engine.begin() as conn:
        res = write_menu(conn, snap, full=not errors)
        conn.execute(text("""
            INSERT INTO recipe_change_log (changed_by, object_type, action, summary, details)
            VALUES ('tools/sync_toast_menu.py', 'menu', 'refreshed', :s, CAST(:d AS jsonb))
        """), {'s': f"{res['new_total']} new, {res['off_menu_now']} off the menu",
               'd': json.dumps({k: v for k, v in res.items() if k != 'new_items'})})
    print(json.dumps({k: (v if k != 'new_items' else len(v)) for k, v in res.items()}, indent=1))
    if errors:
        print(f'{len(errors)} store(s) not read, so nothing was marked off the menu (only added and updated).')


if __name__ == '__main__':
    main()
