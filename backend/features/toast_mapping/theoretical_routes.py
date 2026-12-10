# =============================================================================
# backend/features/toast_mapping/theoretical_routes.py
# =============================================================================
# Theoretical usage, calculated LIVE when asked (theoretical_service.py has
# the rules). Admins only for now.
#
# POST /api/theoretical/run  body:
#   {"source": "sales",                         Toast sales
#    "stores": ["<store guid>", ...] | "all",
#    "first_day": "2026-11-30", "last_day": "2026-12-03",   days the orders were made
#                                               (estimated fulfillment time, store time zone)
#    "first_time": "11:00", "last_time": "14:00",   optional, local: start at first_time on
#                                               the first day, stop before last_time on the
#                                               last day (none = whole days)
#    "dining_options": ["<guid>", ...],         optional
#    "level": "store" | "commissary",           default store
#    "use_drafts": false,                       true = recipe drafts instead of published
#    "by_day": false}                           true = also per product per business date
#
#   {"source": "order",                         a hand-built order ("what would I need")
#    "day": "2026-12-10",                       which recipe versions / rules (default today)
#    "items": [{"item_guid", "menu_group_guid", "quantity",
#               "options": [{"guid", "option_group_guid", "quantity", "options": [...]}]}],
#    "level": ..., "use_drafts": ...}
#
# Answer: products (base quantity + base unit, and the same in the unit the
# store counts / orders it in: qty + unit, see add_display_units; where they
# were used), unmapped
# (sold with no rule, most sold first), problems (lines that could not be used:
# no conversion, product missing ...), coverage (% of items / options sold that
# have a rule), the safety-floor count, and timing (seconds per step: reading
# the sales (one query per store on the sales server, one store at a time),
# translating, other).
#
# Count windows: counts happen at night after close, so a count-to-count window
# covers business days (start count day + 1) .. end count day. The caller picks
# the days; this file does not shift them.
#
# Endpoints in this file:
#   POST /api/theoretical/run              run_theoretical
#   GET  /api/theoretical/dining-options   list_dining_options
# compare_runs(conn, data, ...) is also used by the recipe and mapping previews.
# =============================================================================

import logging
import os
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request
from sqlalchemy import text

from core.auth import admin_required
from core.database import get_engine
from features.toast_mapping.theoretical_service import (
    Catalog, Translation, SalesReadError, iter_sales, build_order_selections, menu_names)

logger = logging.getLogger(__name__)

bp = Blueprint('theoretical_routes', __name__, url_prefix='/api')

STORE_TZ = os.environ.get('STORE_TIMEZONE', 'America/New_York')
MAX_DAYS = 92


def _today():
    return datetime.now(ZoneInfo(STORE_TZ)).date()


def _day(v):
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


class InputError(Exception):
    pass


@bp.app_errorhandler(SalesReadError)
def _sales_read_error(e):
    """Any page that reads sales (theoretical runs, the To map queue, change previews)."""
    logger.warning('sales read failed: %s', e)
    return jsonify({'error': str(e)}), 502


def timing_summary(stats, translate_s, total_s):
    """Seconds per step, shown on the page and logged, to see where a slow run spends its time."""
    out = {k: (round(v, 2) if k.endswith('_s') else v) for k, v in stats.items()}
    out['translate_s'] = round(translate_s, 2)
    out['total_s'] = round(total_s, 2)
    known = stats.get('read_s', 0) + translate_s
    out['other_s'] = round(max(total_s - known, 0), 2)
    logger.info('theoretical timing: %s', out)
    return out


def all_stores(conn):
    return [r[0] for r in conn.execute(text("""
        SELECT store_guid::text FROM locations WHERE store_guid IS NOT NULL AND is_commissary IS NOT TRUE
    """)).fetchall()]


def sales_period(conn, data, default_days=None):
    """(stores, first_day, last_day, dining_options) from a request body."""
    stores = data.get('stores') or 'all'
    if stores == 'all':
        stores = all_stores(conn)
    if not isinstance(stores, list) or not stores:
        raise InputError('Pick at least one store')
    last = _day(data.get('last_day'))
    first = _day(data.get('first_day'))
    if default_days and not first and not last:
        last = _today() - timedelta(days=1)
        first = last - timedelta(days=default_days - 1)
    if not first or not last:
        raise InputError('first_day and last_day are required (YYYY-MM-DD)')
    if first > last:
        raise InputError('first_day is after last_day')
    if (last - first).days + 1 > MAX_DAYS:
        raise InputError(f'At most {MAX_DAYS} days at a time')
    return stores, first, last, data.get('dining_options') or None


def sales_times(data, first, last):
    """(first_time, last_time) as 'HH:MM' or None, checked."""
    out = []
    for k in ('first_time', 'last_time'):
        v = (data.get(k) or '').strip()[:5]
        if v:
            try:
                datetime.strptime(v, '%H:%M')
            except ValueError:
                raise InputError(f'{k} must be HH:MM')
        out.append(v or None)
    if first == last and out[0] and out[1] and out[1] <= out[0]:
        raise InputError('The end time is not after the start time')
    return out[0], out[1]


@bp.route('/theoretical/run', methods=['POST'])
@admin_required
def run_theoretical():
    data = request.get_json(silent=True) or {}
    level = data.get('level') or 'store'
    if level not in ('store', 'commissary'):
        return jsonify({'error': 'level is store or commissary'}), 400
    t0 = time.perf_counter()
    stats, tr_s = {}, 0.0
    try:
        with get_engine().connect() as conn:
            cat = Catalog(conn, use_drafts=bool(data.get('use_drafts')))
            tr = Translation(cat, level=level, by_day=bool(data.get('by_day')), names=menu_names(conn))
            if (data.get('source') or 'sales') == 'order':
                day = _day(data.get('day')) or _today()
                tr.add(build_order_selections(data.get('items') or [], day))
                period = {'source': 'order', 'day': day}
            else:
                stores, first, last, dos = sales_period(conn, data)
                t_first, t_last = sales_times(data, first, last)
                for batch in iter_sales(conn, stores, first, last, dos, stats=stats,
                                        first_time=t_first, last_time=t_last):
                    t = time.perf_counter()
                    tr.add(batch)
                    tr_s += time.perf_counter() - t
                period = {'source': 'sales', 'stores': stores, 'first_day': first, 'last_day': last,
                          'first_time': t_first, 'last_time': t_last, 'dining_options': dos}
    except InputError as e:
        return jsonify({'error': str(e)}), 400
    t = time.perf_counter()
    res = tr.result()
    tr_s += time.perf_counter() - t
    res['period'] = period
    one_store = period.get('stores')[0] if period.get('stores') and len(period['stores']) == 1 else None
    with get_engine().connect() as conn:
        add_display_units(conn, cat, res['products'], one_store)
    res['timing'] = timing_summary(stats, tr_s, time.perf_counter() - t0)
    res['seconds'] = res['timing']['total_s']
    return jsonify(res)


def add_display_units(conn, cat, products, location_id=None):
    """Give each product its amounts in the unit the store works in, the same rule
    as the Usage and Inventory pages: the product's inventory unit if set, else the
    store's own vendor item's order unit (one store only), else the active vendor
    item's order unit, else the base unit. A unit with no conversion to the base
    falls back to the base. Adds qty, unit, unit_source and to_unit (base x to_unit
    = qty), and converts used_in / via amounts the same way."""
    if not products:
        return
    rows = conn.execute(text("""
        SELECT p.id,
               p.inventory_unit_id, lvi_vi.order_unit_id AS store_unit_id, vi.order_unit_id AS vendor_unit_id
        FROM products p
        LEFT JOIN location_vendor_items lvi
               ON lvi.product_id = p.id AND lvi.location_id = :loc AND lvi.active
        LEFT JOIN vendor_items lvi_vi ON lvi_vi.id = lvi.vendor_item_id
        LEFT JOIN vendor_items vi     ON vi.product_id = p.id AND vi.active
        WHERE p.id = ANY(:pids)
    """), {'loc': location_id, 'pids': [p['product_id'] for p in products]}).mappings().all()
    pick = {}
    for r in rows:
        for uid, src in ((r['inventory_unit_id'], 'product setting'), (r['store_unit_id'], 'store order unit'),
                         (r['vendor_unit_id'], 'order unit')):
            if uid:
                pick.setdefault(r['id'], (uid, src))
                break
    for p in products:
        uid, src = pick.get(p['product_id'], (None, None))
        f = cat.factor(uid, p['base_unit_id'], p['product_id']) if uid else None   # 1 unit = f base
        if not f:
            uid, src, f = p['base_unit_id'], 'base unit', 1.0
        to_unit = 1.0 / f
        p.update(qty=round(p['base_qty'] * to_unit, 4), unit=cat.unit_name(uid), unit_source=src,
                 to_unit=to_unit)
        for u in p['used_in']:
            u['qty'] = round(u['amount'] * to_unit, 4)
        for v in p['via']:
            v['qty'] = round(v['amount'] * to_unit, 4)


@bp.route('/theoretical/dining-options', methods=['GET'])
@admin_required
def list_dining_options():
    with get_engine().connect() as conn:
        rows = conn.execute(text("SELECT guid::text AS guid, name FROM toast_dining_options ORDER BY name")).mappings().all()
    return jsonify({'dining_options': [dict(r) for r in rows]})


def compare_runs(conn, data, draft_recipe_ids=None, apply_change=None):
    """Theoretical usage of a sales period now vs. after a change. Body as /theoretical/run
    (default: all stores, the last 7 days). The change is either some recipe drafts
    (draft_recipe_ids) or apply_change(conn): database changes made on this connection
    (the caller commits them, or lets them roll back for a preview).
    Returns product changes (biggest first) and both coverages."""
    stores, first, last, dos = sales_period(conn, data, default_days=7)
    level = data.get('level') or 'store'
    names = menu_names(conn)
    before_cat = Catalog(conn)
    if apply_change:
        apply_change(conn)
        after_cat = Catalog(conn)
    else:
        after_cat = Catalog(conn, draft_ids=set(draft_recipe_ids or ()))
    tb = Translation(before_cat, level=level, names=names)
    ta = Translation(after_cat, level=level, names=names)
    for batch in iter_sales(conn, stores, first, last, dos):
        tb.add(batch)
        ta.add(batch)
    before, after = tb.result(), ta.result()
    b = {p['product_id']: p for p in before['products']}
    a = {p['product_id']: p for p in after['products']}
    changes = []
    for pid in set(a) | set(b):
        qb = b.get(pid, {}).get('base_qty', 0.0)
        qa = a.get(pid, {}).get('base_qty', 0.0)
        if abs(qa - qb) > 1e-6:
            p = a.get(pid) or b.get(pid)
            changes.append({'product_id': pid, 'name': p['name'], 'base_unit': p['base_unit'],
                            'before': round(qb, 4), 'after': round(qa, 4), 'change': round(qa - qb, 4),
                            'change_pct': round(100 * (qa - qb) / qb, 1) if qb else None})
    changes.sort(key=lambda x: -abs(x['change_pct'] if x['change_pct'] is not None else 1e9))
    return {'period': {'stores': len(stores), 'first_day': first, 'last_day': last, 'level': level},
            'changes': changes,
            'coverage_before': before['coverage'], 'coverage_after': after['coverage'],
            'problems_after': after['problems'][:20]}
