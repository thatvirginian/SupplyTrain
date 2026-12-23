# =============================================================================
# backend/features/catalog/product_count_sheet_routes.py
# =============================================================================
# Count Sheets button + popup on the product page (admin; frontend ProductCountSheets.jsx): where and when ONE product is
# counted, store by store, read from the existing order sheet templates, and
# bulk changes to those templates in one save.
#
# Templates only decide HOW and WHEN a product is counted (which sheet, section,
# count units, on which days). Who it is ordered from stays the store's vendor
# item (Location Assignments); nothing here changes it. It is returned only so
# the popup can show it, greyed, for context.
#
# Tables used (no new tables): sheet_templates, sheet_template_locations
# (store + schedule), sheet_sections, sheet_section_items (template line),
# sheet_section_item_units (count units of a line).
#
# Endpoints in this file:
#   GET   /api/products/<int:product_id>/count-sheets          get_product_count_sheets
#         per store: the lines this product has (template, schedule, section,
#         units), the store's templates (move / add targets), its vendor (context),
#         plus lines on templates no store uses, and same-day double counts.
#   POST  /api/products/<int:product_id>/count-sheets/apply    apply_product_count_sheets
#         {remove_item_ids: [item_id],
#          add: [{template_id, section_id | new_section_name, unit_ids: [...],
#                 after_item_id?: item_id (default: end of the section)}],
#          set_units: [{item_id, unit_ids: [...]}]}
#         One transaction: all of it or nothing. "Move for stores" = remove + add.
# =============================================================================

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import logging
import os

from flask import Blueprint, jsonify, request
from sqlalchemy import text

from core.auth import admin_required
from core.database import get_engine
from core.units import load_unit_choices, load_base_units, load_conversion_map, base_factor

logger = logging.getLogger(__name__)

bp = Blueprint('product_count_sheet_routes', __name__, url_prefix='/api')

LOOKAHEAD_DAYS = 56          # same-day double counts are looked for in the next 8 weeks
DAY_ABBR = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa']   # 0 = Sunday (sheet_template_locations.days)


class _Refused(Exception):
    """A change that can't be made; the message is shown to the admin, nothing is saved."""


def _today():
    return datetime.now(ZoneInfo(os.environ.get('STORE_TIMEZONE', 'America/New_York'))).date()


def _days_list(value):
    """sheet_template_locations.days as sorted ints (arrives as a list or as '{1,3,5}')."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [v for v in value.strip('{}').split(',') if v.strip()]
    return sorted(int(v) for v in value)


def _as_date(v):
    if v is None:
        return None
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _schedule(row):
    """A store's schedule for a template, for the API, with a short label."""
    days   = _days_list(row['days'])
    every  = row['repeat_every']
    start  = _as_date(row['start_date'])
    if every:
        label = f'Every {every} days from {start.month}/{start.day}/{start.year % 100:02d}' if start \
            else f'Every {every} days (no start date)'
    else:
        label = ('Weekly · ' + ' '.join(DAY_ABBR[d] for d in days)) if days else 'No days set'
    return {'days': days, 'repeat_every': every,
            'start_date': start.isoformat() if start else None, 'label': label}


def _count_dates(sched, today, n_days=LOOKAHEAD_DAYS):
    """The dates in [today, today + n_days) on which a schedule counts."""
    out = set()
    end = today + timedelta(days=n_days)
    if sched['repeat_every']:
        start = _as_date(sched['start_date'])
        if not start:
            return out
        every = int(sched['repeat_every'])
        d = start
        if d < today:
            d = start + timedelta(days=-(-(today - start).days // every) * every)
        while d < end:
            out.add(d)
            d += timedelta(days=every)
    else:
        days = set(sched['days'])
        d = today
        while d < end:
            if (d.weekday() + 1) % 7 in days:
                out.add(d)
            d += timedelta(days=1)
    return out


# =============================================================================
# GET — where and when this product is counted
# =============================================================================

@bp.route('/products/<int:product_id>/count-sheets', methods=['GET'])
@admin_required
def get_product_count_sheets(product_id):
    with get_engine().connect() as conn:
        product = conn.execute(text("""
            SELECT p.id, p.name, p.base_unit_id, u.name AS base_unit, p.inventory_unit_id
            FROM products p LEFT JOIN units u ON u.id = p.base_unit_id
            WHERE p.id = :id
        """), {'id': product_id}).mappings().fetchone()
        if not product:
            return jsonify({'error': 'Product not found'}), 404

        locations = conn.execute(text("""
            SELECT store_guid::text AS location_id, location_name, abbreviation,
                   COALESCE(is_commissary, FALSE) AS is_commissary
            FROM locations
            ORDER BY location_name
        """)).mappings().all()

        # Every line of this product on an active template
        lines = conn.execute(text("""
            SELECT ssi.id AS item_id, ssi.sort_order,
                   st.id AS template_id, st.name AS template_name,
                   ss.id AS section_id, ss.name AS section_name, ss.sort_order AS section_sort
            FROM sheet_section_items ssi
            JOIN sheet_sections ss  ON ss.id = ssi.section_id
            JOIN sheet_templates st ON st.id = ss.template_id
            WHERE ssi.product_id = :pid AND st.active
            ORDER BY st.name, ss.sort_order, ssi.sort_order, ssi.id
        """), {'pid': product_id}).mappings().all()
        item_ids = [l['item_id'] for l in lines]

        units = conn.execute(text("""
            SELECT ssiu.item_id, ssiu.unit_id, u.name
            FROM sheet_section_item_units ssiu JOIN units u ON u.id = ssiu.unit_id
            WHERE ssiu.item_id = ANY(:ids)
            ORDER BY ssiu.item_id, ssiu.sort_order, ssiu.id
        """), {'ids': item_ids}).mappings().all() if item_ids else []

        # Every active template's store assignments (schedules) and sections
        assignments = conn.execute(text("""
            SELECT stl.template_id, stl.location_id, stl.days, stl.repeat_every, stl.start_date,
                   st.name AS template_name
            FROM sheet_template_locations stl
            JOIN sheet_templates st ON st.id = stl.template_id
            WHERE st.active
        """)).mappings().all()
        sections = conn.execute(text("""
            SELECT ss.id, ss.template_id, ss.name, ss.sort_order
            FROM sheet_sections ss JOIN sheet_templates st ON st.id = ss.template_id
            WHERE st.active
            ORDER BY ss.template_id, ss.sort_order, ss.id
        """)).mappings().all()
        on_templates = {r.template_id for r in conn.execute(text("""
            SELECT DISTINCT ss.template_id
            FROM sheet_section_items ssi JOIN sheet_sections ss ON ss.id = ssi.section_id
            WHERE ssi.product_id = :pid
        """), {'pid': product_id})}

        # Who each store orders it from (context only): its own vendor item, else the active one
        vendors = conn.execute(text("""
            SELECT l.store_guid::text AS location_id, v.name AS vendor_name, vi.vendor_code,
                   (lvi.id IS NOT NULL) AS own_setting
            FROM locations l
            LEFT JOIN location_vendor_items lvi
                   ON lvi.location_id = l.store_guid::text AND lvi.product_id = :pid AND lvi.active
            LEFT JOIN LATERAL (
                SELECT x.* FROM vendor_items x
                WHERE (lvi.vendor_item_id IS NOT NULL AND x.id = lvi.vendor_item_id)
                   OR (lvi.vendor_item_id IS NULL AND x.product_id = :pid AND x.active)
                ORDER BY x.id LIMIT 1
            ) vi ON TRUE
            LEFT JOIN vendors v ON v.id = vi.vendor_id
        """), {'pid': product_id}).mappings().all()

        unit_choices = load_unit_choices(conn, [product_id]).get(product_id, [])

    loc_by_id = {l['location_id']: dict(l) for l in locations}
    abbr = {lid: (l['abbreviation'] or l['location_name']) for lid, l in loc_by_id.items()}

    units_by_item = {}
    for u in units:
        units_by_item.setdefault(u['item_id'], []).append({'unit_id': u['unit_id'], 'name': u['name']})

    stores_by_template, sched = {}, {}
    for a in assignments:
        stores_by_template.setdefault(a['template_id'], []).append(a['location_id'])
        sched[(a['template_id'], a['location_id'])] = _schedule(a)

    sections_by_template = {}
    for s in sections:
        sections_by_template.setdefault(s['template_id'], []).append(
            {'id': s['id'], 'name': s['name']})

    def shared_with(template_id, location_id):
        return [abbr.get(x, x) for x in stores_by_template.get(template_id, []) if x != location_id]

    out_locs = {lid: {**l, 'lines': [], 'templates': [], 'vendor': None} for lid, l in loc_by_id.items()}
    unassigned_lines = []
    for l in lines:
        base = {
            'item_id': l['item_id'], 'template_id': l['template_id'], 'template_name': l['template_name'],
            'section_id': l['section_id'], 'section_name': l['section_name'],
            'units': units_by_item.get(l['item_id'], []),
        }
        stores = stores_by_template.get(l['template_id'], [])
        if not stores:
            unassigned_lines.append(base)
        for lid in stores:
            if lid in out_locs:
                out_locs[lid]['lines'].append({
                    **base,
                    'schedule': sched[(l['template_id'], lid)],
                    'shared_with': shared_with(l['template_id'], lid),
                })

    for a in assignments:
        lid = a['location_id']
        if lid in out_locs:
            out_locs[lid]['templates'].append({
                'template_id': a['template_id'], 'name': a['template_name'],
                'schedule': sched[(a['template_id'], lid)],
                'sections': sections_by_template.get(a['template_id'], []),
                'shared_with': shared_with(a['template_id'], lid),
                'has_product': a['template_id'] in on_templates,
            })
    for o in out_locs.values():
        o['templates'].sort(key=lambda t: t['name'])

    for v in vendors:
        if v['location_id'] in out_locs and v['vendor_name']:
            out_locs[v['location_id']]['vendor'] = {
                'vendor_name': v['vendor_name'], 'vendor_code': v['vendor_code'],
                'own_setting': v['own_setting']}

    # Same store, same day, two different count sheets: each sheet makes its own order, so
    # the product is ordered twice that day. Two sections of ONE sheet are not a problem:
    # the submit adds the sections up and makes one order line per product.
    # Looked for over the next LOOKAHEAD_DAYS days.
    today, warnings = _today(), []
    for lid, o in out_locs.items():
        ls = o['lines']
        for i in range(len(ls)):
            for j in range(i + 1, len(ls)):
                a, b = ls[i], ls[j]
                if a['template_id'] == b['template_id']:
                    continue
                both = sorted(_count_dates(a['schedule'], today) & _count_dates(b['schedule'], today))
                if both:
                    first = both[0]
                    where = f"{a['template_name']} and {b['template_name']}"
                    warnings.append({
                        'location_id': lid, 'location_name': o['location_name'],
                        'item_ids': [a['item_id'], b['item_id']],
                        'first_date': first.isoformat(), 'dates': len(both),
                        'message': f"{o['location_name']}: {where}, "
                                   f"first on {first.strftime('%a %-m/%-d')}"
                                   f"{f' (+{len(both) - 1} more in the next {LOOKAHEAD_DAYS // 7} weeks)' if len(both) > 1 else ''}.",
                    })

    return jsonify({
        'product': {**dict(product)},
        'unit_choices': unit_choices,
        'locations': list(out_locs.values()),
        'unassigned_lines': unassigned_lines,
        'warnings': warnings,
        'lookahead_days': LOOKAHEAD_DAYS,
    })


# =============================================================================
# POST — bulk changes to the templates, one transaction
# =============================================================================

def _unit_ids(raw, what):
    try:
        ids = [int(u) for u in (raw or [])]
    except (TypeError, ValueError):
        raise _Refused(f'{what}: count units must be unit ids.')
    if not ids:
        raise _Refused(f'{what}: pick at least one count unit.')
    return list(dict.fromkeys(ids))      # keep order, drop repeats


def _check_units(conn, product_id, unit_ids, what):
    base = load_base_units(conn, [product_id]).get(product_id)
    conv = load_conversion_map(conn, [product_id], unit_ids, [base])
    bad = [u for u in unit_ids if base_factor(conv, u, base, product_id) is None]
    if bad:
        names = conn.execute(text("SELECT string_agg(name, ', ') FROM units WHERE id = ANY(:ids)"),
                             {'ids': bad}).scalar()
        raise _Refused(f'{what}: {names or bad} has no conversion to the base unit. '
                       f'Add the conversion on the product first.')


def _renumber(conn, section_id):
    """sort_order 0, 1, 2 ... in the section's current order, so positions are exact."""
    conn.execute(text("""
        UPDATE sheet_section_items s SET sort_order = r.n
        FROM (SELECT id, row_number() OVER (ORDER BY sort_order, id) - 1 AS n
              FROM sheet_section_items WHERE section_id = :sid) r
        WHERE s.id = r.id AND s.sort_order <> r.n
    """), {'sid': section_id})


def _write_units(conn, item_id, unit_ids):
    """The line's count units become exactly unit_ids, in that order."""
    conn.execute(text("DELETE FROM sheet_section_item_units WHERE item_id = :iid"), {'iid': item_id})
    for n, uid in enumerate(unit_ids):
        conn.execute(text("""
            INSERT INTO sheet_section_item_units (item_id, unit_id, sort_order)
            VALUES (:iid, :uid, :n)
        """), {'iid': item_id, 'uid': uid, 'n': n})


@bp.route('/products/<int:product_id>/count-sheets/apply', methods=['POST'])
@admin_required
def apply_product_count_sheets(product_id):
    data = request.get_json(force=True) or {}
    remove_ids = data.get('remove_item_ids') or []
    adds       = data.get('add') or []
    set_units  = data.get('set_units') or []
    if not (remove_ids or adds or set_units):
        return jsonify({'error': 'Nothing to change.'}), 400

    try:
        with get_engine().begin() as conn:
            if not conn.execute(text("SELECT 1 FROM products WHERE id = :id"), {'id': product_id}).fetchone():
                return jsonify({'error': 'Product not found'}), 404

            # ── Remove lines ──────────────────────────────────────────────────
            try:
                remove_ids = sorted({int(i) for i in remove_ids})
            except (TypeError, ValueError):
                raise _Refused('remove_item_ids must be template line ids.')
            removed_templates = set()
            if remove_ids:
                rows = conn.execute(text("""
                    SELECT ssi.id, ssi.product_id, ss.template_id
                    FROM sheet_section_items ssi JOIN sheet_sections ss ON ss.id = ssi.section_id
                    WHERE ssi.id = ANY(:ids)
                """), {'ids': remove_ids}).mappings().all()
                found = {r['id']: r for r in rows}
                missing = [i for i in remove_ids if i not in found]
                if missing:
                    raise _Refused('Some lines to remove no longer exist. Reload the page and try again.')
                if any(r['product_id'] != product_id for r in rows):
                    raise _Refused('A line to remove is not this product.')
                removed_templates = {r['template_id'] for r in rows}

            # ── Units on existing lines ───────────────────────────────────────
            unit_changes = []
            for s in set_units:
                try:
                    iid = int(s.get('item_id'))
                except (TypeError, ValueError):
                    raise _Refused('set_units: item_id is missing.')
                row = conn.execute(text("""
                    SELECT ssi.product_id, st.name FROM sheet_section_items ssi
                    JOIN sheet_sections ss ON ss.id = ssi.section_id
                    JOIN sheet_templates st ON st.id = ss.template_id
                    WHERE ssi.id = :id
                """), {'id': iid}).fetchone()
                if not row or row.product_id != product_id:
                    raise _Refused('A line to change is not this product. Reload the page.')
                if iid in remove_ids:
                    continue
                ids = _unit_ids(s.get('unit_ids'), row.name)
                _check_units(conn, product_id, ids, row.name)
                unit_changes.append((iid, ids))

            # ── Add lines (checked before anything is written) ────────────────
            planned, seen_templates = [], set()
            for a in adds:
                try:
                    tid = int(a.get('template_id'))
                except (TypeError, ValueError):
                    raise _Refused('Pick a count sheet for every location.')
                tpl = conn.execute(text("SELECT id, name, active FROM sheet_templates WHERE id = :id"),
                                   {'id': tid}).fetchone()
                if not tpl:
                    raise _Refused('A chosen count sheet no longer exists. Reload the page.')
                if not tpl.active:
                    raise _Refused(f'{tpl.name} is switched off.')
                if tid in seen_templates:
                    raise _Refused(f'{tpl.name} was picked twice (it may be shared by several locations). '
                                   f'Pick it once.')
                seen_templates.add(tid)
                already = conn.execute(text("""
                    SELECT ssi.id FROM sheet_section_items ssi
                    JOIN sheet_sections ss ON ss.id = ssi.section_id
                    WHERE ss.template_id = :tid AND ssi.product_id = :pid AND NOT (ssi.id = ANY(:rm))
                """), {'tid': tid, 'pid': product_id, 'rm': remove_ids or [0]}).fetchone()
                if already:
                    raise _Refused(f'{tpl.name} already has this product.')

                section_id, new_name = a.get('section_id'), (a.get('new_section_name') or '').strip()
                if section_id:
                    sec = conn.execute(text("""
                        SELECT id FROM sheet_sections WHERE id = :sid AND template_id = :tid
                    """), {'sid': int(section_id), 'tid': tid}).fetchone()
                    if not sec:
                        raise _Refused(f'That section is not on {tpl.name}. Reload the page.')
                    section_id = sec.id
                elif not new_name:
                    raise _Refused(f'{tpl.name}: pick a section or name a new one.')

                after = a.get('after_item_id')
                if after:
                    if not section_id:
                        raise _Refused(f'{tpl.name}: a new section has no items to place it after.')
                    ok = conn.execute(text("""
                        SELECT 1 FROM sheet_section_items WHERE id = :iid AND section_id = :sid
                    """), {'iid': int(after), 'sid': section_id}).fetchone()
                    if not ok:
                        raise _Refused(f'{tpl.name}: the item to place it after is not in that section.')

                ids = _unit_ids(a.get('unit_ids'), tpl.name)
                _check_units(conn, product_id, ids, tpl.name)
                planned.append({'template_id': tid, 'template_name': tpl.name, 'section_id': section_id,
                                'new_section_name': new_name, 'after_item_id': int(after) if after else None,
                                'unit_ids': ids})

            # ── Write ──────────────────────────────────────────────────────────
            if remove_ids:
                conn.execute(text("DELETE FROM sheet_section_item_units WHERE item_id = ANY(:ids)"),
                             {'ids': remove_ids})
                conn.execute(text("DELETE FROM sheet_section_items WHERE id = ANY(:ids)"),
                             {'ids': remove_ids})

            for iid, ids in unit_changes:
                _write_units(conn, iid, ids)

            added = []
            for p in planned:
                sid = p['section_id']
                if not sid:
                    sid = conn.execute(text("""
                        INSERT INTO sheet_sections (template_id, name, sort_order)
                        VALUES (:tid, :name,
                                (SELECT COALESCE(MAX(sort_order), -1) + 1 FROM sheet_sections WHERE template_id = :tid))
                        RETURNING id
                    """), {'tid': p['template_id'], 'name': p['new_section_name']}).scalar()
                _renumber(conn, sid)
                if p['after_item_id']:
                    pos = conn.execute(text("SELECT sort_order FROM sheet_section_items WHERE id = :id"),
                                       {'id': p['after_item_id']}).scalar() + 1
                    conn.execute(text("""
                        UPDATE sheet_section_items SET sort_order = sort_order + 1
                        WHERE section_id = :sid AND sort_order >= :pos
                    """), {'sid': sid, 'pos': pos})
                else:
                    pos = conn.execute(text("""
                        SELECT COALESCE(MAX(sort_order), -1) + 1 FROM sheet_section_items WHERE section_id = :sid
                    """), {'sid': sid}).scalar()
                new_id = conn.execute(text("""
                    INSERT INTO sheet_section_items (section_id, product_id, sort_order)
                    VALUES (:sid, :pid, :pos) RETURNING id
                """), {'sid': sid, 'pid': product_id, 'pos': pos}).scalar()
                _write_units(conn, new_id, p['unit_ids'])
                added.append({'item_id': new_id, 'template_id': p['template_id'],
                              'template_name': p['template_name'], 'section_id': sid})

            unit_templates = {r.template_id for r in conn.execute(text("""
                SELECT DISTINCT ss.template_id FROM sheet_section_items ssi
                JOIN sheet_sections ss ON ss.id = ssi.section_id WHERE ssi.id = ANY(:ids)
            """), {'ids': [i for i, _ in unit_changes] or [0]})}
            touched = removed_templates | unit_templates | {p['template_id'] for p in planned}
            if touched:
                conn.execute(text("""
                    UPDATE sheet_templates SET updated_at = NOW() WHERE id = ANY(:ids)
                """), {'ids': list(touched)})

        return jsonify({'removed': len(remove_ids), 'added': added, 'units_changed': len(unit_changes)})
    except _Refused as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logger.error(f'apply_product_count_sheets: {e}')
        return jsonify({'error': str(e)}), 500
