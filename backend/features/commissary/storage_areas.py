# =============================================================================
# backend/features/commissary/storage_areas.py
# =============================================================================
# Storage areas: the places a commissary keeps stock (storage_areas_plan.md).
# Every commissary has a Main area (where production happens); sites are added
# by an admin. A count (inventory, a production run's End Inv) belongs to ONE
# area; NULL storage_area_id on a run / inventory means Main.
#
#   list_areas(conn, location_id, include_inactive=False) -> [area dict], Main first
#   ensure_main(conn, location_id, user)  -> Main's id (creates it when missing)
#   resolve_area(conn, location_id, area_id) -> area dict for a new run / inventory:
#        area_id None -> Main (or None when the location has no areas);
#        refuses an area of another location, or an inactive one (AreaError)
#   estimate_stock(conn, location_id, product_ids, exclude_po_id=None, exclude_item_id=None)
#        -> {(area_id, product_id): estimate} estimated on hand per area (see below)
# =============================================================================

import os
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text

from core.units import load_conversion_map, base_factor

STORE_TZ = os.environ.get('STORE_TIMEZONE', 'America/New_York')


class AreaError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def list_areas(conn, location_id, include_inactive=False):
    rows = conn.execute(text(f"""
        SELECT id, location_id, name, kind, restocked, notes, active, sort_order
        FROM storage_areas
        WHERE location_id = :lid {'' if include_inactive else 'AND active = TRUE'}
        ORDER BY (kind = 'main') DESC, sort_order, lower(name)
    """), {'lid': str(location_id)}).mappings().all()
    return [dict(r) for r in rows]


def ensure_main(conn, location_id, user=None):
    row = conn.execute(text("""
        SELECT id FROM storage_areas WHERE location_id = :lid AND kind = 'main'
    """), {'lid': str(location_id)}).fetchone()
    if row:
        return row.id
    return conn.execute(text("""
        INSERT INTO storage_areas (location_id, name, kind, restocked, sort_order, created_by)
        VALUES (:lid, 'Main', 'main', FALSE, 0, :by) RETURNING id
    """), {'lid': str(location_id), 'by': user}).fetchone().id


def resolve_area(conn, location_id, area_id):
    """The area a new production run / inventory is for (None: Main, or no areas at all)."""
    if area_id in (None, '', 'main'):
        row = conn.execute(text("""
            SELECT id, name, kind FROM storage_areas WHERE location_id = :lid AND kind = 'main'
        """), {'lid': str(location_id)}).mappings().fetchone()
        return dict(row) if row else None
    try:
        area_id = int(area_id)
    except (TypeError, ValueError):
        raise AreaError('Unknown storage area')
    row = conn.execute(text("""
        SELECT id, name, kind, active, location_id FROM storage_areas WHERE id = :id
    """), {'id': area_id}).mappings().fetchone()
    if not row or str(row['location_id']) != str(location_id):
        raise AreaError('That storage area does not belong to this location')
    if not row['active']:
        raise AreaError('That storage area is switched off')
    return {'id': row['id'], 'name': row['name'], 'kind': row['kind']}


# The moment a count stands for: when its inventory was submitted, but never later
# than the end of its count day (store time). Needs `c` (inventory_area_counts),
# `ivs` (its inventory_submissions row, LEFT JOIN) and the :tz param.
COUNTED_AT = ("LEAST(COALESCE(ivs.submitted_at, 'infinity'::timestamptz), "
              "((c.count_date + 1)::timestamp AT TIME ZONE :tz))")


def estimate_stock(conn, location_id, product_ids, exclude_po_id=None, exclude_item_id=None):
    """
    Estimated on hand per area and product, in the product's base unit:

        the area's latest count (on or before today)
      + made in production runs FOR that area after the count
      - picked from that area (store orders) after the count

    "After the count" is by TIME (user, Dec 18: picks made later the same day must
    come off). The count's moment = when its inventory was submitted (a run's End
    Inv is submitted with the run), but never later than the end of its count day
    (a count entered late for an earlier day still counts as that day's stock).
    Counts with no inventory behind them (history copied at go-live) = end of day.
    Made: runs dated after the count day, plus runs ON the count day saved after
    the count's moment (the run whose End Inv is the count is already in it).
    Picks: picked after the count's moment.
    Picks of cancelled orders, of exclude_po_id (the order being picked: the
    estimate is what was there for it) and of exclude_item_id (one line: what
    was there for that line, used by the below-zero stop) are not taken off.
    Restocks will be added here when they exist.

    Returns {(area_id, product_id): {
        'counted': bool,            False: no count yet, no estimate ('base' None)
        'count_date': 'YYYY-MM-DD' | None,
        'counted_at': ISO time | None,  the count's moment (see above)
        'base': float | None,       the estimate (base unit); None when not counted
                                    or a quantity has no conversion to the base unit
        'base_unit_id': int,
        'missing_conversion': bool,
    }} for every active area of the location and every product asked about.
    """
    pids = [int(p) for p in set(product_ids or []) if p is not None]
    areas = list_areas(conn, location_id)
    if not pids or not areas:
        return {}
    main = next((a['id'] for a in areas if a['kind'] == 'main'), None)
    today = datetime.now(ZoneInfo(STORE_TZ)).date().isoformat()
    params = {'lid': str(location_id), 'pids': pids, 'today': today, 'main': main,
              'tz': STORE_TZ, 'ex': exclude_po_id or 0, 'exi': exclude_item_id or 0}

    counts = conn.execute(text("""
        SELECT DISTINCT ON (c.storage_area_id, c.product_id)
               c.storage_area_id AS area_id, c.product_id, c.count_date,
               c.base_quantity, c.base_unit_id, """ + COUNTED_AT + """ AS counted_at
        FROM inventory_area_counts c
        JOIN storage_areas a ON a.id = c.storage_area_id AND a.active
        LEFT JOIN inventory_submissions ivs ON ivs.id = c.inventory_submission_id
        WHERE c.location_id = :lid AND c.product_id = ANY(:pids)
          AND c.count_date <= CAST(:today AS date) AND c.base_quantity IS NOT NULL
        ORDER BY c.storage_area_id, c.product_id, c.count_date DESC
    """), params).mappings().all()
    if not counts:
        made, picked = [], []
    else:
        latest = f"""
            latest AS (
                SELECT DISTINCT ON (c.storage_area_id, c.product_id)
                       c.storage_area_id AS area_id, c.product_id, c.count_date,
                       {COUNTED_AT} AS counted_at
                FROM inventory_area_counts c
                JOIN storage_areas a ON a.id = c.storage_area_id AND a.active
                LEFT JOIN inventory_submissions ivs ON ivs.id = c.inventory_submission_id
                WHERE c.location_id = :lid AND c.product_id = ANY(:pids)
                  AND c.count_date <= CAST(:today AS date) AND c.base_quantity IS NOT NULL
                ORDER BY c.storage_area_id, c.product_id, c.count_date DESC
            )"""
        made = conn.execute(text(f"""
            WITH {latest}
            SELECT l.area_id, l.product_id, ri.base_unit_id,
                   SUM(ri.base_quantity) AS qty
            FROM production_run_items ri
            JOIN production_runs pr ON pr.id = ri.run_id AND pr.location_id = :lid
            JOIN latest l ON l.product_id = ri.product_id
                         AND l.area_id = COALESCE(pr.storage_area_id, :main)
            WHERE (pr.production_date > l.count_date
                   OR (pr.production_date = l.count_date
                       AND COALESCE(pr.submitted_at, pr.updated_at) > l.counted_at))
              AND pr.production_date <= CAST(:today AS date)
              AND ri.quantity > 0
            GROUP BY l.area_id, l.product_id, ri.base_unit_id
        """), params).mappings().all()
        picked = conn.execute(text(f"""
            WITH {latest}
            SELECT l.area_id, l.product_id, pk.base_unit_id,
                   SUM(pk.base_quantity) AS qty,
                   COUNT(*) FILTER (WHERE pk.base_quantity IS NULL) AS unconverted
            FROM purchase_order_item_picks pk
            JOIN purchase_order_items i ON i.id = pk.purchase_order_item_id
            JOIN purchase_orders po     ON po.id = i.purchase_order_id
                                       AND po.status <> 'cancelled' AND po.id <> :ex
                                       AND i.id <> :exi
            JOIN latest l ON l.area_id = pk.storage_area_id AND l.product_id = i.product_id
            WHERE pk.picked_at > l.counted_at
            GROUP BY l.area_id, l.product_id, pk.base_unit_id
        """), params).mappings().all()

    base_units = {r[0]: r[1] for r in conn.execute(text(
        "SELECT id, base_unit_id FROM products WHERE id = ANY(:pids)"), {'pids': pids}).fetchall()}
    unit_ids = {r['base_unit_id'] for r in list(counts) + list(made) + list(picked)} - {None}
    conv = load_conversion_map(conn, pids, unit_ids, set(base_units.values()) - {None}) if unit_ids else {}

    def to_base(qty, unit_id, pid):
        if qty is None:
            return None
        f = base_factor(conv, unit_id, base_units.get(pid), pid)
        return None if f is None else float(qty) * f

    out = {}
    for a in areas:
        for pid in pids:
            out[(a['id'], pid)] = {'counted': False, 'count_date': None, 'counted_at': None, 'base': None,
                                   'base_unit_id': base_units.get(pid), 'missing_conversion': False}
    for r in counts:
        e = out.get((r['area_id'], r['product_id']))
        if e is None:
            continue
        e['counted'], e['count_date'] = True, str(r['count_date'])[:10]
        ca = r['counted_at']
        e['counted_at'] = ca.isoformat() if hasattr(ca, 'isoformat') else (str(ca) if ca else None)
        e['base'] = to_base(r['base_quantity'], r['base_unit_id'], r['product_id'])
        if e['base'] is None:
            e['missing_conversion'] = True
    for rows, sign in ((made, 1), (picked, -1)):
        for r in rows:
            e = out.get((r['area_id'], r['product_id']))
            if e is None or not e['counted']:
                continue
            q = to_base(r['qty'], r['base_unit_id'], r['product_id']) if r['qty'] is not None else 0.0
            if q is None or r.get('unconverted'):
                e['missing_conversion'] = True
            if e['base'] is not None and q is not None:
                e['base'] += sign * q
    for e in out.values():
        if e['missing_conversion']:
            e['base'] = None
        elif e['base'] is not None:
            e['base'] = round(e['base'], 4)
    return out
