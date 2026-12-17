# =============================================================================
# backend/features/purchase_orders/unscheduled_order_routes.py
# =============================================================================
# Unscheduled Orders: an order placed by hand (mostly catering), with no count
# and no inventory behind it.
#
# The store picks an ADDITIONAL ORDER LIST: a count-sheet template switched on
# for it as additional (sheet_template_additional_locations, set on the
# template's Locations panel). Its sections and items are listed, the store
# fills in amounts (always blank to start). Items not on the list can be added
# by search, limited to products on the store's OWN templates (count or
# additional), so nobody orders a product the store never uses.
#
# Each item goes to the vendor the store uses for it, the same rule as a count
# sheet: the store's location_vendor_items assignment, else the product's active
# vendor item. One placement therefore makes one order per vendor (order_group
# ties them together, sheet_template_id remembers the list for receiving).
# Placed, changed and cancelled with a PIN on a shared login. The store can
# change or cancel until the commissary (or vendor) accepts it.
#
# Once placed it is an ordinary purchase order (order_type = 'unscheduled'):
# the commissary accepts / picks / ships it, the store receives it, all through
# purchase_order_routes.py.
#
# Endpoints in this file:
#   GET   /api/unscheduled-orders/lists                 list_order_lists
#   GET   /api/unscheduled-orders/lists/<template_id>   get_order_list
#   GET   /api/unscheduled-orders/products              search_store_products
#   POST  /api/unscheduled-orders                       create_unscheduled_order
#   GET   /api/unscheduled-orders/<po_id>               get_unscheduled_order (for changing it)
#   PUT   /api/unscheduled-orders/<po_id>               update_unscheduled_order
#   POST  /api/unscheduled-orders/<po_id>/cancel        cancel_unscheduled_order
# =============================================================================

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text
from datetime import date
import logging
import uuid

from core.auth import store_required, _is_admin, _get_user_location
from core.database import get_engine
from core.operators import signer_for, record_signoff, OperatorRequired, operator_required_response
from core.units import load_base_units, load_conversion_map, base_factor, load_unit_choices
from features.commissary.commissary_access import is_commissary_location

logger = logging.getLogger(__name__)

bp = Blueprint('unscheduled_order_routes', __name__, url_prefix='/api')

REASONS = ('catering', 'event', 'special', 'other')


class Refused(Exception):
    """A request the store can fix: (message, status)."""
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.message, self.status, self.extra = message, status, extra


def _resolve_location(conn, requested):
    """Admin may order for any location; everyone else orders for their own."""
    if _is_admin():
        return requested or None
    return _get_user_location(conn)


# Products on the store's own templates: counted there (sheet_template_locations)
# or switched on as an additional list. Active templates and products only.
STORE_PRODUCTS_SQL = """
    SELECT DISTINCT ssi.product_id
    FROM sheet_section_items ssi
    JOIN sheet_sections ss  ON ss.id = ssi.section_id
    JOIN sheet_templates st ON st.id = ss.template_id AND st.active = TRUE
    WHERE ss.template_id IN (
        SELECT template_id FROM sheet_template_locations            WHERE location_id = :location_id
        UNION
        SELECT template_id FROM sheet_template_additional_locations WHERE location_id = :location_id
    )
"""


def _resolve_items(conn, location_id, product_ids=None, search=None, limit=None):
    """
    One row per product: its name, base unit and the ONE vendor item the store
    orders it from (the count sheet's rule: the store's own assignment, else the
    product's active item with the lowest id). Only products on the store's own
    templates. A product with no vendor item has vendor_id None.
    """
    filters = ['p.active = TRUE', f'p.id IN ({STORE_PRODUCTS_SQL})']
    params = {'location_id': location_id}
    if product_ids is not None:
        filters.append('p.id = ANY(:pids)')
        params['pids'] = list(product_ids)
    if search:
        filters.append('(p.name ILIKE :like OR vi.name ILIKE :like OR vi.vendor_code ILIKE :like)')
        params['like'] = f'%{search}%'
    lim = ''
    if limit:
        lim = 'LIMIT :limit'
        params['limit'] = limit
    rows = conn.execute(text(f"""
        SELECT p.id AS product_id, p.name AS product_name, p.base_unit_id,
               vi.id AS vendor_item_id, vi.vendor_code, vi.packaging, vi.price, vi.order_unit_id,
               v.id AS vendor_id, v.name AS vendor_name, COALESCE(v.is_commissary, FALSE) AS is_commissary
        FROM products p
        LEFT JOIN location_vendor_items lvi ON lvi.product_id = p.id AND lvi.location_id = :location_id
        LEFT JOIN LATERAL (
            SELECT x.* FROM vendor_items x
            WHERE (lvi.vendor_item_id IS NOT NULL AND x.id = lvi.vendor_item_id)
               OR (lvi.vendor_item_id IS NULL AND x.product_id = p.id AND x.active = TRUE)
            ORDER BY x.id
            LIMIT 1
        ) vi ON TRUE
        LEFT JOIN vendors v ON v.id = vi.vendor_id
        WHERE {' AND '.join(filters)}
        ORDER BY p.name
        {lim}
    """), params).mappings().all()
    items = [dict(r) for r in rows]
    choices = load_unit_choices(conn, [i['product_id'] for i in items])
    for i in items:
        i['units'] = choices.get(i['product_id'], [])
        ids = {u['id'] for u in i['units']}
        i['default_unit_id'] = i['order_unit_id'] if i['order_unit_id'] in ids else i['base_unit_id']
        if i['price'] is not None:
            i['price'] = float(i['price'])
    return items


def _orderable(item, own_comm):
    """Why an item can't be ordered here, or None."""
    if not item.get('vendor_id'):
        return 'no vendor is set up for it'
    if own_comm and item.get('is_commissary'):
        return 'it comes from the commissary itself'
    return None


def _out(item):
    return {k: item[k] for k in ('product_id', 'product_name', 'vendor_id', 'vendor_name', 'is_commissary',
                                 'vendor_code', 'packaging', 'units', 'default_unit_id')}


def _list_is_on(conn, template_id, location_id):
    return conn.execute(text("""
        SELECT st.id, st.name FROM sheet_templates st
        JOIN sheet_template_additional_locations a ON a.template_id = st.id AND a.location_id = :l
        WHERE st.id = :t AND st.active = TRUE
    """), {'t': template_id, 'l': location_id}).fetchone()


def _signer(conn, location_id):
    """PIN signer for a store action. Commissary staff on a store device can't order for the store."""
    signer = signer_for(conn, location_id)
    if signer.get('commissary_staff'):
        raise Refused(f"{signer['name']} is signed in as commissary staff. Store staff place the store's "
                      'orders: switch to your name.', 403, code='store_staff_required')
    return signer


def _parse_lines(raw_items):
    """[{product_id, quantity, unit_id}] -> cleaned lines; zero / blank amounts dropped."""
    lines, seen = [], set()
    for raw in raw_items or []:
        try:
            pid = int(raw.get('product_id'))
            qty = float(raw.get('quantity') or 0)
            uid = int(raw['unit_id']) if raw.get('unit_id') else None
        except (TypeError, ValueError, AttributeError):
            raise Refused('Every item needs a product and a number amount')
        if qty <= 0:
            continue
        if pid in seen:
            raise Refused('A product is listed twice; combine the lines')
        seen.add(pid)
        lines.append({'product_id': pid, 'quantity': qty, 'unit_id': uid})
    return lines


def _price_lines(conn, location_id, lines):
    """
    Resolve each line's vendor item (store rule), unit and base quantity.
    Refuses products not on the store's templates or with no usable vendor.
    """
    pids = [l['product_id'] for l in lines]
    catalog = {i['product_id']: i for i in _resolve_items(conn, location_id, product_ids=pids)}
    missing = [p for p in pids if p not in catalog]
    if missing:
        raise Refused("Some items aren't on this store's order sheets, so they can't be ordered here",
                      missing=missing)
    own_comm = is_commissary_location(conn, location_id)
    base_units = load_base_units(conn, pids)
    conv = load_conversion_map(conn, pids,
                               {l['unit_id'] or catalog[l['product_id']]['default_unit_id'] for l in lines},
                               set(base_units.values()))
    for l in lines:
        item = catalog[l['product_id']]
        why = _orderable(item, own_comm)
        if why:
            raise Refused(f"{item['product_name']} can't be ordered: {why}")
        uid = l['unit_id'] or item['default_unit_id']
        if not any(u['id'] == uid for u in item['units']):
            raise Refused(f"{item['product_name']} can't be ordered in that unit")
        f = base_factor(conv, uid, base_units.get(l['product_id']), l['product_id'])
        if f is None:
            raise Refused(f"{item['product_name']}: that unit has no conversion to the base unit")
        in_vendor_unit = uid == item['order_unit_id'] and item['price'] is not None
        l.update({
            'item': item, 'unit_id': uid, 'base_unit_id': base_units.get(l['product_id']),
            'base_quantity': round(l['quantity'] * f, 4),
            'unit_price': item['price'] if in_vendor_unit else None,
            'total_price': round(item['price'] * l['quantity'], 4) if in_vendor_unit else None,
        })
    return lines


def _insert_lines(conn, po_id, location_id, vendor_id, is_comm, lines):
    section_for = _create_comm_sections(conn, po_id, location_id, vendor_id,
                                        [l['product_id'] for l in lines]) if is_comm else {}
    conn.execute(text("""
        INSERT INTO purchase_order_items (
            purchase_order_id, product_id, vendor_item_id, vendor_code, product_name, packaging,
            order_unit_id, order_quantity, original_quantity, base_quantity, base_unit_id,
            unit_price, total_price, comm_section_id
        ) VALUES (
            :po_id, :product_id, :vendor_item_id, :vendor_code, :product_name, :packaging,
            :unit_id, :qty, :qty, :base_quantity, :base_unit_id,
            :unit_price, :total_price, :comm_section_id
        )
    """), [{
        'po_id': po_id, 'product_id': l['product_id'],
        'vendor_item_id': l['item']['vendor_item_id'], 'vendor_code': l['item']['vendor_code'] or '',
        'product_name': l['item']['product_name'], 'packaging': l['item']['packaging'],
        'unit_id': l['unit_id'], 'qty': l['quantity'],
        'base_quantity': l['base_quantity'], 'base_unit_id': l['base_unit_id'],
        'unit_price': l['unit_price'], 'total_price': l['total_price'],
        'comm_section_id': section_for.get(l['product_id']),
    } for l in lines])


def _header(data):
    reason   = data.get('reason') or 'catering'
    expected = (data.get('expected_date') or '')[:10] or None
    if not expected:
        raise Refused('Pick the date the order is needed')
    try:
        date.fromisoformat(expected)
    except ValueError:
        raise Refused('The needed-by date is not a date')
    if reason not in REASONS:
        raise Refused(f'Unknown reason: {reason}')
    return {'reason': reason, 'expected_date': expected,
            'reference': (data.get('reference') or '').strip()[:256] or None,
            'notes': (data.get('notes') or '').strip() or None}


def _answer(fn):
    """Run fn(); turn Refused / OperatorRequired into responses."""
    try:
        return fn()
    except Refused as r:
        return jsonify({'error': r.message, **r.extra}), r.status
    except OperatorRequired:
        return operator_required_response()


# =============================================================================
# Lists and search
# =============================================================================

@bp.route('/unscheduled-orders/lists', methods=['GET'])
@store_required
def list_order_lists():
    """The additional order lists switched on for this store (admin: ?location_id=)."""
    with get_engine().connect() as conn:
        location_id = _resolve_location(conn, request.args.get('location_id'))
        if not location_id:
            return jsonify([])
        rows = conn.execute(text("""
            SELECT st.id, st.name
            FROM sheet_templates st
            JOIN sheet_template_additional_locations a ON a.template_id = st.id AND a.location_id = :l
            WHERE st.active = TRUE
            ORDER BY st.name
        """), {'l': location_id}).mappings().all()
    return jsonify([dict(r) for r in rows])


@bp.route('/unscheduled-orders/lists/<int:template_id>', methods=['GET'])
@store_required
def get_order_list(template_id):
    """
    The list's sections (template order) with their items, each with the vendor
    it goes to and its units. An item in several sections shows under the first.
    ?vendor_id= keeps only that vendor's items (changing a placed order).
    Items that can't be ordered here (no vendor) come back in `skipped`.
    """
    vendor_filter = request.args.get('vendor_id', type=int)
    with get_engine().connect() as conn:
        location_id = _resolve_location(conn, request.args.get('location_id'))
        if not location_id:
            return jsonify({'error': 'Pick a location'}), 400
        tpl = _list_is_on(conn, template_id, location_id)
        if not tpl:
            return jsonify({'error': "This list isn't available for this store"}), 404
        placed = conn.execute(text("""
            SELECT DISTINCT ON (ssi.product_id) ssi.product_id, ss.id AS section_id, ss.name AS section,
                   ss.sort_order AS s_sort, ssi.sort_order AS i_sort, ssi.id AS item_row
            FROM sheet_sections ss
            JOIN sheet_section_items ssi ON ssi.section_id = ss.id
            WHERE ss.template_id = :t
            ORDER BY ssi.product_id, ss.sort_order, ss.id, ssi.sort_order, ssi.id
        """), {'t': template_id}).mappings().all()
        sections = conn.execute(text("""
            SELECT id, name FROM sheet_sections WHERE template_id = :t ORDER BY sort_order, id
        """), {'t': template_id}).mappings().all()
        items = {i['product_id']: i for i in _resolve_items(conn, location_id, [p['product_id'] for p in placed])}
        own_comm = is_commissary_location(conn, location_id)

    by_section, skipped = {}, []
    for p in sorted(placed, key=lambda r: (r['s_sort'], r['section_id'], r['i_sort'], r['item_row'])):
        item = items.get(p['product_id'])
        if not item:
            continue                                     # product inactive
        why = _orderable(item, own_comm)
        if why:
            skipped.append({'product_name': item['product_name'], 'why': why})
            continue
        if vendor_filter and item['vendor_id'] != vendor_filter:
            continue
        by_section.setdefault(p['section_id'], []).append(_out(item))
    return jsonify({
        'id': tpl.id, 'name': tpl.name,
        'sections': [{'id': s['id'], 'name': s['name'], 'items': by_section[s['id']]}
                     for s in sections if by_section.get(s['id'])],
        'skipped': skipped,
    })


@bp.route('/unscheduled-orders/products', methods=['GET'])
@store_required
def search_store_products():
    """Search products on the store's own templates (?search=, 2+ letters; ?vendor_id= to keep one vendor)."""
    search = (request.args.get('search') or '').strip()
    vendor_filter = request.args.get('vendor_id', type=int)
    if len(search) < 2:
        return jsonify([])
    with get_engine().connect() as conn:
        location_id = _resolve_location(conn, request.args.get('location_id'))
        if not location_id:
            return jsonify([])
        own_comm = is_commissary_location(conn, location_id)
        items = _resolve_items(conn, location_id, search=search, limit=40)
    out = [_out(i) for i in items if not _orderable(i, own_comm)
           and (not vendor_filter or i['vendor_id'] == vendor_filter)]
    return jsonify(out[:25])


# =============================================================================
# Place
# =============================================================================

@bp.route('/unscheduled-orders', methods=['POST'])
@store_required
def create_unscheduled_order():
    """
    Body:
      location_id    admin only (everyone else orders for their own store)
      template_id    the additional order list used (optional: search only)
      expected_date  required (YYYY-MM-DD, the day it is needed)
      reason         catering | event | special | other   (default catering)
      reference      the order's name (customer, catering #)
      notes          optional
      items          [{product_id, quantity, unit_id}]   at least one with an amount
    Makes one open order per vendor (order_group shared), PIN-signed on a shared login.
    Returns {ids, order_group, orders: [{id, vendor_name, lines}]}.
    """
    data = request.get_json(force=True, silent=True) or {}

    def run():
        head  = _header(data)
        lines = _parse_lines(data.get('items'))
        if not lines:
            raise Refused('Add at least one item with an amount')
        with get_engine().begin() as conn:
            location_id = _resolve_location(conn, data.get('location_id'))
            if not location_id:
                raise Refused('Pick a location' if _is_admin() else 'Your account is not linked to a location')
            try:
                template_id = int(data['template_id']) if data.get('template_id') else None
            except (TypeError, ValueError):
                raise Refused('Unknown order list')
            if template_id and not _list_is_on(conn, template_id, location_id):
                raise Refused("That order list isn't available for this store")
            lines  = _price_lines(conn, location_id, lines)
            signer = _signer(conn, location_id)

            groups = {}
            for l in lines:
                groups.setdefault(l['item']['vendor_id'], []).append(l)
            group_id = str(uuid.uuid4())
            made = []
            for vendor_id, vlines in sorted(groups.items(), key=lambda kv: (not kv[1][0]['item']['is_commissary'],
                                                                           kv[1][0]['item']['vendor_name'] or '')):
                is_comm = bool(vlines[0]['item']['is_commissary'])
                po_id = conn.execute(text("""
                    INSERT INTO purchase_orders (
                        location_id, order_date, expected_date, vendor_id, status, created_by,
                        is_commissary, order_type, reason, reference, notes, sheet_template_id, order_group
                    ) VALUES (
                        :location_id, (NOW() AT TIME ZONE 'America/New_York')::date, :expected_date, :vendor_id,
                        'open', :created_by, :is_comm, 'unscheduled', :reason, :reference, :notes,
                        :template_id, CAST(:group_id AS uuid)
                    ) RETURNING id
                """), {**head, 'location_id': location_id, 'vendor_id': vendor_id, 'is_comm': is_comm,
                       'created_by': signer['name'], 'template_id': template_id, 'group_id': group_id}).scalar()
                _insert_lines(conn, po_id, location_id, vendor_id, is_comm, vlines)
                record_signoff(conn, signer, 'purchase_order.place', 'purchase_order', po_id, location_id,
                               note=f'{len(vlines)} lines')
                made.append({'id': po_id, 'vendor_name': vlines[0]['item']['vendor_name'], 'lines': len(vlines)})
        return jsonify({'ids': [m['id'] for m in made], 'order_group': group_id, 'orders': made}), 201

    try:
        return _answer(run)
    except Exception as e:
        logger.error(f'create_unscheduled_order: {e}')
        return jsonify({'error': str(e)}), 500


# =============================================================================
# Change / cancel (until accepted)
# =============================================================================

def _own_open_order(conn, po_id, lock=False):
    po = conn.execute(text(f"""
        SELECT po.id, po.location_id, po.vendor_id, po.status, po.order_type, po.is_commissary,
               po.reason, po.reference, po.notes, po.expected_date, po.sheet_template_id, po.order_group,
               v.name AS vendor_name, st.name AS template_name
        FROM purchase_orders po
        JOIN vendors v ON v.id = po.vendor_id
        LEFT JOIN sheet_templates st ON st.id = po.sheet_template_id
        WHERE po.id = :id {'FOR UPDATE OF po' if lock else ''}
    """), {'id': po_id}).mappings().fetchone()
    if not po:
        raise Refused('Order not found', 404)
    if po['order_type'] != 'unscheduled':
        raise Refused('Only unscheduled orders are changed here', 400)
    if not _is_admin() and str(_get_user_location(conn) or '') != str(po['location_id']):
        raise Refused('This order is for another store', 403)
    return po


@bp.route('/unscheduled-orders/<int:po_id>', methods=['GET'])
@store_required
def get_unscheduled_order(po_id):
    """The order with its lines, for the change page. `editable`: still open (not accepted)."""
    def run():
        with get_engine().connect() as conn:
            po = _own_open_order(conn, po_id)
            lines = conn.execute(text("""
                SELECT product_id, order_quantity AS quantity, order_unit_id AS unit_id
                FROM purchase_order_items WHERE purchase_order_id = :id
            """), {'id': po_id}).mappings().all()
            siblings = conn.execute(text("""
                SELECT po.id, v.name AS vendor_name, po.status FROM purchase_orders po
                JOIN vendors v ON v.id = po.vendor_id
                WHERE po.order_group = :g AND po.id <> :id ORDER BY po.id
            """), {'g': po['order_group'], 'id': po_id}).mappings().all() if po['order_group'] else []
        out = {k: po[k] for k in ('id', 'location_id', 'vendor_id', 'vendor_name', 'status', 'is_commissary',
                                  'reason', 'reference', 'notes', 'sheet_template_id', 'template_name')}
        out['expected_date'] = str(po['expected_date'])[:10] if po['expected_date'] else None
        out['editable'] = po['status'] == 'open'
        out['lines'] = [{'product_id': l['product_id'], 'quantity': float(l['quantity']),
                         'unit_id': l['unit_id']} for l in lines]
        # The lines' items as the page lists them (vendor, units), for lines not on the list
        with get_engine().connect() as conn:
            out['line_items'] = [_out(i) for i in _resolve_items(conn, po['location_id'],
                                                                 product_ids=[l['product_id'] for l in lines])]
        out['placed_with'] = [dict(s) for s in siblings]
        return jsonify(out)
    return _answer(run)


@bp.route('/unscheduled-orders/<int:po_id>', methods=['PUT'])
@store_required
def update_unscheduled_order(po_id):
    """
    Change an order the vendor hasn't accepted yet: reason, needed-by, reference,
    notes and the lines (same body as placing). Every item must go to this order's
    vendor; no items with an amount = cancel instead. PIN-signed.
    """
    data = request.get_json(force=True, silent=True) or {}

    def run():
        head  = _header(data)
        lines = _parse_lines(data.get('items'))
        if not lines:
            raise Refused('No items have an amount. To drop the order, cancel it instead.')
        with get_engine().begin() as conn:
            po = _own_open_order(conn, po_id, lock=True)
            if po['status'] != 'open':
                raise Refused(f"{po['vendor_name']} has already accepted this order, so it can't be changed "
                              'here. Ask them to change it.', 409, code='already_accepted')
            lines = _price_lines(conn, po['location_id'], lines)
            other = [l['item']['product_name'] for l in lines if l['item']['vendor_id'] != po['vendor_id']]
            if other:
                raise Refused(f"{', '.join(other)} come{'s' if len(other) == 1 else ''} from another vendor. "
                              'Place it as its own unscheduled order.')
            signer = _signer(conn, po['location_id'])
            conn.execute(text("DELETE FROM purchase_order_items WHERE purchase_order_id = :id"), {'id': po_id})
            conn.execute(text("DELETE FROM comm_order_sections WHERE purchase_order_id = :id"), {'id': po_id})
            _insert_lines(conn, po_id, po['location_id'], po['vendor_id'], po['is_commissary'], lines)
            conn.execute(text("""
                UPDATE purchase_orders SET reason = :reason, expected_date = :expected_date,
                       reference = :reference, notes = :notes, updated_at = NOW()
                WHERE id = :id
            """), {**head, 'id': po_id})
            record_signoff(conn, signer, 'purchase_order.change', 'purchase_order', po_id, po['location_id'],
                           note=f'{len(lines)} lines')
        return jsonify({'id': po_id, 'lines': len(lines)})

    try:
        return _answer(run)
    except Exception as e:
        logger.error(f'update_unscheduled_order: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/unscheduled-orders/<int:po_id>/cancel', methods=['POST'])
@store_required
def cancel_unscheduled_order(po_id):
    """Cancel an order the vendor hasn't accepted yet. PIN-signed. Other orders placed with it stay."""
    def run():
        with get_engine().begin() as conn:
            po = _own_open_order(conn, po_id, lock=True)
            if po['status'] == 'cancelled':
                return jsonify({'id': po_id, 'status': 'cancelled'})
            if po['status'] != 'open':
                raise Refused(f"{po['vendor_name']} has already accepted this order, so it can't be cancelled "
                              'here. Ask them to cancel it.', 409, code='already_accepted')
            signer = _signer(conn, po['location_id'])
            conn.execute(text("UPDATE purchase_orders SET status = 'cancelled', updated_at = NOW() WHERE id = :id"),
                         {'id': po_id})
            record_signoff(conn, signer, 'purchase_order.cancel', 'purchase_order', po_id, po['location_id'])
        return jsonify({'id': po_id, 'status': 'cancelled'})

    try:
        return _answer(run)
    except Exception as e:
        logger.error(f'cancel_unscheduled_order: {e}')
        return jsonify({'error': str(e)}), 500


def _create_comm_sections(conn, po_id, location_id, vendor_id, product_ids):
    """
    The commissary's pick sections, same as an order sheet's commissary order:
    the location's commissary template decides each product's section, anything
    not on it goes to 'Other'. Returns {product_id: comm_section_id}.
    """
    tmpl = conn.execute(text("""
        SELECT id FROM comm_order_templates
        WHERE location_id = :location_id AND vendor_id = :vendor_id AND active = TRUE
        LIMIT 1
    """), {'location_id': location_id, 'vendor_id': vendor_id}).fetchone()

    product_section, section_sort = {}, {}
    if tmpl:
        for r in conn.execute(text("""
            SELECT s.name, s.sort_order, i.product_id
            FROM comm_order_template_sections s
            LEFT JOIN comm_order_template_items i ON i.section_id = s.id
            WHERE s.template_id = :tid
        """), {'tid': tmpl.id}).fetchall():
            section_sort[r.name] = r.sort_order
            if r.product_id:
                product_section[r.product_id] = r.name

    needed = {}
    for pid in product_ids:
        name = product_section.get(pid, 'Other')
        needed[name] = section_sort.get(name, 999)

    ids = {}
    for name, sort in sorted(needed.items(), key=lambda x: x[1]):
        ids[name] = conn.execute(text("""
            INSERT INTO comm_order_sections (purchase_order_id, name, sort_order)
            VALUES (:po_id, :name, :sort) RETURNING id
        """), {'po_id': po_id, 'name': name, 'sort': sort}).fetchone().id

    return {pid: ids[product_section.get(pid, 'Other')] for pid in product_ids}
