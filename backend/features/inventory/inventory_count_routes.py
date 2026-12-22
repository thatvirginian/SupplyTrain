# =============================================================================
# backend/features/inventory/inventory_count_routes.py
# =============================================================================
# Inventories (staff): list, view, manual entry, save, submit, delete, corrections.
# The storage rules (drafts, latest submitted wins, fallback on delete) live in
# inventory_count_service.py; read its header first.
#
# Who (PIN sign-in, signing_plan.md Part B + step 3, Dec 18): the person signed in
# by PIN on a shared login starts, saves (each line's entered_by), submits and
# corrects; nobody signed in -> 428 and the sign-in box opens. Sign-offs
# inventory.start / inventory.submit / inventory.correct. Personal logins (admins)
# sign as themselves.
# Commissary staff signed in on a STORE device work on the commissary's inventories
# (inventory_location: list, open, start all use the commissary they are clocked in
# at) and are refused the store's own (403 store_staff_required).
#
# Endpoints in this file:
#   GET     /api/inventory-submissions                                                list_inventory_submissions
#   GET     /api/inventory-submissions/<int:submission_id>                            get_inventory_submission
#   PUT     /api/inventory-submissions/<int:submission_id>/products/<int:product_id>  correct_inventory_product
#   POST    /api/inventory-submissions                                                create_inventory_submission
#   PUT     /api/inventory-submissions/<int:submission_id>/save                       save_inventory_entries
#   POST    /api/inventory-submissions/<int:submission_id>/submit                     submit_inventory
#   PUT     /api/inventory-submissions/<int:submission_id>/times                      update_inventory_times (admin: date / counted time)
#   DELETE  /api/inventory-submissions/<int:submission_id>                            delete_inventory_submission
# =============================================================================

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text
import logging

from core.auth import (
    gm_or_admin_required, staff_required, _is_admin, _get_user_location,
    can_edit_submitted_inventory, inventory_edit_required, admin_required, backdate_refused, store_today,
)
from core.database import get_engine
from core.units import load_base_units, load_conversion_map, base_factor
from features.commissary.storage_areas import resolve_area, AreaError
from features.commissary.commissary_access import is_commissary_location
from core.operators import (
    device_signer, inventory_location, record_signoff, OperatorRequired, operator_required_response,
    StoreStaffRequired, store_staff_required_response,
)
from features.inventory.inventory_count_service import (
    supersede_line_pairs, insert_lines, replace_product_lines,
    sync_counts_from_entries, refresh_day_counts, adopt_day_counts,
)

logger = logging.getLogger(__name__)

bp = Blueprint('inventory_count_routes', __name__, url_prefix='/api')


class AccessError(Exception):
    """Raised when the user may not touch this inventory. Carries the HTTP response."""
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def _load_submission_for_user(conn, submission_id):
    """
    Load an inventory header and check the user may access it.
    Admins: any location. Everyone else: only their own location.
    Raises AccessError(404) if missing, AccessError(403) if another location's.
    """
    sub = conn.execute(text("""
        SELECT id, status, location_id, count_date, source, template_id
        FROM inventory_submissions WHERE id = :id
    """), {'id': submission_id}).fetchone()
    if not sub:
        raise AccessError('Inventory not found', 404)
    if not _is_admin():
        user_location = inventory_location(conn)   # the commissary for its staff on a store iPad
        if not user_location or str(user_location) != str(sub.location_id):
            raise AccessError('You do not have access to this inventory', 403)
    return sub


@bp.errorhandler(AccessError)
def _handle_access_error(e):
    return jsonify({'error': str(e)}), e.status


def _to_base(conn, product_id, unit_id, quantity):
    """Convert one quantity to the product's base unit. Returns (base_qty, base_unit_id) or (None, base_unit_id)."""
    base_unit_id = load_base_units(conn, [product_id]).get(product_id)
    conv = load_conversion_map(conn, [product_id], [unit_id], [base_unit_id]) if base_unit_id else {}
    factor = base_factor(conv, unit_id, base_unit_id, product_id)
    return (float(quantity) * factor if factor is not None else None), base_unit_id


# =============================================================================
# Who did it
# =============================================================================

def _who(conn, location_id):
    """
    (name, signer) for inventory work at this location: the person signed in on
    this device (raises OperatorRequired on a shared login with nobody signed in);
    a personal login signs as itself. Commissary staff signed in on a store device
    may only work on the commissary's inventories (StoreStaffRequired otherwise).
    """
    store_work = not is_commissary_location(conn, location_id)
    signer = device_signer(conn, location_id, store_work=store_work)
    return signer['name'], signer


# =============================================================================
# Inventory Submissions
# =============================================================================

@bp.route('/inventory-submissions', methods=['GET'])
@staff_required
def list_inventory_submissions():
    roles       = g.user.get('roles', [])
    is_admin    = 'admin' in roles
    location_id = request.args.get('location_id')
    source      = request.args.get('source')   # 'count_sheet' | 'manual' | 'production'
    page        = request.args.get('page', 1, type=int)
    per_page    = request.args.get('per_page', 20, type=int)
    offset      = (page - 1) * per_page

    # Non-admins only ever see their own location, whatever they pass in.
    if not is_admin:
        with get_engine().connect() as conn:
            location_id = inventory_location(conn)
        if not location_id:
            return jsonify({'error': 'No location is linked to your account'}), 403

    filters = []
    params  = {'limit': per_page, 'offset': offset}

    if location_id:
        filters.append('ivs.location_id = :location_id')
        params['location_id'] = location_id
    if source:
        filters.append('ivs.source = :source')
        params['source'] = source
    if request.args.get('storage_area_id'):
        # Storage areas (commissaries): an inventory with no area belongs to Main
        filters.append("""COALESCE(ivs.storage_area_id, (SELECT m.id FROM storage_areas m
                             WHERE m.location_id = ivs.location_id AND m.kind = 'main')) = :area_id""")
        params['area_id'] = request.args.get('storage_area_id', type=int)

    where = ('WHERE ' + ' AND '.join(filters)) if filters else ''

    with get_engine().connect() as conn:
        total = conn.execute(text(f"""
            SELECT COUNT(*) FROM inventory_submissions ivs {where}
        """), params).scalar()

        rows = conn.execute(text(f"""
            SELECT
                ivs.id, ivs.location_id, ivs.count_date,
                ivs.source, ivs.status,
                ivs.submitted_by, ivs.submitted_at,
                ivs.sheet_submission_id,
                ivs.template_id,
                ivs.notes, ivs.created_at,
                l.location_name,
                COALESCE(ivs.storage_area_id, ma.id) AS storage_area_id,
                COALESCE(sa.name, ma.name)          AS storage_area_name,
                COALESCE(it.name, pt.name) AS template_name,
                pr.id AS production_run_id,
                -- Products counted: a draft only has lines; a submitted inventory has totals
                CASE WHEN ivs.status = 'draft' THEN (
                    SELECT COUNT(DISTINCT e.product_id) FROM inventory_count_entries e
                    WHERE e.inventory_submission_id = ivs.id AND e.superseded_at IS NULL
                ) ELSE (
                    SELECT COUNT(*) FROM inventory_submission_counts c
                    WHERE c.inventory_submission_id = ivs.id
                ) END AS item_count
            FROM inventory_submissions ivs
            LEFT JOIN locations l            ON l.store_guid::text = ivs.location_id
            LEFT JOIN inventory_templates it ON ivs.template_id    = it.id
            LEFT JOIN production_runs pr     ON pr.inventory_submission_id = ivs.id
            LEFT JOIN production_templates pt ON pt.id = pr.template_id
            LEFT JOIN storage_areas sa       ON sa.id = ivs.storage_area_id
            LEFT JOIN storage_areas ma       ON ma.location_id = ivs.location_id AND ma.kind = 'main'
            {where}
            ORDER BY ivs.count_date DESC, ivs.created_at DESC
            LIMIT :limit OFFSET :offset
        """), params).mappings().all()

    return jsonify({
        'total':       total,
        'page':        page,
        'per_page':    per_page,
        'pages':       max(1, (total + per_page - 1) // per_page),
        'submissions': [dict(r) for r in rows],
    })


def _load_template_sections(conn, inventory_template_id, sheet_template_id,
                            production_template_id=None):
    """
    Sections -> products -> count units, in the same shape for both layouts:
      [{id, name, sort_order, items: [{id, product_id, product_name, base_unit,
                                       base_unit_id, count_units: [{unit_id, unit_name}]}]}]
    Manual inventories use their inventory template; order sheet inventories use
    the order sheet template the sheet was filled in on; production inventories
    (a production run's End Inv) use the production template, whose one unit per
    product is the count unit. Empty list when none.
    """
    if not inventory_template_id and not sheet_template_id and production_template_id:
        rows = conn.execute(text("""
            SELECT sec.id, sec.name, sec.sort_order,
                json_agg(
                    json_build_object(
                        'id',           itm.id,
                        'product_id',   itm.product_id,
                        'product_name', p.name,
                        'base_unit',    u.name,
                        'base_unit_id', p.base_unit_id,
                        'count_units',  json_build_array(json_build_object(
                                            'unit_id', itm.unit_id, 'unit_name', cu.name))
                    ) ORDER BY itm.sort_order, itm.id
                ) FILTER (WHERE itm.id IS NOT NULL) AS items
            FROM production_template_sections sec
            LEFT JOIN production_template_items itm ON itm.section_id = sec.id
            LEFT JOIN products p ON itm.product_id = p.id
            LEFT JOIN units u    ON p.base_unit_id = u.id
            LEFT JOIN units cu   ON itm.unit_id    = cu.id
            WHERE sec.template_id = :template_id
            GROUP BY sec.id
            ORDER BY sec.sort_order, sec.id
        """), {'template_id': production_template_id}).mappings().all()
        return [dict(r, items=r['items'] or []) for r in rows]
    if inventory_template_id:
        tables = ('inventory_template_sections', 'inventory_template_items',
                  'inventory_template_item_units', inventory_template_id)
    elif sheet_template_id:
        tables = ('sheet_sections', 'sheet_section_items',
                  'sheet_section_item_units', sheet_template_id)
    else:
        return []
    section_table, item_table, unit_table, template_id = tables

    sections = conn.execute(text(f"""
        SELECT sec.id, sec.name, sec.sort_order,
            json_agg(
                json_build_object(
                    'id',           itm.id,
                    'product_id',   itm.product_id,
                    'product_name', p.name,
                    'base_unit',    u.name,
                    'base_unit_id', p.base_unit_id
                ) ORDER BY itm.sort_order
            ) FILTER (WHERE itm.id IS NOT NULL) AS items
        FROM {section_table} sec
        LEFT JOIN {item_table} itm ON itm.section_id = sec.id
        LEFT JOIN products p ON itm.product_id = p.id
        LEFT JOIN units u    ON p.base_unit_id = u.id
        WHERE sec.template_id = :template_id
        GROUP BY sec.id
        ORDER BY sec.sort_order
    """), {'template_id': template_id}).mappings().all()

    item_ids = [i['id'] for sec in sections for i in (sec['items'] or [])]
    count_units_map = {}
    if item_ids:
        for cu in conn.execute(text(f"""
            SELECT iu.id, iu.item_id, iu.unit_id, iu.sort_order,
                   u.name AS unit_name
            FROM {unit_table} iu
            JOIN units u ON iu.unit_id = u.id
            WHERE iu.item_id = ANY(:item_ids)
            ORDER BY iu.item_id, iu.sort_order
        """), {'item_ids': item_ids}).mappings().all():
            count_units_map.setdefault(cu['item_id'], []).append(dict(cu))

    result = []
    for sec in sections:
        sd = dict(sec)
        for item in (sd.get('items') or []):
            item['count_units'] = count_units_map.get(item['id'], [])
        result.append(sd)
    return result


@bp.route('/inventory-submissions/<int:submission_id>', methods=['GET'])
@staff_required
def get_inventory_submission(submission_id):
    with get_engine().connect() as conn:
        _load_submission_for_user(conn, submission_id)   # 404 / 403
        sub = conn.execute(text("""
            SELECT
                ivs.id, ivs.location_id, ivs.count_date,
                ivs.source, ivs.status, ivs.notes,
                ivs.submitted_by, ivs.submitted_at,
                ivs.sheet_submission_id, ivs.template_id,
                ivs.created_at, ivs.updated_at,
                l.location_name,
                -- Manual: the inventory template. Order sheet: the order sheet template.
                -- Production (End Inv of a production run): the production template.
                COALESCE(ivs.storage_area_id, ma.id) AS storage_area_id,
                COALESCE(sa.name, ma.name)          AS storage_area_name,
                COALESCE(it.name, st.name, pt.name) AS template_name,
                ss.template_id AS sheet_template_id,
                pr.id          AS production_run_id,
                pr.template_id AS production_template_id
            FROM inventory_submissions ivs
            LEFT JOIN locations l            ON l.store_guid::text = ivs.location_id
            LEFT JOIN inventory_templates it ON ivs.template_id    = it.id
            LEFT JOIN sheet_submissions ss   ON ss.id = ivs.sheet_submission_id
            LEFT JOIN sheet_templates st     ON st.id = ss.template_id
            LEFT JOIN production_runs pr     ON pr.inventory_submission_id = ivs.id
            LEFT JOIN production_templates pt ON pt.id = pr.template_id
            LEFT JOIN storage_areas sa       ON sa.id = ivs.storage_area_id
            LEFT JOIN storage_areas ma       ON ma.location_id = ivs.location_id AND ma.kind = 'main'
            WHERE ivs.id = :id
        """), {'id': submission_id}).mappings().fetchone()

        if not sub:
            return jsonify({'error': 'Inventory not found'}), 404

        # What THIS inventory counted, one row per product (base units).
        # is_day_count: this inventory currently holds the day's count for the product
        # (for its storage area, at a commissary with areas).
        items = conn.execute(text("""
            SELECT
                c.id, c.product_id,
                c.base_quantity, c.base_unit_id,
                c.entered_quantity, c.entered_unit_id,
                c.vendor_code, c.vendor_id,
                c.par_qty, c.par_unit_id, c.par_base_qty,
                c.order_qty, c.order_unit_id,
                c.original_quantity, c.corrected_by, c.corrected_at,
                c.correction_notes, c.entered_by,
                p.name      AS product_name,
                cat.name    AS category,
                u.name      AS base_unit,
                v.name      AS vendor_name,
                ou.name     AS order_unit,
                pu.name     AS par_unit,
                (d.id IS NOT NULL OR ac.id IS NOT NULL) AS is_day_count
            FROM inventory_submission_counts c
            JOIN products p                  ON c.product_id    = p.id
            LEFT JOIN product_categories cat ON p.category_id   = cat.id
            LEFT JOIN units u                ON c.base_unit_id  = u.id
            LEFT JOIN units ou               ON c.order_unit_id = ou.id
            LEFT JOIN units pu               ON c.par_unit_id   = pu.id
            LEFT JOIN vendors v              ON c.vendor_id     = v.id
            LEFT JOIN inventory_counts d
                   ON d.inventory_submission_id = c.inventory_submission_id
                  AND d.product_id              = c.product_id
            -- A commissary with storage areas: inventory_counts holds Main only, so a
            -- site's inventory holds its area's day's count in inventory_area_counts.
            LEFT JOIN inventory_area_counts ac
                   ON ac.inventory_submission_id = c.inventory_submission_id
                  AND ac.product_id              = c.product_id
            WHERE c.inventory_submission_id = :id
            ORDER BY cat.name, p.name
        """), {'id': submission_id}).mappings().all()

        if not items and sub['status'] == 'draft':
            # A draft has no totals yet: show what its saved lines add up to.
            items = conn.execute(text("""
                SELECT
                    NULL AS id, t.product_id,
                    t.base_quantity, t.base_unit_id,
                    NULL AS entered_quantity, NULL AS entered_unit_id,
                    NULL AS vendor_code, NULL AS vendor_id,
                    NULL AS par_qty, NULL AS par_unit_id, NULL AS par_base_qty,
                    NULL AS order_qty, NULL AS order_unit_id,
                    NULL AS original_quantity, NULL AS corrected_by, NULL AS corrected_at,
                    NULL AS correction_notes, NULL AS entered_by,
                    p.name   AS product_name,
                    cat.name AS category,
                    u.name   AS base_unit,
                    NULL AS vendor_name, NULL AS order_unit, NULL AS par_unit,
                    FALSE AS is_day_count
                FROM (
                    SELECT e.product_id,
                           SUM(e.base_quantity) AS base_quantity,
                           MAX(e.base_unit_id)  AS base_unit_id
                    FROM inventory_count_entries e
                    WHERE e.inventory_submission_id = :id AND e.superseded_at IS NULL
                    GROUP BY e.product_id
                ) t
                JOIN products p                  ON t.product_id   = p.id
                LEFT JOIN product_categories cat ON p.category_id  = cat.id
                LEFT JOIN units u                ON t.base_unit_id = u.id
                ORDER BY cat.name, p.name
            """), {'id': submission_id}).mappings().all()

        # The layout the inventory was counted on: its inventory template, or
        # for an order sheet inventory, the order sheet's template.
        template_sections = _load_template_sections(
            conn, sub['template_id'], sub['sheet_template_id'], sub['production_template_id'])

        # The lines this inventory saved, exactly as typed (current rows only)
        entry_rows = conn.execute(text("""
            SELECT e.product_id, e.unit_id, e.quantity, e.base_quantity,
                   e.base_unit_id, e.entered_by, e.entered_at,
                   u.name AS unit_name
            FROM inventory_count_entries e
            JOIN units u ON u.id = e.unit_id
            WHERE e.inventory_submission_id = :id AND e.superseded_at IS NULL
            ORDER BY e.product_id, e.unit_id
        """), {'id': submission_id}).mappings().all()

    # Every unit an inventory was counted in must have a box, even when the
    # template no longer offers it (a product or a unit removed since):
    #   - units removed from a product that is still on the layout are added to
    #     that product's count units (marked not_on_template);
    #   - products no longer on the layout get their own section.
    counted_units = {}                       # product_id -> [{unit_id, unit_name}] in saved order
    for e in entry_rows:
        lst = counted_units.setdefault(e['product_id'], [])
        if not any(u['unit_id'] == e['unit_id'] for u in lst):
            lst.append({'unit_id': e['unit_id'], 'unit_name': e['unit_name']})

    on_layout = set()
    for sec in template_sections:
        for i in (sec.get('items') or []):
            on_layout.add(i['product_id'])
            have = {cu['unit_id'] for cu in i.get('count_units') or []}
            for u in counted_units.get(i['product_id'], []):
                if u['unit_id'] not in have:
                    i.setdefault('count_units', []).append(dict(u, not_on_template=True))
                    have.add(u['unit_id'])

    extra = {pid: {'id': None, 'product_id': pid, 'count_units': list(units)}
             for pid, units in counted_units.items() if pid not in on_layout}
    for i in items:
        if i['product_id'] in extra:
            extra[i['product_id']].update({
                'product_name': i['product_name'],
                'base_unit':    i['base_unit'],
                'base_unit_id': i['base_unit_id'],
            })
    if extra:
        template_sections = template_sections + [{
            'id': None, 'name': 'Other counted items', 'sort_order': 9999,
            'items': sorted(extra.values(), key=lambda x: x.get('product_name') or ''),
        }]

    # For correcting one product in place: the units it can be corrected in, in
    # the template's order (which already includes any counted unit the template
    # dropped), else the counted units, else the base unit. Each carries today's
    # factor to the count's base unit, for a live total.
    template_units = {}
    for sec in template_sections:
        for i in (sec.get('items') or []):
            lst = template_units.setdefault(i['product_id'], [])
            for cu in i.get('count_units') or []:
                if not any(u['unit_id'] == cu['unit_id'] for u in lst):
                    lst.append({'unit_id': cu['unit_id'], 'unit_name': cu['unit_name']})
    items_out = [dict(i) for i in items]
    with get_engine().connect() as conn:
        pids  = {i['product_id'] for i in items_out}
        uids  = {u['unit_id'] for lst in list(counted_units.values()) + list(template_units.values()) for u in lst}
        uids |= {i['base_unit_id'] for i in items_out if i['base_unit_id']}
        bases = {i['base_unit_id'] for i in items_out if i['base_unit_id']}
        conv  = load_conversion_map(conn, pids, uids, bases)
    for i in items_out:
        opts = []
        for u in template_units.get(i['product_id'], []) + counted_units.get(i['product_id'], []):
            if not any(o['unit_id'] == u['unit_id'] for o in opts):
                opts.append({'unit_id': u['unit_id'], 'unit_name': u['unit_name']})
        if not opts and i['base_unit_id']:
            opts.append({'unit_id': i['base_unit_id'], 'unit_name': i['base_unit']})
        for o in opts:
            o['to_base'] = base_factor(conv, o['unit_id'], i['base_unit_id'], i['product_id'])
        i['unit_options'] = opts

    result = dict(sub)
    result['items']             = items_out
    result['template_sections'] = template_sections
    result['entries']           = [dict(e) for e in entry_rows]
    # Whether this user may change the counts once submitted (roles in core/auth.py)
    result['can_edit']          = can_edit_submitted_inventory()
    return jsonify(result)


@bp.route('/inventory-submissions/<int:submission_id>/products/<int:product_id>', methods=['PUT'])
@inventory_edit_required
def correct_inventory_product(submission_id, product_id):
    """
    Correct one product's count on a submitted inventory (INVENTORY_EDIT_ROLES).
    Body, any of:
      {lines: [{unit_id, quantity}, ...], correction_notes}
            one amount per unit, as counted (e.g. 5 oz + 10 bag); blanks ignored
      {quantity, unit_id, correction_notes}   one amount in one unit
      {base_quantity, correction_notes}       one amount in the count's base unit

    Every unit must convert to the product's base unit, or nothing is saved.
    The old lines are kept as history, the first value stays in original_quantity,
    and the day's count follows only if this inventory is the one holding it.
    """
    data = request.get_json(force=True) or {}

    # ── What was sent: [(unit_id or None for "base unit", quantity)] ─────────
    if 'lines' in data:
        raw = [(l.get('unit_id'), l.get('quantity')) for l in (data.get('lines') or [])
               if l.get('quantity') not in (None, '')]
    elif data.get('quantity') is not None:
        raw = [(data.get('unit_id'), data.get('quantity'))]
    else:
        raw = [(None, data.get('base_quantity'))] if data.get('base_quantity') is not None else []
    if not raw:
        return jsonify({'error': 'Enter at least one amount'}), 400

    lines = {}
    for unit_id, qty in raw:
        try:
            q = round(float(qty), 4)
        except (TypeError, ValueError):
            return jsonify({'error': f'"{qty}" is not a number'}), 400
        if q < 0:
            return jsonify({'error': 'Counts cannot be negative'}), 400
        key = int(unit_id) if unit_id not in (None, '') else None
        if key in lines:
            return jsonify({'error': 'Each unit can appear only once'}), 400
        lines[key] = q

    try:
        with get_engine().begin() as conn:
            sub = _load_submission_for_user(conn, submission_id)
            user, signer = _who(conn, sub.location_id)
            if signer:
                record_signoff(conn, signer, 'inventory.correct', 'inventory_submission', submission_id,
                               sub.location_id, note=f'product {product_id}')
            adopt_day_counts(conn, sub.location_id, sub.count_date)

            row = conn.execute(text("""
                SELECT c.base_unit_id, p.base_unit_id AS product_base_unit_id
                FROM inventory_submission_counts c
                JOIN products p ON p.id = c.product_id
                WHERE c.inventory_submission_id = :sid AND c.product_id = :pid
            """), {'sid': submission_id, 'pid': product_id}).fetchone()
            if not row:
                return jsonify({'error': 'Count not found on this inventory'}), 404

            rows = []
            for unit_id, q in lines.items():
                if unit_id is None:
                    # Straight base-unit amount: stay in the unit this count was stored in
                    base_unit_id = row.base_unit_id or row.product_base_unit_id
                    rows.append({'product_id': product_id, 'unit_id': base_unit_id,
                                 'quantity': q, 'base_quantity': q, 'base_unit_id': base_unit_id})
                    continue
                base_qty, base_unit_id = _to_base(conn, product_id, unit_id, q)
                if base_qty is None:
                    name = conn.execute(text("SELECT name FROM units WHERE id = :u"),
                                        {'u': unit_id}).scalar()
                    return jsonify({'error': f'{name or "This unit"} has no conversion to the '
                                             f'product\'s base unit. Nothing was saved.'}), 400
                rows.append({'product_id': product_id, 'unit_id': unit_id,
                             'quantity': q, 'base_quantity': base_qty, 'base_unit_id': base_unit_id})

            # Two entries landing on the same unit (base sent twice) would clash
            if len({r['unit_id'] for r in rows}) != len(rows):
                return jsonify({'error': 'Each unit can appear only once'}), 400

            replace_product_lines(conn, submission_id, product_id, rows, user)
            sync_counts_from_entries(conn, submission_id, user, [product_id],
                                     mark_changes=True,
                                     correction_notes=data.get('correction_notes'))
            refresh_day_counts(conn, sub.location_id, sub.count_date, [product_id])
        return jsonify({'status': 'ok',
                        'base_quantity': round(sum(r['base_quantity'] for r in rows), 6)})
    except AccessError:
        raise
    except OperatorRequired:
        return operator_required_response()
    except StoreStaffRequired as e:
        return store_staff_required_response(e)
    except Exception as e:
        logger.error(f'correct_inventory_product: {e}')
        return jsonify({'error': str(e)}), 500


# =============================================================================
# Manual inventory submissions (standalone)
# =============================================================================

@bp.route('/inventory-submissions', methods=['POST'])
@staff_required
def create_inventory_submission():
    """
    Create a new manual inventory.
    Staff: always their own location. Admins: must pass location_id.
    The template must be active and assigned to that location.
    storage_area_id: for a location with storage areas (commissaries), the area
    this inventory counts (default Main); its counts set that area's count only.
    """
    data        = request.get_json(force=True) or {}
    template_id = data.get('template_id')
    count_date  = data.get('count_date') or store_today()   # the count day (after midnight = the night before)
    if not template_id:
        return jsonify({'error': 'template_id is required'}), 400
    refused = backdate_refused(count_date)          # another day = admin only (Dec 22)
    if refused:
        return jsonify({'error': refused, 'code': 'backdate_admin_only'}), 403

    try:
        with get_engine().begin() as conn:
            if _is_admin():
                location_id = data.get('location_id')
                if not location_id:
                    return jsonify({'error': 'Choose a location for this inventory'}), 400
            else:
                location_id = inventory_location(conn)
                if not location_id:
                    return jsonify({'error': 'No location is linked to your account'}), 403
            location_id = str(location_id)
            who, signer = _who(conn, location_id)      # nobody signed in -> 428

            assigned = conn.execute(text("""
                SELECT 1
                FROM inventory_templates it
                JOIN inventory_template_locations itl ON itl.template_id = it.id
                WHERE it.id = :template_id AND it.active = TRUE
                  AND itl.location_id = :location_id
            """), {'template_id': template_id, 'location_id': location_id}).fetchone()
            if not assigned:
                return jsonify({'error': 'That template is not assigned to this location'}), 400
            try:
                area = resolve_area(conn, location_id, data.get('storage_area_id'))
            except AreaError as e:
                return jsonify({'error': str(e)}), e.status
            if area:
                # A template limited to some areas of this location is only for those
                limited = conn.execute(text("""
                    SELECT array_agg(ta.storage_area_id) AS ids
                    FROM inventory_template_areas ta
                    JOIN storage_areas sa ON sa.id = ta.storage_area_id
                    WHERE ta.template_id = :t AND sa.location_id = :l
                """), {'t': template_id, 'l': location_id}).fetchone().ids
                if limited and area['id'] not in limited:
                    return jsonify({'error': f"That template is not for {area['name']}"}), 400

            # Decision #10 (reuse an existing draft or not) is still open, so this
            # keeps today's behavior: every Start creates a new draft.
            result = conn.execute(text("""
                INSERT INTO inventory_submissions (
                    template_id, location_id, count_date,
                    source, status, submitted_by, storage_area_id
                ) VALUES (
                    :template_id, :location_id, :count_date,
                    'manual', 'draft', :submitted_by, :area
                )
                RETURNING id
            """), {
                'area':         area['id'] if area else None,
                'template_id':  template_id,
                'location_id':  location_id,
                'count_date':   count_date,
                'submitted_by': who,
            })
            new_id = result.fetchone().id
            if signer:
                record_signoff(conn, signer, 'inventory.start', 'inventory_submission', new_id, location_id,
                               note=area['name'] if area else None)
        return jsonify({'id': new_id}), 201
    except OperatorRequired:
        return operator_required_response()
    except StoreStaffRequired as e:
        return store_staff_required_response(e)
    except Exception as e:
        logger.error(f'create_inventory_submission: {e}')
        return jsonify({'error': str(e)}), 500


def _parse_entry_lines(raw_entries):
    """
    Turn the page's entries into {(product_id, unit_id): quantity_or_None}.

    One entry is one box on the sheet. A number sets that line; quantity null
    means the box was cleared and the line is removed. Boxes the page does not
    mention are left alone. A product can sit in two template sections, so the
    same box may arrive twice; a number always beats a blank.
    Raises ValueError with a message the user can read.
    """
    lines = {}
    for e in raw_entries or []:
        pid, uid = e.get('product_id'), e.get('unit_id')
        if not pid or not uid:
            continue
        key = (int(pid), int(uid))
        qty = e.get('quantity')
        if qty is None or qty == '':
            if 'quantity' in e:
                lines.setdefault(key, None)      # cleared box
            continue
        try:
            q = round(float(qty), 4)             # counts are stored to 4 decimals
        except (TypeError, ValueError):
            raise ValueError(f'"{qty}" is not a number')
        if q < 0:
            raise ValueError('Counts cannot be negative')
        lines[key] = q
    return lines


@bp.route('/inventory-submissions/<int:submission_id>/save', methods=['PUT'])
@staff_required
def save_inventory_entries(submission_id):
    """
    Save counts, box by box.

    Every line is converted to the product's base unit (read from products, not
    from the page). A line whose unit has no conversion is refused and nothing
    is saved. Changed lines are kept as history.

    Draft:     only the lines are saved. The day's count is not touched.
    Submitted: only INVENTORY_EDIT_ROLES (core/auth.py) may save. This
               inventory's product totals are rebuilt too, the change is
               recorded as a correction, and the day's count follows if this
               inventory is the one holding it.
    """
    data = request.get_json(force=True) or {}
    try:
        payload = _parse_entry_lines(data.get('entries'))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

    try:
        with get_engine().begin() as conn:
            sub = _load_submission_for_user(conn, submission_id)
            user, _signer = _who(conn, sub.location_id)    # each line's entered_by
            if sub.status == 'submitted' and not can_edit_submitted_inventory():
                return jsonify({'error': 'This inventory has been submitted. Only an admin can change it.'}), 403
            if not payload:
                return jsonify({'status': 'ok', 'saved': 0})

            product_ids = list({pid for pid, _ in payload})
            current = {
                (r.product_id, r.unit_id): float(r.quantity)
                for r in conn.execute(text("""
                    SELECT product_id, unit_id, quantity
                    FROM inventory_count_entries
                    WHERE inventory_submission_id = :sid AND superseded_at IS NULL
                      AND product_id = ANY(:pids)
                """), {'sid': submission_id, 'pids': product_ids}).fetchall()
            }

            # ── What actually changed ──────────────────────────────────────────
            to_remove = [k for k, q in payload.items() if q is None and k in current]
            to_write  = {k: q for k, q in payload.items()
                         if q is not None and current.get(k) != q}
            if not to_remove and not to_write:
                return jsonify({'status': 'ok', 'saved': 0})

            # ── Convert the lines being written; refuse if any cannot convert ──
            write_pids = {pid for pid, _ in to_write}
            base_units = load_base_units(conn, write_pids)
            conv_map   = load_conversion_map(conn, write_pids,
                                             {uid for _, uid in to_write},
                                             {b for b in base_units.values() if b})
            new_rows, missing = [], []
            for (pid, uid), q in to_write.items():
                factor = base_factor(conv_map, uid, base_units.get(pid), pid)
                if factor is None:
                    missing.append((pid, uid))
                    continue
                new_rows.append({
                    'product_id':    pid,
                    'unit_id':       uid,
                    'quantity':      q,
                    'base_quantity': q * factor,
                    'base_unit_id':  base_units[pid],
                })

            if missing:
                names = conn.execute(text("""
                    SELECT p.id AS product_id, p.name AS product_name,
                           u.id AS unit_id, u.name AS unit_name,
                           bu.name AS base_unit
                    FROM unnest(CAST(:pids AS bigint[]), CAST(:uids AS integer[])) AS m(pid, uid)
                    LEFT JOIN products p ON p.id = m.pid
                    LEFT JOIN units u    ON u.id = m.uid
                    LEFT JOIN units bu   ON bu.id = p.base_unit_id
                """), {
                    'pids': [m[0] for m in missing],
                    'uids': [m[1] for m in missing],
                }).mappings().all()
                return jsonify({
                    'error': 'Some counts use a unit with no conversion to the product\'s '
                             'base unit. Nothing was saved. Ask an admin to add the conversion.',
                    'missing_conversions': [dict(n) for n in names],
                }), 400

            # ── Lines: retire the old ones, write the new ones ─────────────────
            retire = to_remove + [k for k in to_write if k in current]
            supersede_line_pairs(conn, submission_id, retire, user)
            insert_lines(conn, submission_id, new_rows, user)

            changed_pids = list({pid for pid, _ in to_remove} | write_pids)

            # ── Submitted inventory: its totals and the day's count follow ─────
            if sub.status == 'submitted':
                adopt_day_counts(conn, sub.location_id, sub.count_date)
                sync_counts_from_entries(conn, submission_id, user, changed_pids,
                                         mark_changes=True)
                refresh_day_counts(conn, sub.location_id, sub.count_date, changed_pids)

        return jsonify({'status': 'ok', 'saved': len(changed_pids)})
    except AccessError:
        raise
    except OperatorRequired:
        return operator_required_response()
    except StoreStaffRequired as e:
        return store_staff_required_response(e)
    except Exception as e:
        logger.error(f'save_inventory_entries: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-submissions/<int:submission_id>/submit', methods=['POST'])
@staff_required
def submit_inventory(submission_id):
    """
    Submit a manual inventory. This is the moment its counts start to matter:
    its product totals are built from the saved lines, and it becomes the day's
    count for every product it counted (latest submitted inventory wins).
    """
    try:
        with get_engine().begin() as conn:
            sub = _load_submission_for_user(conn, submission_id)
            if sub.status == 'submitted':
                return jsonify({'error': 'Already submitted'}), 400
            user, signer = _who(conn, sub.location_id)
            adopt_day_counts(conn, sub.location_id, sub.count_date)

            conn.execute(text("""
                UPDATE inventory_submissions SET
                    status       = 'submitted',
                    submitted_by = :submitted_by,
                    submitted_at = NOW(),
                    updated_at   = NOW()
                WHERE id = :id
            """), {'id': submission_id, 'submitted_by': user})

            sync_counts_from_entries(conn, submission_id, user, mark_changes=False)
            product_ids = _counted_product_ids(conn, submission_id)
            refresh_day_counts(conn, sub.location_id, sub.count_date, product_ids)
            if signer:
                record_signoff(conn, signer, 'inventory.submit', 'inventory_submission', submission_id,
                               sub.location_id, note=f'{len(product_ids)} products')

        return jsonify({'status': 'submitted', 'item_count': len(product_ids)})
    except OperatorRequired:
        return operator_required_response()
    except StoreStaffRequired as e:
        return store_staff_required_response(e)
    except AccessError:
        raise
    except Exception as e:
        logger.error(f'submit_inventory: {e}')
        return jsonify({'error': str(e)}), 500


def _counted_product_ids(conn, submission_id):
    """Products this inventory has a total for, plus any day's count it holds."""
    rows = conn.execute(text("""
        SELECT product_id FROM inventory_submission_counts WHERE inventory_submission_id = :id
        UNION
        SELECT product_id FROM inventory_counts WHERE inventory_submission_id = :id
    """), {'id': submission_id}).fetchall()
    return [r.product_id for r in rows]


@bp.route('/inventory-submissions/<int:submission_id>/times', methods=['PUT'])
@admin_required
def update_inventory_times(submission_id):
    """
    Admin: correct an inventory's count date and/or the time it was counted
    (submitted_at), for backdating and corrective records (user, Dec 22). Body any of
    { count_date: 'YYYY-MM-DD', submitted_at: ISO datetime } (submitted_at only once
    submitted). No reason asked; each change is logged (inventory.time_correction,
    note "Label: old -> new").
    The day's count follows: the latest submitted inventory wins each product, so
    both the old and the new day are re-picked (and a count sheet's inventory moves
    its sheet's count date with it). Usage and the commissary estimates read those.
    """
    data = request.get_json(force=True) or {}
    try:
        with get_engine().begin() as conn:
            sub = conn.execute(text("""
                SELECT id, location_id, count_date, status, submitted_at, sheet_submission_id
                FROM inventory_submissions WHERE id = :id FOR UPDATE
            """), {'id': submission_id}).fetchone()
            if not sub:
                return jsonify({'error': 'Inventory not found'}), 404

            new_date = (data.get('count_date') or '').strip() or None
            new_at   = (data.get('submitted_at') or '').strip() or None
            old_date = str(sub.count_date)[:10]
            if new_date:
                try:
                    from datetime import date as _date
                    _date.fromisoformat(new_date[:10])
                except ValueError:
                    return jsonify({'error': 'The count date must be a date'}), 400
                new_date = new_date[:10]
            if new_at and sub.status != 'submitted':
                return jsonify({'error': 'Only a submitted inventory has a counted time'}), 400

            changes = []
            if new_date and new_date != old_date:
                run_id = conn.execute(text(
                    "SELECT id FROM production_runs WHERE inventory_submission_id = :id LIMIT 1"
                ), {'id': submission_id}).scalar()
                if run_id:
                    return jsonify({'error': 'This inventory comes from a production run; its date follows the run.'}), 400
                changes.append(('Count date', old_date, new_date))
            if new_at:
                same = conn.execute(text("""
                    SELECT date_trunc('minute', CAST(:at AS timestamptz))
                         = date_trunc('minute', CAST(:old AS timestamptz))
                """), {'at': new_at, 'old': sub.submitted_at}).scalar() if sub.submitted_at else False
                if not same:
                    changes.append(('Counted at', str(sub.submitted_at)[:16] if sub.submitted_at else '—', new_at[:16]))
            if not changes:
                return jsonify({'status': 'ok', 'changed': 0})

            product_ids = _counted_product_ids(conn, submission_id)
            adopt_day_counts(conn, sub.location_id, old_date)
            if new_date and new_date != old_date:
                adopt_day_counts(conn, sub.location_id, new_date)
                # Its day rows leave the old day; the sheet it came from moves with it
                conn.execute(text("DELETE FROM inventory_counts WHERE inventory_submission_id = :id"),
                             {'id': submission_id})
                conn.execute(text("UPDATE inventory_submissions SET count_date = :d WHERE id = :id"),
                             {'d': new_date, 'id': submission_id})
                if sub.sheet_submission_id:
                    conn.execute(text("UPDATE sheet_submissions SET count_date = :d WHERE id = :sid"),
                                 {'d': new_date, 'sid': sub.sheet_submission_id})
            if new_at and any(c[0] == 'Counted at' for c in changes):
                conn.execute(text("UPDATE inventory_submissions SET submitted_at = CAST(:at AS timestamptz) WHERE id = :id"),
                             {'at': new_at, 'id': submission_id})
            if sub.status == 'submitted':
                refresh_day_counts(conn, sub.location_id, old_date, product_ids)
                if new_date and new_date != old_date:
                    refresh_day_counts(conn, sub.location_id, new_date, product_ids)

            signer = device_signer(conn, sub.location_id)
            for label, old, new in changes:
                record_signoff(conn, signer, 'inventory.time_correction', 'inventory_submission', submission_id,
                               sub.location_id, note=f'{label}: {old} -> {new}')
        return jsonify({'status': 'ok', 'changed': len(changes)})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'update_inventory_times: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-submissions/<int:submission_id>', methods=['DELETE'])
@gm_or_admin_required
def delete_inventory_submission(submission_id):
    """
    Delete an inventory with its lines and product totals.
    Each day's count it was holding goes back to the next most recent submitted
    inventory for that day, or is removed when there is none.
    """
    try:
        with get_engine().begin() as conn:
            sub = _load_submission_for_user(conn, submission_id)
            adopt_day_counts(conn, sub.location_id, sub.count_date)
            product_ids = _counted_product_ids(conn, submission_id)

            conn.execute(text("""
                DELETE FROM inventory_counts WHERE inventory_submission_id = :id
            """), {'id': submission_id})
            # Lines and product totals go with the header (ON DELETE CASCADE).
            conn.execute(text("""
                DELETE FROM inventory_submissions WHERE id = :id
            """), {'id': submission_id})

            refresh_day_counts(conn, sub.location_id, sub.count_date, product_ids)
        return jsonify({'status': 'ok'})
    except AccessError:
        raise
    except Exception as e:
        logger.error(f'delete_inventory_submission: {e}')
        return jsonify({'error': str(e)}), 500
