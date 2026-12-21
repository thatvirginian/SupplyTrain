# =============================================================================
# backend/features/purchase_orders/receiving_routes.py
# =============================================================================
# The drop-off / receiving screen (frontend ReceiveOrderPage, /orders/:id/receive).
# Rules live in receiving.py; deliver / receive / fulfill in purchase_order_routes.py.
#
# Lines are grouped by the STORE's count-sheet template sections: the template of
# the sheet the order came from (purchase_orders.sheet_submission_id), or for an
# unscheduled order the additional order list it was placed from
# (purchase_orders.sheet_template_id). An item in several sections goes under the
# first (section order, then item order). Lines not on that template: "Other".
# Orders with neither (older unscheduled orders): their commissary order
# sections, else "Other".
#
# Endpoints:
#   GET  /api/purchase-orders/<id>/receiving    get_receiving
#   PUT  /api/purchase-order-items/<id>/drop    drop_line
#        { quantity: number | null, note, undo: bool, temp_f, return_reason }
#        The commissary driver (PIN on the store's device, clocked in at a
#        commissary) checks a line off at drop-off: null = all of it, 0 = none,
#        other = the amount dropped off. undo = not checked again.
#        Only while the order is shipped. Delivered needs every sent line checked.
#        Dec 21 (receiving_plan.md):
#        • Less than sent = NOT DROPPED OFF: returned_quantity = the rest,
#          return_reason required: missing (not on the truck: short / picker
#          error) or sent back on the truck (damaged | wrong_item | quality;
#          too_warm comes from the temperature check). Not counted as delivered.
#        • Temp-check items (products.temp_check_max_f set): temp_f (°F) required
#          to drop any of it; above the limit it can't be dropped (400 too_warm):
#          the driver sends it all back, "Too warm". Every line checked =
#          every temperature taken, so Delivered needs nothing more.
# =============================================================================

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text
import logging

from core.auth import ADMIN, _has_role, store_required, _get_user_location
from core.database import get_engine
from features.purchase_orders.order_names import order_name_sql
from core.operators import signer_for, record_signoff, OperatorRequired, operator_required_response
from features.purchase_orders.receiving import receivable, order_for_receiving, STORE_TZ
from features.purchase_orders.order_pick_routes import template_sort_join

logger = logging.getLogger(__name__)

bp = Blueprint('receiving_routes', __name__, url_prefix='/api')

OTHER = 'Other'


@bp.route('/purchase-orders/<int:po_id>/receiving', methods=['GET'])
@store_required
def get_receiving(po_id):
    from features.purchase_orders.purchase_order_routes import finalize_now, own_store_location
    finalize_now()
    with get_engine().connect() as conn:
        po = conn.execute(text("""
            SELECT po.id, po.location_id, po.status, po.is_commissary, po.order_type,
                   po.order_date, po.expected_date,
                   COALESCE(po.expected_date, po.order_date + 1) AS due_day,
                   (NOW() AT TIME ZONE :tz)::date AS today,
                   po.shipped_at, po.shipped_by, po.delivered_at, po.delivered_by,
                   po.receive_by, po.fulfilled_at, po.fulfilled_by, po.auto_received,
                   po.sheet_submission_id, po.sheet_template_id, v.name AS vendor_name, l.location_name,
                   po.reference, """ + order_name_sql('po') + """ AS order_name
            FROM purchase_orders po
            JOIN vendors v ON v.id = po.vendor_id
            LEFT JOIN locations l ON l.store_guid::text = po.location_id
            WHERE po.id = :id
        """), {'id': po_id, 'tz': STORE_TZ}).mappings().fetchone()
        if not po:
            return jsonify({'error': 'Order not found'}), 404
        if not own_store_location(po['location_id'], conn):
            return jsonify({'error': 'This order is for another store'}), 403

        # The store template whose sections the lines follow: the count sheet's, or
        # for an unscheduled order the additional order list it was placed from
        tpl = conn.execute(text("SELECT template_id FROM sheet_submissions WHERE id = :s"),
                           {'s': po['sheet_submission_id']}).scalar() if po['sheet_submission_id'] \
            else po['sheet_template_id']

        lines = conn.execute(text("""
            SELECT poi.id, poi.product_id, poi.product_name,
                   poi.order_quantity, poi.original_quantity, poi.is_short,
                   u.name AS unit,
                   poi.received_status, poi.received_quantity, poi.received_note,
                   poi.received_by, poi.received_at, poi.dropped_at, poi.dropped_by,
                   poi.drop_temp_f, poi.drop_temp_max_f, poi.returned_quantity, poi.return_reason,
                   (SELECT p.temp_check_max_f FROM products p WHERE p.id = poi.product_id) AS temp_max,
                   COALESCE(sec.name, CASE WHEN :has_sheet THEN NULL ELSE cs.name END) AS section_name,
                   COALESCE(sec.sort, CASE WHEN :has_sheet THEN NULL ELSE cs.sort_order END) AS section_sort,
                   sec.item_sort, tpl.tpl_sort
            FROM purchase_order_items poi
            LEFT JOIN units u ON u.id = poi.order_unit_id
            LEFT JOIN comm_order_sections cs ON cs.id = poi.comm_section_id
            LEFT JOIN LATERAL (
                SELECT ss.name, ss.sort_order AS sort, ssi.sort_order AS item_sort
                FROM sheet_sections ss
                JOIN sheet_section_items ssi ON ssi.section_id = ss.id AND ssi.product_id = poi.product_id
                WHERE ss.template_id = :tpl
                ORDER BY ss.sort_order, ss.id, ssi.sort_order, ssi.id
                LIMIT 1
            ) sec ON TRUE
            """ + template_sort_join('poi') + """
            WHERE poi.purchase_order_id = :id
        """), {'id': po_id, 'tpl': tpl, 'has_sheet': tpl is not None}).mappings().all()

    # Sections in the store's order; "Other" last
    sections, out = {}, []
    for r in lines:
        name = r['section_name'] or OTHER
        sort = r['section_sort'] if r['section_name'] else 10 ** 6
        sections.setdefault(name, {'name': name, 'sort': sort})
        sent = float(r['order_quantity'] or 0)
        out.append({
            'id': r['id'], 'product_id': r['product_id'], 'name': r['product_name'],
            'sent': sent, 'asked': float(r['original_quantity']) if r['original_quantity'] is not None else sent,
            'is_short': r['is_short'], 'unit': r['unit'],
            'received_status': r['received_status'],
            'received_quantity': float(r['received_quantity']) if r['received_quantity'] is not None else None,
            'received_note': r['received_note'], 'received_by': r['received_by'], 'received_at': r['received_at'],
            'dropped_at': r['dropped_at'], 'dropped_by': r['dropped_by'],
            'temp_max': _num(r['temp_max']), 'drop_temp_f': _num(r['drop_temp_f']),
            'drop_temp_max_f': _num(r['drop_temp_max_f']),
            'returned_quantity': _num(r['returned_quantity']), 'return_reason': r['return_reason'],
            'section': name,
            '_sort': (sort, r['item_sort'] if r['item_sort'] is not None else 10 ** 6,
                      r['tpl_sort'] if r['tpl_sort'] is not None else 10 ** 12, (r['product_name'] or '').lower()),
        })
    out.sort(key=lambda x: x.pop('_sort'))
    ok, why = receivable(po, None)
    result = {k: po[k] for k in ('id', 'status', 'is_commissary', 'order_type', 'order_date', 'expected_date',
                                 'due_day', 'shipped_at', 'shipped_by', 'delivered_at', 'delivered_by',
                                 'receive_by', 'fulfilled_at', 'fulfilled_by', 'auto_received',
                                 'vendor_name', 'location_name', 'order_name', 'reference')}
    result.update({
        'sections': [s['name'] for s in sorted(sections.values(), key=lambda s: s['sort'])],
        'sections_from': 'sheet' if tpl is not None else 'commissary',
        'lines': out,
        'receivable': ok, 'receive_reason': why,
        'is_admin': _has_role(ADMIN),
    })
    return jsonify(result)


RETURN_REASONS = {'missing': 'Missing', 'damaged': 'Damaged', 'too_warm': 'Too warm',
                  'wrong_item': 'Wrong item', 'quality': 'Quality / expired'}


def not_dropped_text(qty, reason):
    """'1 missing' / 'sent back 1 (Damaged)' (sign-offs; the PDF has its own short form)."""
    if reason == 'missing':
        return f'{qty:g} missing'
    return f'sent back {qty:g} ({RETURN_REASONS.get(reason, reason)})'


def _num(v):
    return float(v) if v is not None else None


@bp.route('/purchase-order-items/<int:item_id>/drop', methods=['PUT'])
@store_required
def drop_line(item_id):
    from features.purchase_orders.purchase_order_routes import own_store_location
    data = request.get_json(force=True, silent=True) or {}
    undo = bool(data.get('undo'))
    note = (data.get('note') or '').strip() or None
    reason = (data.get('return_reason') or '').strip() or None
    if reason and reason not in RETURN_REASONS:
        return jsonify({'error': 'Pick why it isn\'t dropped off: ' + ', '.join(RETURN_REASONS.values())}), 400
    temp = data.get('temp_f')
    if temp in ('', None):
        temp = None
    elif not undo:
        try:
            temp = float(temp)
        except (TypeError, ValueError):
            return jsonify({'error': 'The temperature must be a number (°F)'}), 400
        if not -60 <= temp <= 120:
            return jsonify({'error': 'That temperature looks wrong (°F, between -60 and 120)'}), 400
    qty = data.get('quantity')
    if qty is not None and not undo:
        try:
            qty = float(qty)
        except (TypeError, ValueError):
            return jsonify({'error': 'The amount must be a number'}), 400
        if qty < 0:
            return jsonify({'error': 'The amount cannot be negative'}), 400
    try:
        with get_engine().begin() as conn:
            po = order_for_receiving(conn, item_id=item_id, lock=True)
            line = conn.execute(text("""
                SELECT poi.order_quantity, poi.base_quantity, poi.product_name,
                       (SELECT p.temp_check_max_f FROM products p WHERE p.id = poi.product_id) AS temp_max
                FROM purchase_order_items poi WHERE poi.id = :id
            """), {'id': item_id}).fetchone()
            if not po or not line:
                return jsonify({'error': 'Item not found'}), 404
            if not own_store_location(po['location_id'], conn):
                return jsonify({'error': "Check lines off on the receiving store's device"}), 403
            if not po['is_commissary'] or po['status'] != 'shipped':
                return jsonify({'error': 'Lines are checked off at drop-off, while the order is on its way'}), 400

            signer = signer_for(conn, _get_user_location(conn) or po['location_id'])
            if not signer.get('commissary_staff') and not (_has_role(ADMIN) and not signer.get('employee_guid')):
                return jsonify({'error': 'Only the commissary driver checks lines off at drop-off. '
                                         'Sign in with your name under "Commissary staff".',
                                'code': 'commissary_staff_required'}), 403

            sent = float(line.order_quantity or 0)
            if undo:
                conn.execute(text("""
                    UPDATE purchase_order_items SET
                        dropped_at = NULL, dropped_by = NULL,
                        drop_temp_f = NULL, drop_temp_max_f = NULL, returned_quantity = NULL, return_reason = NULL,
                        received_status = NULL, received_quantity = NULL, received_base_quantity = NULL,
                        received_note = NULL, received_by = NULL, received_at = NULL
                    WHERE id = :id
                """), {'id': item_id})
                record_signoff(conn, signer, 'purchase_order.drop_undo', 'purchase_order', po['id'],
                               po['location_id'], line_id=item_id)
                return jsonify({'status': 'ok', 'dropped': False})

            dropped = sent if qty is None else qty
            if dropped > sent:
                return jsonify({'error': f'Only {sent:g} were sent. Drop at most that.'}), 400
            returned = sent - dropped
            # Temperature: required to drop any of a temp-check item; too warm = all goes back
            limit = _num(line.temp_max)
            if limit is not None and dropped > 0:
                if temp is None:
                    return jsonify({'error': f'Take the temperature of {line.product_name} first (°F, '
                                             f'{limit:g}° or colder).', 'code': 'temp_required'}), 400
                if temp > limit:
                    return jsonify({'error': f'{line.product_name} is {temp:g}°F, above its {limit:g}°F limit. '
                                             'It can\'t be dropped: send it all back as Too warm.',
                                    'code': 'too_warm', 'temp_max': limit}), 400
            if returned > 0 and not reason:
                return jsonify({'error': 'Pick why the rest isn\'t dropped off (missing, or sent back and why).',
                                'code': 'reason_required'}), 400
            if returned == 0:
                reason = None

            if qty is None or qty == sent:
                status, rq, rbase = None, None, None             # all of it
            elif qty == 0:
                status, rq, rbase = 'returned', 0, 0
            else:
                if line.base_quantity is None or not sent:
                    return jsonify({'error': "This line's unit has no conversion to the base unit, so a "
                                             'partial amount cannot be counted. Check it all or none.'}), 400
                status, rq, rbase = 'received', qty, float(line.base_quantity) * qty / sent

            changed = rq is not None or status is not None or note is not None
            conn.execute(text("""
                UPDATE purchase_order_items SET
                    dropped_at = NOW(), dropped_by = :by,
                    received_status = :status, received_quantity = :rq, received_base_quantity = :rbase,
                    received_note = :note,
                    drop_temp_f = :temp, drop_temp_max_f = :tmax, returned_quantity = :ret, return_reason = :reason,
                    received_by = CASE WHEN :changed THEN :by ELSE NULL END,
                    received_at = CASE WHEN :changed THEN NOW() ELSE NULL END
                WHERE id = :id
            """), {'id': item_id, 'by': signer['name'], 'status': status, 'rq': rq, 'rbase': rbase,
                   'note': note, 'changed': changed, 'temp': temp,
                   'tmax': limit if temp is not None else None,      # the limit at the time, with the reading
                   'ret': returned if returned > 0 else None, 'reason': reason})
            what = 'all' if rq is None and status is None else f'dropped {rq:g}'
            if returned > 0:
                what += ', ' + not_dropped_text(returned, reason)
            if temp is not None:
                what += f', {temp:g}°F'
            record_signoff(conn, signer, 'purchase_order.drop_line', 'purchase_order', po['id'],
                           po['location_id'], line_id=item_id, note=what)
        return jsonify({'status': 'ok', 'dropped': True, 'dropped_by': signer['name'],
                        'received_status': status, 'received_quantity': rq, 'drop_temp_f': temp,
                        'returned_quantity': returned if returned > 0 else None, 'return_reason': reason})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'drop_line: {e}')
        return jsonify({'error': str(e)}), 500
