# =============================================================================
# backend/features/purchase_orders/purchase_order_routes.py
# =============================================================================
# Purchase Orders (Order History): list, view, PDF, edit, add/edit/receive items, and the lifecycle
# open -> accepted -> shipped -> fulfilled; commissary orders are picked in between
# (accepted -> picking -> picked -> shipped, see order_pick_routes.py).
# order_type: 'scheduled' (made by an order sheet) or 'unscheduled' (placed by hand,
# see unscheduled_order_routes.py; no inventory, par or on hand behind it).
#
# Endpoints in this file:
#   GET     /api/purchase-orders                             list_purchase_orders
#           filters: location_id, vendor_id, status (or several, comma separated), is_commissary, order_type,
#                    date_field=order|delivery, date_from, date_to (inclusive)
#   GET     /api/purchase-orders/<int:po_id>/pdf             purchase_order_pdf
#   GET     /api/purchase-orders/<int:po_id>                 get_purchase_order
#   DELETE  /api/purchase-orders/<int:po_id>                 delete_purchase_order
#   PUT     /api/purchase-orders/<int:po_id>                 update_purchase_order
#   POST    /api/purchase-orders/<int:po_id>/items           add_order_item
#   PUT     /api/purchase-order-items/<int:item_id>          update_order_item
#   PUT     /api/purchase-order-items/<int:item_id>/receive  receive_order_item
#   POST    /api/purchase-orders/<int:po_id>/accept          accept_order
#   POST    /api/purchase-orders/<int:po_id>/ship            ship_order
#   POST    /api/purchase-orders/<int:po_id>/deliver         deliver_order   (commissary staff, PIN)
#   POST    /api/purchase-orders/<int:po_id>/fulfill         fulfill_order   ("Receive", store staff, PIN)
#
# Receiving (see receiving.py): commissary orders shipped -> delivered -> fulfilled; every
# line counts as received in full unless the store changes it before receive_by; orders
# past their time are received automatically (finalize_due_orders at the start of list/get).
#   DELETE  /api/purchase-order-items/<int:item_id>          delete_order_item
# =============================================================================

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text
from datetime import date
import logging

from core.auth import (
    ADMIN, GM, STORE, COMMISSARY, COMM_GM, _has_role, admin_required, manage_required,
    staff_required, store_required, comm_required, comm_item_edit_required,
    _get_user_location,
)
from core.database import get_engine
from core.units import load_base_units, load_conversion_map, base_factor
from core.operators import signer_for, record_signoff, OperatorRequired, operator_required_response, \
    hash_token, SESSION_HEADER
from features.purchase_orders.order_names import order_name_sql, order_file_name
from features.purchase_orders.receiving import (
    finalize_due_orders, receive_by_for, receivable, order_for_receiving, STORE_TZ,
)
from features.purchase_orders.order_pick_routes import (
    ensure_sections, clear_picking, release_all_claims, set_order_pick_status,
    template_sort_join,
)

logger = logging.getLogger(__name__)

bp = Blueprint('purchase_order_routes', __name__, url_prefix='/api')


def finalize_now(location_id=None):
    """Receive automatically the orders whose time is up (own transaction; never blocks the page)."""
    try:
        with get_engine().begin() as conn:
            finalize_due_orders(conn, location_id)
    except Exception as e:
        logger.error(f'finalize_due_orders: {e}')


def store_signer(conn, location_id):
    """
    Who signs a store-side receiving action. Raises OperatorRequired on a shared
    login with nobody signed in. Returns (signer, error_response): commissary
    staff signed in on the store's device can mark an order delivered, not receive it.
    """
    signer = signer_for(conn, location_id)
    if signer.get('commissary_staff'):
        return signer, (jsonify({'error': f"{signer['name']} is signed in as commissary staff. "
                                          'Store staff receive the order: switch to your name.',
                                 'code': 'store_staff_required'}), 403)
    return signer, None


def own_store_location(location_id, conn=None):
    """
    True when the user may act as the store for an order at location_id:
    admins always; store / GM roles only for their own location (login email ->
    locations.contact_email). A commissary login that also has a store role is
    the store only for the commissary's own orders.
    """
    if _has_role(ADMIN):
        return True
    if not _has_role(GM, STORE):
        return False
    if conn is None:
        with get_engine().connect() as c:
            own = _get_user_location(c)
    else:
        own = _get_user_location(conn)
    return bool(own) and str(own) == str(location_id)


# =============================================================================
# Purchase Orders
# =============================================================================

@bp.route('/purchase-orders', methods=['GET'])
@staff_required
def list_purchase_orders():
    """
    List purchase orders — filtered by role:
    - admin: all orders
    - gm/store: their location's orders
    - commissary/comm_gm: commissary orders only
    - a login with both (the commissary's own login also has a store role, so it
      can order for itself): every commissary order, plus its own location's orders
      (?location_id then narrows within those)
    ?scope=incoming   only commissary orders (the store orders the commissary fills),
                      of ONE commissary (Dec 18): commissary staff = the commissary vendor linked
                      to their location (vendors.commissary_location_id; none linked -> every
                      commissary order, as before); admins = ?commissary_vendor_id (none -> all).
                      The answer carries commissary_vendor_id = the one applied (or null).
    ?scope=ours       only the login's own location's orders (e.g. the commissary's PFG orders)
    ?q=               search: store, order (sheet) name, reference, reason, or #number
    Returns status_counts: per status for the same filters without the status one
    (the status chips), and for each order its order name (sheet_name) and, while
    picking, sections_done / sections_total.
    """
    finalize_now()
    roles        = g.user.get('roles', [])
    is_admin     = ADMIN in roles
    is_gm        = GM in roles
    is_store     = STORE in roles
    is_comm_user = any(r in roles for r in [COMMISSARY, COMM_GM])

    location_id  = request.args.get('location_id')
    vendor_id    = request.args.get('vendor_id', type=int)
    status       = request.args.get('status')
    is_comm      = request.args.get('is_commissary')
    order_type   = request.args.get('order_type')
    # Dates: ?date_field=order|delivery picks which date the from/to filter
    # and the sort use. delivery = expected_date (ETA / Needed by).
    date_field   = request.args.get('date_field', 'order')
    date_from    = request.args.get('date_from') or None
    date_to      = request.args.get('date_to') or None
    scope        = request.args.get('scope')
    q            = (request.args.get('q') or '').strip()
    page         = request.args.get('page', 1, type=int)
    per_page     = request.args.get('per_page', 20, type=int)
    offset       = (page - 1) * per_page

    own_location = None
    cm_vendor_id = None                 # the commissary this incoming list is for
    with get_engine().connect() as conn:
        if not is_admin and (is_gm or is_store or scope == 'ours'):
            own_location = _get_user_location(conn)
        if scope == 'incoming':
            if is_admin:
                cm_vendor_id = request.args.get('commissary_vendor_id', type=int)
            else:
                loc = own_location or _get_user_location(conn)
                cm_vendor_id = conn.execute(text("""
                    SELECT id FROM vendors WHERE is_commissary AND commissary_location_id = :loc
                """), {'loc': str(loc)}).scalar() if loc else None

    filters = []
    params  = {'limit': per_page, 'offset': offset}

    if scope == 'incoming':
        filters.append('po.is_commissary = TRUE')
        if cm_vendor_id:
            filters.append('po.vendor_id = :cm_vendor_id')
            params['cm_vendor_id'] = cm_vendor_id
    elif scope == 'ours':
        if not own_location and not is_admin:
            return jsonify({'error': 'This login is not linked to a location'}), 400
        if own_location:
            filters.append('po.location_id = :scope_location')
            params['scope_location'] = own_location

    if is_comm_user and not is_admin:
        # Commissary users see commissary orders; with a store role too, also
        # their own location's orders (e.g. the commissary's own PFG orders)
        if own_location:
            filters.append('(po.is_commissary = TRUE OR po.location_id = :own_location)')
            params['own_location'] = own_location
        else:
            filters.append('po.is_commissary = TRUE')
    elif own_location:
        location_id = own_location          # store / GM: their own location only

    if location_id:
        filters.append('po.location_id = :location_id')
        params['location_id'] = location_id
    if vendor_id:
        filters.append('po.vendor_id = :vendor_id')
        params['vendor_id'] = vendor_id
    status_filter = None
    if status:
        # one status, or several: ?status=open,accepted,picking,picked
        # (kept apart: the status chips' counts leave it out)
        status_filter = 'po.status = ANY(:statuses)'
        params['statuses'] = [x for x in status.split(',') if x]
    if q:
        # store, order (sheet) name, reference, reason; "#1482" or "1482" also matches the number
        qn = q.lstrip('#')
        filters.append('(l.location_name ILIKE :q OR st.name ILIKE :q OR EXISTS (SELECT 1 FROM sheet_templates qt WHERE qt.id = po.sheet_template_id AND qt.name ILIKE :q) OR po.reference ILIKE :q '
                       'OR po.reason ILIKE :q' + (' OR po.id = :qid' if qn.isdigit() else '') + ')')
        params['q'] = f'%{q}%'
        if qn.isdigit():
            params['qid'] = int(qn)
    if is_comm == 'true':
        filters.append('po.is_commissary = TRUE')
    elif is_comm == 'false':
        filters.append('po.is_commissary = FALSE')
    if order_type in ('scheduled', 'unscheduled'):
        filters.append('po.order_type = :order_type')
        params['order_type'] = order_type

    for d in (date_from, date_to):
        if d:
            try:
                date.fromisoformat(d)
            except ValueError:
                return jsonify({'error': f'Bad date: {d} (use YYYY-MM-DD)'}), 400

    date_col = 'po.expected_date' if date_field == 'delivery' else 'po.order_date'
    if date_from:
        filters.append(f'{date_col} >= CAST(:date_from AS date)')
        params['date_from'] = date_from
    if date_to:
        filters.append(f'{date_col} <= CAST(:date_to AS date)')
        params['date_to'] = date_to
    # Orders with no delivery date sort last when sorting by delivery
    order_by = ('po.expected_date DESC NULLS LAST, po.order_date DESC, po.created_at DESC'
                if date_field == 'delivery' else 'po.order_date DESC, po.created_at DESC')

    joins = """
            JOIN vendors v    ON po.vendor_id      = v.id
            LEFT JOIN locations l  ON l.store_guid::text = po.location_id
            LEFT JOIN sheet_submissions ssub ON ssub.id = po.sheet_submission_id
            LEFT JOIN sheet_templates st     ON st.id = ssub.template_id
    """
    base_where = ('WHERE ' + ' AND '.join(filters)) if filters else ''
    where = ('WHERE ' + ' AND '.join(filters + [status_filter])) if status_filter else base_where

    with get_engine().connect() as conn:
        total = conn.execute(text(f"""
            SELECT COUNT(*) FROM purchase_orders po {joins} {where}
        """), params).scalar()
        status_counts = {r.status: r.n for r in conn.execute(text(f"""
            SELECT po.status, COUNT(*) AS n FROM purchase_orders po {joins} {base_where}
            GROUP BY po.status
        """), params).fetchall()}

        rows = conn.execute(text(f"""
            SELECT
                po.id, po.location_id, po.order_date,
                po.status, po.is_commissary,
                po.created_by, po.submitted_at, po.delivered_at,
                po.created_at, po.notes,
                po.order_type, po.reason, po.reference, po.expected_date,
                v.id   AS vendor_id,
                v.name AS vendor_name,
                l.location_name,
                st.name AS sheet_name,          -- the count sheet the order came from
                {order_name_sql('po')} AS order_name,   -- see order_names.py
                COUNT(poi.id) AS line_item_count,
                (SELECT COUNT(*) FROM comm_order_sections cs WHERE cs.purchase_order_id = po.id)
                    AS sections_total,
                (SELECT COUNT(*) FROM comm_order_sections cs
                  WHERE cs.purchase_order_id = po.id AND cs.completed_at IS NOT NULL) AS sections_done
            FROM purchase_orders po
            {joins}
            LEFT JOIN purchase_order_items poi ON poi.purchase_order_id = po.id
            {where}
            GROUP BY po.id, v.id, v.name, l.location_name, st.name
            ORDER BY {order_by}
            LIMIT :limit OFFSET :offset
        """), params).mappings().all()

    return jsonify({
        'total':   total,
        'page':    page,
        'per_page': per_page,
        'pages':   max(1, (total + per_page - 1) // per_page),
        'orders':  [dict(r) for r in rows],
        'status_counts': status_counts,
        'commissary_vendor_id': cm_vendor_id,
    })


@bp.route('/purchase-orders/<int:po_id>/pdf', methods=['GET'])
@store_required
def purchase_order_pdf(po_id):
    """
    Printable PDF of a purchase order.
      Not shipped yet: the compact two-column sheet (Product, Unit, O/H, Par, Ord,
      Status) as before.
      Shipped / delivered / received (Dec 21, "record after delivery"): one wide
      table that is the record of what happened — every step with who + when
      (Ordered, Accepted, Picked, Shipped, Delivered, Received), the needed-by date,
      notes / reference, a totals line, and per line Ordered / Picked / Rcvd, the
      drop-off temperature with the limit at the time, Status (SHORT, N MISSING,
      N BACK · REASON), who picked it and the line's note.
    """
    import io
    import os
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.lib import colors
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
    )
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus.frames import Frame
    from xml.sax.saxutils import escape
    from reportlab.platypus import BaseDocTemplate, PageTemplate, KeepTogether

    with get_engine().connect() as conn:
        po = conn.execute(text("""
            SELECT
                po.id, po.location_id, po.order_date, po.expected_date,
                po.status, po.is_commissary, po.notes,
                po.created_by, po.submitted_at,
                po.shipped_at, po.shipped_by,
                po.fulfilled_at, po.fulfilled_by,
                po.accepted_at, po.accepted_by, po.picked_at,
                po.delivered_at, po.delivered_by, po.auto_received,
                po.sheet_submission_id,
                po.order_type, po.reason, po.reference,
                """ + order_name_sql('po') + """ AS order_name,
                (SELECT COUNT(*) FROM purchase_order_items c WHERE c.purchase_order_id = po.id) AS line_count,
                v.name AS vendor_name,
                l.location_name,
                l.abbreviation
            FROM purchase_orders po
            JOIN vendors v       ON po.vendor_id       = v.id
            LEFT JOIN locations l ON l.store_guid::text = po.location_id
            WHERE po.id = :id
        """), {'id': po_id}).mappings().fetchone()

        if not po:
            return jsonify({'error': 'Order not found'}), 404

        # Get items with par and on hand as the order was made
        items_raw = conn.execute(text("""
            SELECT
                poi.id,
                poi.product_name,
                poi.vendor_code,
                poi.order_quantity,
                poi.original_quantity,
                poi.is_short,
                poi.picked,
                poi.received_status,
                poi.received_quantity,
                poi.received_note,
                poi.drop_temp_f, poi.drop_temp_max_f, poi.returned_quantity, poi.return_reason,
                poi.picked_by, poi.dropped_at,
                poi.edited_by,
                poi.comm_section_id,
                poi.product_id,
                poi.order_unit_id,
                u.name  AS order_unit,
                u.abbreviation  AS order_unit_abbr,
                pu.abbreviation AS par_unit_abbr,
                cs.name AS section_name,
                cs.sort_order AS section_sort,
                -- Par and on hand as the order was made (see the lookup below)
                ic.par_qty,
                ic.par_unit_id,
                pu.name  AS par_unit,
                -- On hand in base units, to show it in the par unit (see below)
                ic.base_quantity AS on_hand_base,
                ic.base_unit_id  AS on_hand_base_unit_id,
                -- On hand: convert base_quantity back to order unit if possible
                CASE
                    WHEN uc.conversion IS NOT NULL AND uc.from_unit_id = ic.base_unit_id
                        THEN ic.base_quantity * uc.conversion
                    WHEN uc.conversion IS NOT NULL AND uc.to_unit_id = ic.base_unit_id
                        THEN ic.base_quantity / uc.conversion
                    ELSE ic.base_quantity
                END AS on_hand_qty,
                COALESCE(u.name, bu.name) AS on_hand_unit
            FROM purchase_order_items poi
            LEFT JOIN units u                ON poi.order_unit_id   = u.id
            LEFT JOIN comm_order_sections cs ON poi.comm_section_id = cs.id
            LEFT JOIN LATERAL (
                -- Par and on hand AS THE ORDER WAS MADE.
                -- 1. The order line's own copy, saved when the order sheet was
                --    submitted (on_hand / par_level). Never changes afterwards.
                -- 2. Lines added to an order by hand, and orders made before that
                --    copy existed: the order sheet inventory's numbers as they
                --    were submitted (original_quantity holds the first value if
                --    the inventory was edited since).
                -- 3. Very old orders with no sheet link: the day's count.
                SELECT s.par_qty, s.par_unit_id, s.base_quantity, s.base_unit_id
                FROM (
                    SELECT poi.par_level AS par_qty, poi.par_unit_id,
                           poi.on_hand AS base_quantity, poi.on_hand_unit_id AS base_unit_id,
                           0 AS source_rank, 0 AS row_id
                    WHERE poi.on_hand IS NOT NULL OR poi.par_level IS NOT NULL
                    UNION ALL
                    SELECT c.par_qty, c.par_unit_id,
                           COALESCE(c.original_quantity, c.base_quantity), c.base_unit_id,
                           1 AS source_rank, c.id AS row_id
                    FROM inventory_submission_counts c
                    JOIN inventory_submissions invs
                        ON c.inventory_submission_id = invs.id
                    WHERE c.product_id = poi.product_id
                    AND invs.source = 'count_sheet'
                    AND :is_scheduled
                    AND (
                        -- Direct match via sheet_submission_id
                        (:sheet_submission_id IS NOT NULL AND invs.sheet_submission_id = :sheet_submission_id)
                        OR
                        -- Fallback: match by location + date for older orders
                        (:sheet_submission_id IS NULL AND invs.location_id = :location_id AND invs.count_date = :order_date)
                    )
                    UNION ALL
                    SELECT ic2.par_qty, ic2.par_unit_id,
                           COALESCE(ic2.original_quantity, ic2.base_quantity), ic2.base_unit_id,
                           2 AS source_rank, ic2.id AS row_id
                    FROM inventory_counts ic2
                    WHERE ic2.product_id  = poi.product_id
                      AND ic2.location_id = :location_id
                      AND ic2.count_date  = :order_date
                      AND :sheet_submission_id IS NULL
                      AND :is_scheduled
                ) s
                ORDER BY s.source_rank, (s.par_qty IS NOT NULL) DESC, s.row_id DESC
                LIMIT 1
            ) ic ON TRUE
            LEFT JOIN units pu ON ic.par_unit_id  = pu.id
            LEFT JOIN units bu ON ic.base_unit_id = bu.id
            LEFT JOIN LATERAL (
                SELECT uc2.conversion, uc2.from_unit_id, uc2.to_unit_id
                FROM unit_conversions uc2
                WHERE (
                    (uc2.from_unit_id = ic.base_unit_id AND uc2.to_unit_id = poi.order_unit_id)
                    OR
                    (uc2.to_unit_id = ic.base_unit_id AND uc2.from_unit_id = poi.order_unit_id)
                )
                AND (uc2.product_id = poi.product_id OR uc2.product_id IS NULL)
                ORDER BY uc2.product_id NULLS LAST
                LIMIT 1
            ) uc ON TRUE
            """ + template_sort_join('poi') + """
            WHERE poi.purchase_order_id = :id
            ORDER BY cs.sort_order NULLS LAST, cs.name NULLS LAST, tpl.tpl_sort NULLS LAST, poi.product_name
        """), {
            'id':                  po_id,
            'sheet_submission_id': po['sheet_submission_id'],
            'location_id':         po['location_id'],
            'order_date':          po['order_date'],
            # Unscheduled orders have no inventory: never borrow the day's count
            'is_scheduled':        po['order_type'] != 'unscheduled',
        }).mappings().all()

        # Units on the printout (user, Dec 22): O/H and Par are both in the PAR unit (how the
        # store counts it), so they compare directly; Ord / Pick / Rcvd are in the ORDER unit,
        # and Ord names that unit when it differs from the par unit (e.g. "1 cs" next to par
        # 24 ea). Lines with no par keep everything in the order unit, as before. If on hand
        # can't be converted to the par unit, it prints in the order unit with that unit named.
        items_raw = [dict(r) for r in items_raw]
        conv = load_conversion_map(
            conn,
            {i['product_id'] for i in items_raw},
            {i['par_unit_id'] for i in items_raw if i['par_unit_id']},
            {i['on_hand_base_unit_id'] for i in items_raw if i['on_hand_base_unit_id']})
        for i in items_raw:
            # Flags only; the unit text itself is the abbreviation, made where the rows are drawn.
            i['oh_disp'], i['oh_in_order_unit'], i['ord_named'] = i['on_hand_qty'], False, False
            if i['par_qty'] is not None and i['par_unit_id']:
                if i['order_unit_id'] and i['order_unit_id'] != i['par_unit_id']:
                    i['ord_named'] = True
                if i['on_hand_base'] is not None:
                    f = base_factor(conv, i['par_unit_id'], i['on_hand_base_unit_id'], i['product_id'])
                    if f:
                        i['oh_disp'] = float(i['on_hand_base']) / f
                    elif i['ord_named']:
                        i['oh_in_order_unit'] = True   # still in the order unit: say so

        sections_raw = conn.execute(text("""
            SELECT id, name, sort_order FROM comm_order_sections
            WHERE purchase_order_id = :id ORDER BY sort_order
        """), {'id': po_id}).mappings().all()

    # Group by section
    section_map  = {s['id']: {'name': s['name'], 'items': []} for s in sections_raw}
    unsectioned  = []
    for item in items_raw:
        if item['comm_section_id'] and item['comm_section_id'] in section_map:
            section_map[item['comm_section_id']]['items'].append(item)
        else:
            unsectioned.append(item)

    sections = [section_map[s['id']] for s in sections_raw if section_map[s['id']]['items']]
    if unsectioned:
        sections.append({'name': 'Other', 'items': unsectioned})

    # ── PDF layout ─────────────────────────────────────────────────────────────
    buf2    = io.BytesIO()
    PAGE_W, PAGE_H = letter
    MARGIN  = 0.4 * inch
    HDR_H   = 0.70 * inch
    COL_W   = (PAGE_W - 2 * MARGIN - 6) / 2
    COL_GAP = 6

    RED   = colors.HexColor('#C0392B')
    DARK  = colors.HexColor('#1a1a1a')
    GREY  = colors.HexColor('#666666')
    LGREY = colors.HexColor('#f2f2f2')
    DGREY = colors.HexColor('#dddddd')
    WHITE = colors.white
    BLUE  = colors.HexColor('#2563eb')

    def sty(name, **kw): return ParagraphStyle(name, **kw)
    sec_hdr   = sty('S', fontSize=8,   fontName='Times-Bold',   textColor=WHITE,  leading=6)
    sub_hdr   = sty('H', fontSize=7, fontName='Times-Bold',   textColor=DARK,   leading=7)
    item_name = sty('I', fontSize=6,   fontName='Times-Roman',    textColor=DARK,   leading=5)
    par_style = sty('P', fontSize=6,   fontName='Times-Roman',    textColor=GREY,   leading=5)
    short_sty = sty('X', fontSize=6,   fontName='Times-Bold', textColor=RED,  leading=5)

    # Columns: Product | Unit | O/H | Par | Ord | Status. Unscheduled orders have no
    # count behind them, so O/H and Par (always blank) are left out.
    counted = po['order_type'] != 'unscheduled'
    if counted:
        ITEM_W = [COL_W * 0.35, COL_W * 0.15, COL_W * 0.10, COL_W * 0.10, COL_W * 0.13, COL_W * 0.17]
        HEADS  = ['Product', 'Unit', 'O/H', 'Par', 'Ord', 'Status']
    else:
        ITEM_W = [COL_W * 0.50, COL_W * 0.17, COL_W * 0.15, COL_W * 0.18]
        HEADS  = ['Product', 'Unit', 'Ord', 'Status']

    PDF_REASONS = {'damaged': 'Damaged', 'too_warm': 'Too warm', 'wrong_item': 'Wrong item', 'quality': 'Quality'}

    def build_section_table(section):
        rows = []
        rows.append([Paragraph(section['name'], sec_hdr)] + [''] * (len(HEADS) - 1))
        rows.append([Paragraph(h, sub_hdr) for h in HEADS])
        for item in section['items']:
            par_text = ''
            if item['par_qty'] is not None:
                par_text = f"{float(item['par_qty']):g}"

            oh_text = ''
            if item['oh_disp'] is not None:
                oh_text = f"{round(float(item['oh_disp']), 2):g}" + (f" {ord_abbr(item)}" if item['oh_in_order_unit'] else '')

            order_text = f"{float(item['order_quantity']):g}" if item['order_quantity'] is not None else ''
            if order_text and item['ord_named']:
                order_text += f" {ord_abbr(item)}"


            if (item['original_quantity'] is not None and
                item['order_quantity'] is not None and
                float(item['original_quantity']) != float(item['order_quantity'])):
                order_text += f" (was {float(item['original_quantity']):g})"

            # Status: SHORT (picked less), then the drop-off (Dec 21): what wasn't
            # dropped off (N MISSING / N BACK · REASON), the temperature taken, or the
            # store's received mark
            parts = []
            if item['is_short']:
                parts.append('SHORT')
            ret = float(item['returned_quantity']) if item['returned_quantity'] is not None else 0
            if ret > 0:
                parts.append(f"{ret:g} MISSING" if item['return_reason'] == 'missing'
                             else f"{ret:g} BACK · {PDF_REASONS.get(item['return_reason'], item['return_reason'] or '').upper()}")
            elif item['received_status']:
                parts.append(item['received_status'].upper())
            if item['drop_temp_f'] is not None:
                parts.append(f"{float(item['drop_temp_f']):g}°F")
            status_text = '<br/>'.join(parts)
            flagged = item['is_short'] or ret > 0

            # Same abbreviation as the record after delivery (par unit; order unit when no par:
            # unscheduled orders, lines added by hand)
            unit_text = line_unit_abbr(item)

            name_style = short_sty if item['is_short'] else item_name
            cells = [Paragraph(item['product_name'], name_style), Paragraph(unit_text, par_style)]
            if counted:
                cells += [Paragraph(oh_text, par_style), Paragraph(par_text, par_style)]
            cells += [Paragraph(order_text, par_style),
                      Paragraph(status_text, short_sty if flagged else par_style)]
            rows.append(cells)

        row_count = len(rows)
        t = Table(rows, colWidths=ITEM_W, repeatRows=2)
        t.setStyle(TableStyle([
            ('BACKGROUND',    (0,0), (-1,0), RED),
            ('TEXTCOLOR',     (0,0), (-1,0), WHITE),
            ('SPAN',          (0,0), (-1,0)),
            ('FONTNAME',      (0,0), (-1,0), 'Times-Bold'),
            ('FONTSIZE',      (0,0), (-1,0), 4),
            ('TOPPADDING',    (0,0), (-1,0), 0),
            ('BOTTOMPADDING', (0,0), (-1,0), 3),
            ('LEFTPADDING',   (0,0), (-1,0), 3),
            ('BACKGROUND',    (0,1), (-1,1), LGREY),
            ('TOPPADDING',    (0,1), (-1,1), 3),
            ('BOTTOMPADDING', (0,1), (-1,1), 3),
            ('FONTSIZE',      (0,2), (-1,-1), 4),
            ('TOPPADDING',    (0,2), (-1,-1), 1),
            ('BOTTOMPADDING', (0,2), (-1,-1), 5),
            ('LEFTPADDING',   (0,0), (-1,-1), 2),
            ('RIGHTPADDING',  (0,0), (-1,-1), 2),
            ('VALIGN',        (0,0), (-1,-1), 'MIDDLE'),
            *[('BACKGROUND',  (0,i), (-1,i), LGREY if i % 2 == 0 else WHITE)
              for i in range(2, row_count)],
            ('LINEBELOW',     (0,1), (-1,-1), 0.25, DGREY),
            ('BOX',           (0,0), (-1,-1), 0.5, DGREY),
        ]))
        return t

    # ── Record after delivery (shipped and later) ──────────────────────────────
    record   = po['status'] in ('shipped', 'delivered', 'fulfilled')
    comm     = bool(po['is_commissary'])
    arrived  = po['status'] in ('delivered', 'fulfilled')
    FULL_W   = PAGE_W - 2 * MARGIN
    rec_name = sty('RN', fontSize=6.5, fontName='Times-Roman', textColor=DARK, leading=7.3)
    rec_cell = sty('RC', fontSize=6.5, fontName='Times-Roman', textColor=DARK, leading=7.3)
    rec_grey = sty('RG', fontSize=6,   fontName='Times-Roman', textColor=GREY, leading=7)
    rec_red  = sty('RR', fontSize=6.5, fontName='Times-Bold',  textColor=RED,  leading=7.3)
    rec_hdr  = sty('RH', fontSize=6,   fontName='Times-Bold',  textColor=DARK, leading=7)
    rec_sec  = sty('RS', fontSize=7.5, fontName='Times-Bold',  textColor=WHITE, leading=8)

    from zoneinfo import ZoneInfo
    from datetime import datetime as _dt
    ET = ZoneInfo('America/New_York')

    def when(v, date_only=False):
        if not v:
            return ''
        if not hasattr(v, 'hour'):
            try:
                v = _dt.fromisoformat(str(v))
            except ValueError:
                return str(v)[:16]
        if date_only or (v.hour == 0 and v.minute == 0 and v.tzinfo is None):
            return f"{v:%a %b} {v.day}"
        if v.tzinfo is not None:
            v = v.astimezone(ET)
        return f"{v:%b} {v.day}, {v.hour % 12 or 12}:{v:%M} {'AM' if v.hour < 12 else 'PM'}"

    who = lambda v: (v or '').split('@')[0]
    q   = lambda v: '' if v is None else f"{float(v):g}"

    def timeline():
        """(label, when, who) for the header: every step of the order, once."""
        steps = [('Ordered', when(po['submitted_at']) or when(po['order_date'], date_only=True), who(po['created_by']))]
        if comm:
            pickers = sorted({who(i['picked_by']) for i in items_raw if i['picked_by']})
            steps += [('Accepted', when(po['accepted_at']), who(po['accepted_by'])),
                      ('Picked',   when(po['picked_at']), ', '.join(pickers)),
                      ('Shipped',  when(po['shipped_at']), who(po['shipped_by']))]
        steps += [('Delivered', when(po['delivered_at']),
                   who(po['delivered_by']) or ('no drop-off signed' if comm and po['delivered_at'] else '')),
                  ('Received', when(po['fulfilled_at']),
                   'automatically' if po['auto_received'] else who(po['fulfilled_by']))]
        return steps

    def rcvd_of(i):
        """What arrived: the line's received amount, else all that was sent (once it arrived)."""
        if not arrived:
            return None
        if i['received_status'] == 'returned':
            return 0.0
        if i['received_quantity'] is not None:
            return float(i['received_quantity'])
        return float(i['order_quantity'] or 0)

    counted_rec = po['order_type'] != 'unscheduled'
    # Status codes (3 letters to save room; the key prints under the tables, only the ones used)
    CODES = {'missing': 'MIS', 'damaged': 'DMG', 'too_warm': 'OOT', 'wrong_item': 'WRG', 'quality': 'QLT'}
    CODE_KEY = [('sht', 'SHT', 'short at the commissary'), ('missing', 'MIS', 'missing (not on the truck)'),
                ('damaged', 'DMG', 'sent back, damaged'), ('too_warm', 'OOT', 'sent back, out of temp'),
                ('wrong_item', 'WRG', 'sent back, wrong item'), ('quality', 'QLT', 'sent back, quality / expired'),
                ('chg', 'CHG', 'changed at the store')]
    used = set()

    # Units on the printout: units.abbreviation (≤ 4, set on the Units page; Dec 21). Without
    # one (e.g. a product's own unit): the usual short form, else the name's first 4 letters.
    UNIT_ABBR = {'container': 'cont', 'containers': 'cont', 'quart': 'qt', 'quarts': 'qt', 'pint': 'pt',
                 'gallon': 'gal', 'gallons': 'gal', 'pound': 'lb', 'pounds': 'lb', 'lbs': 'lb', 'ounce': 'oz',
                 'ounces': 'oz', 'each': 'ea', 'case': 'cs', 'cases': 'cs', 'bottle': 'btl', 'bucket': 'bkt',
                 'dozen': 'dz', 'sleeve': 'slv', 'package': 'pkg', 'pack': 'pk', 'bunch': 'bnch',
                 'portion': 'port', 'piece': 'pc', 'pieces': 'pc', 'sheet': 'sht', 'liter': 'l', 'kilogram': 'kg',
                 'gram': 'g', 'tray': 'tray', 'rack': 'rack', 'carton': 'ctn', 'box': 'box', 'bag': 'bag'}

    def short_unit(u):
        u = (u or '').strip()
        if len(u) <= 4:
            return u
        return UNIT_ABBR.get(u.lower(), u[:4])

    def ord_abbr(i):
        return i['order_unit_abbr'] or short_unit(i['order_unit'] or '')

    def line_unit_abbr(i):
        """The Unit column on both printouts: the par unit's abbreviation, or the order unit's when no par."""
        if i['par_qty'] is not None:
            return i['par_unit_abbr'] or short_unit(i['par_unit'] or '')
        return ord_abbr(i)
    # Two columns per page, like the sheet before shipping (user Dec 21: trimmed version). Unit
    # = its abbreviation; the line's note under its status; who picked is in the header's
    # Picked line; the temperature limit is kept in the data (OOT marks over).
    REC_HEADS = ['Product', 'Unit'] + (['O/H', 'Par'] if counted_rec else []) + ['Ord'] \
        + (['Pick'] if comm else []) + ['Rcvd'] + (['Temp'] if comm else []) + ['Status']
    REC_IN    = {'Unit': 0.30, 'O/H': 0.27, 'Par': 0.27, 'Ord': 0.27, 'Pick': 0.29, 'Rcvd': 0.30, 'Temp': 0.34, 'Status': 0.70}
    fixed = sum(REC_IN[h] for h in REC_HEADS if h != 'Product') * inch
    REC_W = [COL_W - fixed if h == 'Product' else REC_IN[h] * inch for h in REC_HEADS]

    def record_row(i):
        asked  = i['original_quantity'] if i['original_quantity'] is not None else i['order_quantity']
        picked = i['order_quantity']
        rc     = rcvd_of(i)
        ret    = float(i['returned_quantity']) if i['returned_quantity'] is not None else 0
        status = []
        if i['is_short']:
            # How many short: what the store asked minus what was picked
            gap = (float(asked) - float(picked)) if asked is not None and picked is not None else 0
            status.append(f"{gap:g} SHT" if gap > 0 else 'SHT')
        if ret > 0:
            status.append(f"{ret:g} {CODES.get(i['return_reason'], (i['return_reason'] or '?')[:3].upper())}")
            used.add(i['return_reason'])
        elif arrived and rc is not None and picked is not None and rc != float(picked):
            status.append('CHG')
            used.add('chg')
        if i['is_short']:
            used.add('sht')
        temp_txt, temp_over = '', False
        if i['drop_temp_f'] is not None and i['return_reason'] != 'missing':
            t = float(i['drop_temp_f'])
            mx = i['drop_temp_max_f']
            temp_over = mx is not None and t > float(mx)
            temp_txt = f"{t:g}°F"
        unit = line_unit_abbr(i)
        note = i['received_note'] or ''
        status_html = ' · '.join(status) + (
            f"{'<br/>' if status else ''}<font name='Times-Roman' color='#666666' size='5.5'>{escape(note)}</font>" if note else '')
        cells = {
            'Product':   Paragraph(escape(i['product_name'] or ''), rec_name),
            'Unit':      Paragraph(escape(unit), rec_grey),
            'O/H':       Paragraph(('' if i['oh_disp'] is None else f"{round(float(i['oh_disp']), 2):g}")
                                   + (f" {ord_abbr(i)}" if i['oh_in_order_unit'] else ''), rec_grey),
            'Par':       Paragraph(q(i['par_qty']), rec_grey),
            'Ord':       Paragraph(q(asked) + (f" {ord_abbr(i)}" if i['ord_named'] and asked is not None else ''), rec_cell),
            'Pick':      Paragraph(q(picked), rec_red if i['is_short'] else rec_cell),
            'Rcvd':      Paragraph('' if rc is None else f"{rc:g}",
                                   rec_red if rc is not None and picked is not None and rc < float(picked) else rec_cell),
            'Temp':      Paragraph(temp_txt, rec_red if temp_over else rec_cell),
            'Status':    Paragraph(status_html, rec_red),
        }
        return [cells[h] for h in REC_HEADS]

    def record_section_table(section):
        rows = [[Paragraph(escape(section['name'] or ''), rec_sec)] + [''] * (len(REC_HEADS) - 1),
                [Paragraph(h, rec_hdr) for h in REC_HEADS]]
        rows += [record_row(i) for i in section['items']]
        t = Table(rows, colWidths=REC_W, repeatRows=2)
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), RED), ('SPAN', (0, 0), (-1, 0)),
            ('BACKGROUND', (0, 1), (-1, 1), LGREY),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 2), ('RIGHTPADDING', (0, 0), (-1, -1), 1.5),
            ('TOPPADDING', (0, 0), (-1, -1), 1), ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5),
            *[('BACKGROUND', (0, r), (-1, r), LGREY if r % 2 == 1 else WHITE) for r in range(2, len(rows))],
            ('LINEBELOW', (0, 1), (-1, -1), 0.25, DGREY),
            ('BOX', (0, 0), (-1, -1), 0.5, DGREY),
        ]))
        return t

    story = []
    if record:
        HDR_H = 0.58 * inch          # the record's header is filled; no empty band under it
        # No summary at the top (user Dec 21: wasted space); the columns start under the header.
        # The order's notes print at the end, with the code key.
        for section in sections:
            story.append(record_section_table(section))
            story.append(Spacer(1, 5))
        keys = [f"<b>{c}</b> {txt}" for k, c, txt in CODE_KEY if k in used]
        key_sty = sty('KY', fontSize=6, fontName='Helvetica', textColor=GREY, leading=7.5)
        if po['notes']:
            story.append(Paragraph(f"<b>Order notes:</b> {escape(po['notes'])}", key_sty))
        if keys:
            story.append(Paragraph(' · '.join(keys), key_sty))
    else:
        for section in sections:
            story.append(build_section_table(section))
            story.append(Spacer(1, 4))

    # ── Canvas header ──────────────────────────────────────────────────────────
    logo_path   = os.path.join(os.path.dirname(__file__), '..', 'frontend', 'public', 'logo.png')
    order_date  = str(po['order_date'])[:10] if po['order_date'] else '—'
    status_str  = {'fulfilled': 'RECEIVED'}.get(po['status'], po['status'].upper())
    due         = po['expected_date'] or po['order_date']
    if due and not hasattr(due, 'day'):
        from datetime import date as _date
        try:
            due = _date.fromisoformat(str(due)[:10])
        except ValueError:
            pass
    due_text    = f"{due:%a, %b} {due.day}" if hasattr(due, 'day') else str(due or '')[:10]
    # Short sub-line (user, Dec 22: the header got crowded): the store's abbreviation (VN) and
    # "Del" for the delivery date.
    sub_parts   = [po['abbreviation'] or po['location_name'] or '',
                   f"{'Needed by' if po['order_type'] == 'unscheduled' else 'Del'} {due_text}" if due else '',
                   f"#{po['id']}", f"{po['line_count']} {'item' if po['line_count'] == 1 else 'items'}"]
    sub_parts = [x for x in sub_parts if x]
    # Third line (user, Dec 22): the vendor on its own line, then the reference after it.
    third_parts = ([f"{po['vendor_name']}"] if not po['is_commissary'] and po['vendor_name'] else []) \
        + ([po['reference']] if po['reference'] else [])

    def draw_header(canvas, doc):
        canvas.saveState()
        y_top = PAGE_H - MARGIN * 0.6

        if os.path.exists(logo_path):
            canvas.drawImage(logo_path, MARGIN, y_top - 0.5*inch,
                             width=1.0*inch, height=0.4*inch,
                             preserveAspectRatio=True, mask='auto')
            x_title = MARGIN + 1.1*inch
        else:
            canvas.setFont('Helvetica-Bold', 9)
            canvas.setFillColor(RED)
            canvas.drawString(MARGIN, y_top - 0.20*inch, "Anita's New Mexico")
            x_title = MARGIN + 1.4*inch

        # The order name is the title (order_names.py):
        #   name  /  Store · Del <day> · #id · n items  /  from <vendor> · reference
        meta_x  = PAGE_W - MARGIN - (4.0 if record else 2.2)*inch
        room    = meta_x - x_title - 0.15*inch
        title   = po['order_name'] or ' · '.join(x for x in [po['location_name'], po['vendor_name']] if x)
        size = 12          # (was 14; smaller per user Dec 21)
        while size > 8 and canvas.stringWidth(title, 'Helvetica-Bold', size) > room:
            size -= 0.5
        while len(title) > 4 and canvas.stringWidth(title, 'Helvetica-Bold', size) > room:
            title = title[:-2].rstrip() + '…'
        canvas.setFillColor(DARK)
        canvas.setFont('Helvetica-Bold', size)
        # Title raised to line up with the top of the right-hand block (user, Dec 22), so the
        # store / date line and the vendor (+ reference) line fit under it, above the red rule.
        y_t, y_s, y_r = 0.20, 0.33, 0.445
        canvas.drawString(x_title, y_top - y_t*inch, title)
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(GREY)
        canvas.drawString(x_title, y_top - y_s*inch, ' · '.join(sub_parts))
        if third_parts:
            third = ' · '.join(third_parts)
            while len(third) > 4 and canvas.stringWidth(third, 'Helvetica', 7.5) > room:
                third = third[:-2].rstrip() + '…'
            canvas.drawString(x_title, y_top - y_r*inch, third)

        if record:
            # The record: Status + every step (when · who) in two columns, using the
            # header's right side; nothing repeated in the body.
            steps = [('Status', status_str, '')] + timeline()
            half  = (len(steps) + 1) // 2
            col_w = 2.0*inch
            for ci, chunk in enumerate((steps[:half], steps[half:])):
                x = meta_x + ci * col_w
                y = y_top - 0.13*inch
                for label, val, by in chunk:
                    canvas.setFont('Helvetica', 6.5)
                    canvas.setFillColor(GREY)
                    canvas.drawString(x, y, label)
                    vx = x + 0.5*inch
                    canvas.setFont('Helvetica-Bold', 6.5)
                    canvas.setFillColor(DARK)
                    v = val or '—'
                    canvas.drawString(vx, y, v)
                    if by:
                        canvas.setFont('Helvetica', 6.5)
                        canvas.setFillColor(GREY)
                        bx = vx + canvas.stringWidth(v, 'Helvetica-Bold', 6.5)
                        txt = f" · {by}"
                        room_by = x + col_w - 0.08*inch - bx
                        while len(txt) > 4 and canvas.stringWidth(txt, 'Helvetica', 6.5) > room_by:
                            txt = txt[:-2].rstrip() + '…'
                        canvas.drawString(bx, y, txt)
                    y -= 0.115*inch
            lines = []
        else:
            lines = [
                ('Order Date', when(po['order_date'], date_only=True) or '—'),
                ('Status',     status_str),
                ('Created by', who(po['created_by'])),
            ]
            if po['notes']:
                lines.append(('Notes', po['notes']))

        y = y_top - 0.15*inch
        for label, val in lines:
            canvas.setFont('Helvetica', 6.5)
            canvas.setFillColor(GREY)
            canvas.drawString(meta_x, y, f"{label}:")
            canvas.setFont('Helvetica-Bold', 6.5)
            canvas.setFillColor(DARK)
            canvas.drawString(meta_x + 0.65*inch, y, str(val))
            y -= 0.11*inch

        canvas.setStrokeColor(RED)
        canvas.setLineWidth(1.5)
        canvas.line(MARGIN, y_top - HDR_H + 4, PAGE_W - MARGIN, y_top - HDR_H + 4)
        canvas.restoreState()

    def draw_later(canvas, doc): pass

    doc2 = BaseDocTemplate(buf2, pagesize=letter,
        leftMargin=MARGIN, rightMargin=MARGIN,
        topMargin=MARGIN,  bottomMargin=MARGIN)

    def first_frames():
        if record:   # columns start right under the header line
            body_h = (PAGE_H - MARGIN * 0.6 - HDR_H - 3) - MARGIN
        else:
            body_h = PAGE_H - 2*MARGIN - HDR_H - 8
        return [
            Frame(MARGIN, MARGIN, COL_W, body_h,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id='left'),
            Frame(MARGIN + COL_W + COL_GAP, MARGIN, COL_W, body_h,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id='right'),
        ]

    def later_frames():
        body_h = PAGE_H - 2*MARGIN
        return [
            Frame(MARGIN, MARGIN, COL_W, body_h,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id='left'),
            Frame(MARGIN + COL_W + COL_GAP, MARGIN, COL_W, body_h,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id='right'),
        ]

    from reportlab.platypus import NextPageTemplate
    doc2.addPageTemplates([
        PageTemplate(id='First', frames=first_frames(), onPage=draw_header),
        PageTemplate(id='Later', frames=later_frames(), onPage=draw_later),
    ])

    full_story = [NextPageTemplate('Later')] + story
    doc2.build(full_story)
    buf2.seek(0)

    from flask import send_file
    filename = order_file_name(po['order_name'], po['location_name'], due, po_id, po['vendor_name'])
    return send_file(buf2, mimetype='application/pdf', as_attachment=False, download_name=filename)


@bp.route('/purchase-orders/<int:po_id>', methods=['GET'])
@staff_required
def get_purchase_order(po_id):
    """Get purchase order detail with line items."""
    finalize_now()
    with get_engine().connect() as conn:
        po = conn.execute(text("""
            SELECT
                po.id, po.location_id, po.order_date, po.expected_date,
                po.status, po.is_commissary, po.notes,
                po.created_by, po.submitted_at,
                po.shipped_at, po.shipped_by, po.picked_at, po.accepted_at, po.accepted_by,
                po.fulfilled_at, po.fulfilled_by,
                po.delivered_at, po.delivered_by, po.receive_by, po.auto_received,
                COALESCE(po.expected_date, po.order_date + 1) AS due_day,
                (NOW() AT TIME ZONE :tz)::date AS today,
                po.sheet_submission_id,
                po.order_type, po.reason, po.reference,
                po.created_at, po.updated_at,
                """ + order_name_sql('po') + """ AS order_name,
                v.id   AS vendor_id,
                v.name AS vendor_name,
                l.location_name
            FROM purchase_orders po
            JOIN vendors v   ON po.vendor_id      = v.id
            LEFT JOIN locations l ON l.store_guid::text = po.location_id
            WHERE po.id = :id
        """), {'id': po_id, 'tz': STORE_TZ}).mappings().fetchone()

        if not po:
            return jsonify({'error': 'Order not found'}), 404

        items = conn.execute(text("""
            SELECT
                poi.id,
                poi.product_id,
                poi.vendor_item_id,
                poi.vendor_code,
                poi.product_name,
                poi.order_quantity,
                poi.original_quantity,
                poi.base_quantity,
                poi.base_unit_id,
                poi.is_short,
                poi.picked,
                poi.picked_by,
                poi.picked_at,
                poi.received_status,
                poi.received_quantity,
                poi.received_note,
                poi.drop_temp_f, poi.drop_temp_max_f, poi.returned_quantity, poi.return_reason,
                poi.received_by,
                poi.received_at,
                poi.edited_by,
                poi.edited_at,
                poi.notes,
                poi.comm_section_id,
                u.name  AS order_unit,
                u.id    AS order_unit_id,
                cs.name AS section_name,
                cs.sort_order AS section_sort
            FROM purchase_order_items poi
            LEFT JOIN units u             ON poi.order_unit_id   = u.id
            LEFT JOIN comm_order_sections cs ON poi.comm_section_id = cs.id
            """ + template_sort_join('poi') + """
            WHERE poi.purchase_order_id = :id
            ORDER BY cs.sort_order NULLS LAST, cs.name NULLS LAST, tpl.tpl_sort NULLS LAST, poi.product_name
        """), {'id': po_id}).mappings().all()

        sections = conn.execute(text("""
            SELECT id, name, sort_order, claimed_by, claimed_at, completed_by, completed_at,
                   (claimed_key IS NOT NULL
                    AND claim_seen_at >= NOW() - make_interval(mins => 15)) AS held
            FROM comm_order_sections
            WHERE purchase_order_id = :id
            ORDER BY sort_order
        """), {'id': po_id}).mappings().all()

    result = dict(po)
    result['items']    = [dict(i) for i in items]
    result['sections'] = [dict(s) for s in sections]
    # The order is for the user's own location: store-side actions (edit while
    # open, receive, fulfill) are only for that location (admins: any)
    result['own_location'] = own_store_location(po['location_id'])
    # Receiving: may the store receive / change lines now?
    ok, why = receivable(po, None)
    result['receivable']     = ok
    result['receive_reason'] = why
    return jsonify(result)



# =============================================================================
# Admin: correct an order's times (record keeping, demos)
# =============================================================================
# Every time the order has can be set by an admin: the Ordered and Delivery DATES,
# and the Accepted / Picked / Shipped / Delivered / Received TIMES (Delivered =
# delivered_at, when it arrived, what usage counts; Received = fulfilled_at, the
# store's sign-off). A time can only be changed once it exists (nothing is
# invented), and Received only once the order is received. Who did each step is
# not changed.
# No reason is asked (user, Dec 18); each change is logged in operator_signoffs
# (action purchase_order.time_correction, note "field: old -> new"), so the
# original is never lost. Moving Delivered on an order still in its change window
# moves the window's end (receive_by) with it. Usage follows delivered_at.

ADMIN_TIME_FIELDS = {          # field -> (kind, label)
    'order_date':    ('date', 'Ordered'),
    'expected_date': ('date', 'Delivery'),
    'accepted_at':   ('time', 'Accepted'),
    'picked_at':     ('time', 'Picked'),
    'shipped_at':    ('time', 'Shipped'),
    'delivered_at':  ('time', 'Delivered'),
    'fulfilled_at':  ('time', 'Received'),
}
RECEIVED_ONLY = ('fulfilled_at',)


@bp.route('/purchase-orders/<int:po_id>/times', methods=['PUT'])
@admin_required
def update_order_times(po_id):
    """
    Body: any of ADMIN_TIME_FIELDS. Dates as YYYY-MM-DD; times as ISO strings with
    a time zone (the page sends UTC). Returns {changed: [field, ...]}.
    """
    from datetime import date as _date, datetime as _dt
    data = request.get_json(force=True, silent=True) or {}
    unknown = [k for k in data if k not in ADMIN_TIME_FIELDS]
    if unknown:
        return jsonify({'error': f"Can't change: {', '.join(unknown)}"}), 400
    try:
        with get_engine().begin() as conn:
            po = conn.execute(text(f"""
                SELECT id, status, location_id, {', '.join(ADMIN_TIME_FIELDS)}
                FROM purchase_orders WHERE id = :id FOR UPDATE
            """), {'id': po_id}).mappings().fetchone()
            if not po:
                return jsonify({'error': 'Order not found'}), 404

            updates, notes = {}, []
            for field, raw in data.items():
                kind, label = ADMIN_TIME_FIELDS[field]
                old = po[field]
                if kind == 'date':
                    if not raw:
                        if field == 'order_date':
                            return jsonify({'error': 'Ordered needs a date'}), 400
                        new = None
                    else:
                        try:
                            new = _date.fromisoformat(str(raw)[:10])
                        except ValueError:
                            return jsonify({'error': f'{label}: not a date'}), 400
                    same = (str(old)[:10] if old else None) == (str(new) if new else None)
                else:
                    if old is None:
                        return jsonify({'error': f'{label} has no time yet, so there is nothing to correct'}), 400
                    if field in RECEIVED_ONLY and po['status'] != 'fulfilled':
                        return jsonify({'error': f'{label} can only be corrected once the order is received'}), 400
                    if not raw:
                        return jsonify({'error': f'{label} needs a time'}), 400
                    try:
                        new = _dt.fromisoformat(str(raw).replace('Z', '+00:00'))
                    except ValueError:
                        return jsonify({'error': f'{label}: not a time'}), 400
                    if new.tzinfo is None:
                        return jsonify({'error': f'{label}: the time needs a time zone'}), 400
                    old_dt = old if hasattr(old, 'tzinfo') else _dt.fromisoformat(str(old))
                    same = abs((old_dt - new).total_seconds()) < 60      # minute precision on the page
                if same:
                    continue
                updates[field] = new.isoformat() if new is not None else None
                notes.append((field, f"{label}: {old if old is not None else '—'} -> {new if new is not None else '—'}"))

            if not updates:
                return jsonify({'changed': []})

            sets = ', '.join(
                f"{f} = CAST(:{f} AS {'date' if ADMIN_TIME_FIELDS[f][0] == 'date' else 'timestamptz'})"
                for f in updates)
            conn.execute(text(f"UPDATE purchase_orders SET {sets}, updated_at = NOW() WHERE id = :id"),
                         {**updates, 'id': po_id})
            if 'delivered_at' in updates and po['status'] == 'delivered':
                conn.execute(text("UPDATE purchase_orders SET receive_by = :rb WHERE id = :id"),
                             {'rb': receive_by_for(conn, po['location_id'], updates['delivered_at']), 'id': po_id})

            signer = signer_for(conn, po['location_id'])
            for field, note in notes:
                record_signoff(conn, signer, 'purchase_order.time_correction', 'purchase_order', po_id,
                               po['location_id'], note=note[:500])
        return jsonify({'changed': [f for f, _ in notes]})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'update_order_times: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>', methods=['DELETE'])
@admin_required
def delete_purchase_order(po_id):
    """Delete a purchase order and all its line items. Admin only."""
    try:
        with get_engine().begin() as conn:
            # CASCADE handles purchase_order_items
            conn.execute(text("""
                DELETE FROM purchase_orders WHERE id = :id
            """), {'id': po_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'delete_purchase_order: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>', methods=['PUT'])
@manage_required
def update_purchase_order(po_id):
    """
    Update order status, notes, or expected_date.
    Times are corrected with PUT /purchase-orders/<id>/times (admin).
    Fulfilling goes through POST /fulfill (it marks the lines received), not here.
    """
    data = request.get_json(force=True)
    new_status = data.get('status')
    if new_status == 'fulfilled':
        return jsonify({'error': 'Use Mark Fulfilled (POST /fulfill) to fulfill an order'}), 400
    try:
        with get_engine().begin() as conn:
            if 'received_at' in data:
                return jsonify({'error': 'Correct times with Edit times (PUT /purchase-orders/<id>/times)'}), 400
            if new_status in ('open', 'accepted'):
                # Sent back: claims and completed sections go; line marks stay
                clear_picking(conn, po_id)
            if new_status in ('picking', 'picked'):
                return jsonify({'error': 'Picking statuses are set by the pick screen'}), 400
            if new_status == 'delivered':
                return jsonify({'error': 'Delivered is set by the commissary driver at the store (Mark delivered)'}), 400
            if new_status in ('open', 'accepted', 'shipped'):
                # Sent back from delivered / received: the drop-off and receiving
                # start over (sign-offs keep the history), so the order never shows
                # "shipped" with a delivery on it
                prev = conn.execute(text("SELECT status FROM purchase_orders WHERE id = :id FOR UPDATE"),
                                    {'id': po_id}).scalar()
                if prev in ('delivered', 'fulfilled'):
                    conn.execute(text("""
                        UPDATE purchase_orders SET
                            delivered_at = NULL, delivered_by = NULL, receive_by = NULL,
                            fulfilled_at = NULL, fulfilled_by = NULL,
                            auto_received = FALSE
                        WHERE id = :id
                    """), {'id': po_id})
                    conn.execute(text("""
                        UPDATE purchase_order_items SET
                            dropped_at = NULL, dropped_by = NULL,
                            drop_temp_f = NULL, drop_temp_max_f = NULL, returned_quantity = NULL, return_reason = NULL,
                            received_status = NULL, received_quantity = NULL, received_base_quantity = NULL,
                            received_note = NULL, received_by = NULL, received_at = NULL
                        WHERE purchase_order_id = :id
                    """), {'id': po_id})
            conn.execute(text("""
                UPDATE purchase_orders SET
                    status        = COALESCE(:status, status),
                    notes         = COALESCE(:notes, notes),
                    expected_date = COALESCE(:expected_date, expected_date),
                    submitted_at  = CASE WHEN :status = 'submitted' AND submitted_at IS NULL
                                         THEN NOW() ELSE submitted_at END,
                    shipped_at    = CASE WHEN :status = 'shipped' AND shipped_at IS NULL
                                         THEN NOW() ELSE shipped_at END,
                    shipped_by    = CASE WHEN :status = 'shipped' AND shipped_by IS NULL
                                         THEN :by ELSE shipped_by END,
                    fulfilled_at  = CASE WHEN :status = 'fulfilled' AND fulfilled_at IS NULL
                                         THEN NOW() ELSE fulfilled_at END,
                    fulfilled_by  = CASE WHEN :status = 'fulfilled' AND fulfilled_by IS NULL
                                         THEN :by ELSE fulfilled_by END,
                    updated_at    = NOW()
                WHERE id = :id
            """), {
                'id':            po_id,
                'status':        new_status,
                'notes':         data.get('notes'),
                'expected_date': data.get('expected_date'),
                'by':            g.user.get('email'),
            })
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'update_purchase_order: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>/items', methods=['POST'])
@manage_required
def add_order_item(po_id):
    """
    Add a product to an existing draft PO.
    - Resolves vendor item from location_vendor_items (falls back to global active)
    - For commissary POs, looks up comm template to assign correct section
    - Creates 'Other' section if product not found in template
    """
    data       = request.get_json(force=True)
    product_id = data.get('product_id')
    quantity   = data.get('order_quantity', 0)
    unit_id    = data.get('unit_id')  # optional override

    if not product_id:
        return jsonify({'error': 'product_id is required'}), 400

    try:
        with get_engine().begin() as conn:
            # Get PO info
            po = conn.execute(text("""
                SELECT po.id, po.location_id, po.vendor_id, po.is_commissary, po.status
                FROM purchase_orders po
                WHERE po.id = :id
            """), {'id': po_id}).fetchone()

            if not po:
                return jsonify({'error': 'Order not found'}), 404
            if po.status not in ('accepted', 'picking', 'picked'):
                return jsonify({'error': 'Items can only be added once the order is accepted, before it ships'}), 400

            # Resolve vendor item
            vendor_item = conn.execute(text("""
                SELECT
                    COALESCE(lvi_vi.id,            vi_g.id)            AS vendor_item_id,
                    COALESCE(lvi_vi.vendor_code,   vi_g.vendor_code)   AS vendor_code,
                    COALESCE(lvi_vi.order_unit_id, vi_g.order_unit_id) AS order_unit_id,
                    COALESCE(lvi_vi.price,         vi_g.price)         AS price,
                    p.name      AS product_name,
                    p.base_unit_id
                FROM products p
                LEFT JOIN location_vendor_items lvi
                    ON lvi.product_id = p.id AND lvi.location_id = :location_id
                LEFT JOIN vendor_items lvi_vi ON lvi.vendor_item_id = lvi_vi.id
                LEFT JOIN vendor_items vi_g
                    ON vi_g.product_id = p.id AND vi_g.active = TRUE
                WHERE p.id = :product_id
            """), {
                'product_id':  product_id,
                'location_id': po.location_id,
            }).fetchone()

            if not vendor_item:
                return jsonify({'error': 'Product not found'}), 404

            # Resolve comm section if commissary order
            comm_section_id = None
            if po.is_commissary:
                # Look up template for this location+vendor
                template = conn.execute(text("""
                    SELECT ct.id FROM comm_order_templates ct
                    WHERE ct.location_id = :location_id
                    AND ct.vendor_id     = :vendor_id
                    AND ct.active        = TRUE
                    LIMIT 1
                """), {
                    'location_id': po.location_id,
                    'vendor_id':   po.vendor_id,
                }).fetchone()

                if template:
                    # Find which section this product belongs to
                    section_row = conn.execute(text("""
                        SELECT s.name, s.sort_order
                        FROM comm_order_template_items i
                        JOIN comm_order_template_sections s ON i.section_id = s.id
                        WHERE s.template_id = :template_id
                        AND i.product_id    = :product_id
                        LIMIT 1
                    """), {
                        'template_id': template.id,
                        'product_id':  product_id,
                    }).fetchone()

                    section_name = section_row.name if section_row else 'Other'
                    section_sort = section_row.sort_order if section_row else 999

                    # Find or create the comm_order_section on this PO
                    existing_section = conn.execute(text("""
                        SELECT id FROM comm_order_sections
                        WHERE purchase_order_id = :po_id AND name = :name
                    """), {'po_id': po_id, 'name': section_name}).fetchone()

                    if existing_section:
                        comm_section_id = existing_section.id
                    else:
                        comm_section_id = conn.execute(text("""
                            INSERT INTO comm_order_sections (purchase_order_id, name, sort_order)
                            VALUES (:po_id, :name, :sort_order)
                            RETURNING id
                        """), {
                            'po_id':      po_id,
                            'name':       section_name,
                            'sort_order': section_sort,
                        }).fetchone().id

            # Use provided unit_id or fall back to vendor item's order unit
            resolved_unit_id = unit_id or vendor_item.order_unit_id

            # Calculate base_quantity
            base_quantity = None
            base_unit_id  = vendor_item.base_unit_id
            if resolved_unit_id and base_unit_id and float(quantity) > 0:
                if resolved_unit_id == base_unit_id:
                    base_quantity = float(quantity)
                else:
                    conv = conn.execute(text("""
                        SELECT conversion, from_unit_id, to_unit_id
                        FROM unit_conversions
                        WHERE (
                            (from_unit_id = :unit_id AND to_unit_id = :base_unit_id)
                            OR
                            (from_unit_id = :base_unit_id AND to_unit_id = :unit_id)
                        )
                        AND (product_id = :product_id OR product_id IS NULL)
                        ORDER BY product_id NULLS LAST,
                                 CASE WHEN from_unit_id = :unit_id THEN 0 ELSE 1 END
                        LIMIT 1
                    """), {
                        'unit_id':      resolved_unit_id,
                        'base_unit_id': base_unit_id,
                        'product_id':   product_id,
                    }).fetchone()
                    if conv:
                        if conv.from_unit_id == resolved_unit_id:
                            base_quantity = float(quantity) * float(conv.conversion)
                        else:
                            base_quantity = float(quantity) / float(conv.conversion)

            # Insert item
            result = conn.execute(text("""
                INSERT INTO purchase_order_items (
                    purchase_order_id, product_id, vendor_item_id,
                    vendor_code, product_name, order_unit_id,
                    order_quantity, original_quantity,
                    base_quantity, base_unit_id,
                    comm_section_id,
                    edited_by, edited_at
                ) VALUES (
                    :po_id, :product_id, :vendor_item_id,
                    :vendor_code, :product_name, :order_unit_id,
                    :order_quantity, :order_quantity,
                    :base_quantity, :base_unit_id,
                    :comm_section_id,
                    :edited_by, NOW()
                )
                ON CONFLICT (purchase_order_id, product_id) DO UPDATE SET
                    order_quantity   = EXCLUDED.order_quantity,
                    original_quantity = EXCLUDED.original_quantity,
                    order_unit_id    = EXCLUDED.order_unit_id,
                    base_quantity    = EXCLUDED.base_quantity,
                    base_unit_id     = EXCLUDED.base_unit_id,
                    comm_section_id  = EXCLUDED.comm_section_id,
                    edited_by        = EXCLUDED.edited_by,
                    edited_at        = NOW(),
                    is_short         = FALSE,
                    picked           = FALSE,
                    picked_by        = NULL,
                    picked_at        = NULL
                RETURNING id
            """), {
                'po_id':           po_id,
                'product_id':      product_id,
                'vendor_item_id':  vendor_item.vendor_item_id,
                'vendor_code':     vendor_item.vendor_code,
                'product_name':    vendor_item.product_name,
                'order_unit_id':   resolved_unit_id,
                'order_quantity':  float(quantity),
                'base_quantity':   base_quantity,
                'base_unit_id':    base_unit_id,
                'comm_section_id': comm_section_id,
                'edited_by':       g.user.get('email'),
            })
            item_id = result.fetchone().id
            if po.is_commissary and po.status in ('picking', 'picked'):
                # A new line in a section that was complete: it needs picking again
                ensure_sections(conn, po_id)
                conn.execute(text("""
                    UPDATE comm_order_sections SET completed_by = NULL, completed_at = NULL
                    WHERE id = (SELECT comm_section_id FROM purchase_order_items WHERE id = :item)
                """), {'item': item_id})
                set_order_pick_status(conn, po_id)
        return jsonify({'id': item_id}), 201
    except Exception as e:
        logger.error(f'add_order_item: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-order-items/<int:item_id>', methods=['PUT'])
@comm_item_edit_required  # allows admin, gm, comm_gm, commissary — plus store checked inside
def update_order_item(item_id):
    """
    Update a line item. Permission depends on order status:
    - open: store/gm/admin can edit qty
    - accepted: comm/comm_gm/admin can edit qty, short, picked
    - admin: always
    """
    data    = request.get_json(force=True)
    new_qty = data.get('order_quantity')
    roles   = g.user.get('roles', [])
    is_admin    = 'admin' in roles
    is_comm_only = _has_role(COMMISSARY) and not _has_role(ADMIN, GM, COMM_GM)

    try:
        with get_engine().begin() as conn:
            # Get item + order status for permission check
            current = conn.execute(text("""
                SELECT poi.order_quantity, poi.order_unit_id, poi.base_unit_id,
                       poi.product_id, poi.purchase_order_id, poi.comm_section_id,
                       po.status, po.is_commissary, po.location_id
                FROM purchase_order_items poi
                JOIN purchase_orders po ON poi.purchase_order_id = po.id
                WHERE poi.id = :id
            """), {'id': item_id}).fetchone()

            if not current:
                return jsonify({'error': 'Item not found'}), 404

            # Status-based permission check
            if not is_admin:
                status = current.status
                if status in ('picking', 'picked') or (status == 'accepted' and current.is_commissary):
                    return jsonify({'error': 'Pick this order on its pick screen (claim the section first)'}), 403
                if status == 'open':
                    # Store/GM can edit when open, their own location's orders only
                    if not own_store_location(current.location_id, conn):
                        return jsonify({'error': 'Only the store that placed this order can change it'}), 403
                elif status == 'accepted':
                    # Comm/comm_gm can edit when accepted
                    if not any(r in roles for r in ['commissary', 'commissary_gm', 'admin']):
                        return jsonify({'error': 'Not authorized'}), 403
                else:
                    return jsonify({'error': 'Order is locked'}), 403

            # New quantity -> new base quantity. Base unit from products (not the
            # row), today's conversion. No conversion = refuse, never guess.
            new_base_qty, new_base_unit = None, None
            if new_qty is not None:
                try:
                    new_qty = float(new_qty)
                except (TypeError, ValueError):
                    return jsonify({'error': 'Quantity must be a number'}), 400
                if new_qty < 0:
                    return jsonify({'error': 'Quantity cannot be negative'}), 400
                base_units = load_base_units(conn, [current.product_id])
                new_base_unit = base_units.get(current.product_id)
                conv_map = load_conversion_map(conn, [current.product_id],
                                               {current.order_unit_id}, {new_base_unit})
                f = base_factor(conv_map, current.order_unit_id, new_base_unit, current.product_id)
                if f is None:
                    return jsonify({'error': "This line's unit has no conversion to the product's "
                                             "base unit. Add the conversion on the product first."}), 400
                new_base_qty = round(new_qty * f, 4)

            conn.execute(text("""
                UPDATE purchase_order_items SET
                    order_quantity  = COALESCE(:order_quantity, order_quantity),
                    base_quantity   = CASE WHEN :new_base_qty IS NOT NULL
                                          THEN :new_base_qty ELSE base_quantity END,
                    base_unit_id    = CASE WHEN :new_base_qty IS NOT NULL
                                          THEN :new_base_unit ELSE base_unit_id END,
                    is_short        = COALESCE(:is_short, is_short),
                    picked          = COALESCE(:picked, picked),
                    notes           = CASE WHEN :comm_only THEN notes
                                          ELSE COALESCE(:notes, notes) END,
                    vendor_code     = CASE WHEN :comm_only THEN vendor_code
                                          ELSE COALESCE(:vendor_code, vendor_code) END,
                    edited_by       = CASE
                                         WHEN :order_quantity IS NOT NULL
                                          AND :order_quantity != order_quantity
                                         THEN :edited_by ELSE edited_by END,
                    edited_at       = CASE
                                         WHEN :order_quantity IS NOT NULL
                                          AND :order_quantity != order_quantity
                                         THEN NOW() ELSE edited_at END
                WHERE id = :id
            """), {
                'id':             item_id,
                'order_quantity': float(new_qty) if new_qty is not None else None,
                'new_base_qty':   new_base_qty,
                'new_base_unit':  new_base_unit,
                'is_short':       data.get('is_short'),
                'picked':         data.get('picked'),
                'notes':          data.get('notes'),
                'vendor_code':    data.get('vendor_code'),
                'edited_by':      g.user.get('email'),
                'comm_only':      is_comm_only,
            })

            # Admin changing the amount of a commissary order's line while it is
            # being picked = changing what the store asked for (Dec 16): the
            # line's pick is cleared (mark, short, area records, so stock
            # estimates come right), and with an amount > 0 its section is
            # reopened, so it is picked again (and stock-checked). 0 = the line
            # drops off the pick list like any 0 line. Shipped orders: unchanged.
            if (is_admin and current.is_commissary and new_qty is not None
                    and current.status in ('accepted', 'picking', 'picked')
                    and float(new_qty) != float(current.order_quantity or 0)):
                conn.execute(text("""
                    UPDATE purchase_order_items
                    SET original_quantity = NULL, picked_at = NULL, picked_by = NULL,
                        picked = FALSE, is_short = FALSE
                    WHERE id = :id
                """), {'id': item_id})
                conn.execute(text("DELETE FROM purchase_order_item_picks WHERE purchase_order_item_id = :id"),
                             {'id': item_id})
                if current.status in ('picking', 'picked'):
                    if float(new_qty) > 0:
                        ensure_sections(conn, current.purchase_order_id)
                        conn.execute(text("""
                            UPDATE comm_order_sections SET completed_by = NULL, completed_at = NULL
                            WHERE id = (SELECT comm_section_id FROM purchase_order_items WHERE id = :id)
                        """), {'id': item_id})
                    set_order_pick_status(conn, current.purchase_order_id)
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'update_order_item: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-order-items/<int:item_id>/receive', methods=['PUT'])
@store_required
def receive_order_item(item_id):
    """
    Change what arrived on one line. Every line counts as received in full unless changed.
    Body: { received_quantity: number | null, received_note }
      null            all of it (clears any change)
      0               nothing kept (returned / not delivered; usage counts 0)
      other           the amount that arrived, in the line's order unit
    Old body still accepted: { received_status: 'received' | 'returned' | null }.
    Who: store staff of that store (PIN on a shared login), while the order can be
    received (receiving.receivable); received (fulfilled) orders: admin only (correction).
    A commissary order still 'shipped' (not yet delivered): only commissary staff (the
    driver, PIN on the store's device) or an admin's own login.
    """
    data = request.get_json(force=True) or {}
    note = (data.get('received_note') or '').strip() or None
    if 'received_quantity' in data:
        qty = data.get('received_quantity')
        if qty is not None:
            try:
                qty = float(qty)
            except (TypeError, ValueError):
                return jsonify({'error': 'Received amount must be a number'}), 400
            if qty < 0:
                return jsonify({'error': 'Received amount cannot be negative'}), 400
    else:
        legacy = data.get('received_status')
        if legacy not in ('received', 'returned', None):
            return jsonify({'error': 'Invalid received_status'}), 400
        qty = 0.0 if legacy == 'returned' else None

    finalize_now()
    try:
        with get_engine().begin() as conn:
            po = order_for_receiving(conn, item_id=item_id, lock=True)
            line = conn.execute(text("""
                SELECT order_quantity, base_quantity FROM purchase_order_items WHERE id = :id
            """), {'id': item_id}).fetchone()
            if not po or not line:
                return jsonify({'error': 'Item not found'}), 404
            if not own_store_location(po['location_id'], conn):
                return jsonify({'error': 'Only the store receiving this order can mark it'}), 403
            if po['status'] == 'fulfilled':
                if not _has_role(ADMIN):
                    return jsonify({'error': 'This order is received; only an admin can change what was received'}), 403
            else:
                ok, why = receivable(po, conn)
                if not ok:
                    return jsonify({'error': why}), 400

            if po['is_commissary'] and po['status'] == 'shipped':
                # On its way: only the commissary driver may change lines (store staff
                # see them; they can change things once it is delivered)
                signer = signer_for(conn, _get_user_location(conn) or po['location_id'])
                if not signer.get('commissary_staff') and not (_has_role(ADMIN) and not signer.get('employee_guid')):
                    return jsonify({'error': 'This order is on its way. Lines can be changed once it is '
                                             'marked delivered (until then only the commissary driver can change them).',
                                    'code': 'not_delivered'}), 403
            else:
                signer, refused = store_signer(conn, _get_user_location(conn) or po['location_id'])
                if refused:
                    return refused

            sent = float(line.order_quantity or 0)
            if qty is None or (qty == sent and qty > 0):
                # all of it: unmarked while open (counts as received), marked once received
                status, rq, rbase = ('received' if po['status'] == 'fulfilled' else None), None, None
            elif qty == 0:
                status, rq, rbase = 'returned', 0, 0
            else:
                if line.base_quantity is None or not sent:
                    return jsonify({'error': "This line's unit has no conversion to the base unit, so a "
                                             'partial amount cannot be counted. Mark it all or nothing.'}), 400
                status, rq = 'received', qty
                rbase = float(line.base_quantity) * qty / sent

            changed = status is not None or rq is not None or note is not None
            conn.execute(text("""
                UPDATE purchase_order_items SET
                    received_status        = :status,
                    received_quantity      = :rq,
                    received_base_quantity = :rbase,
                    received_note          = :note,
                    received_by            = CASE WHEN :changed THEN :by    ELSE NULL END,
                    received_at            = CASE WHEN :changed THEN NOW()  ELSE NULL END
                WHERE id = :id
            """), {'id': item_id, 'status': status, 'rq': rq, 'rbase': rbase, 'note': note,
                   'changed': changed, 'by': signer['name']})
            record_signoff(conn, signer, 'purchase_order.receive_line', 'purchase_order', po['id'],
                           po['location_id'], line_id=item_id,
                           note='all' if (rq is None and status != 'returned') else f'received {rq}')
        return jsonify({'status': 'ok', 'received_status': status, 'received_quantity': rq})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'receive_order_item: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>/accept', methods=['POST'])
@comm_required
def accept_order(po_id):
    """
    Accept order — any commissary worker (signed in by PIN on the shared login) or an
    admin locks it for picking (the store can no longer change it). Dec 21: was
    commissary GM only; a commissary login that isn't GM may accept commissary orders. Signed (signing_plan.md Part B, Dec 18): on a shared login
    the person signed in by PIN (nobody -> 428, the sign-in box opens); a personal
    login signs as itself. accepted_at / accepted_by are recorded (they were not before).
    """
    try:
        with get_engine().begin() as conn:
            po = conn.execute(text(
                "SELECT status, location_id, is_commissary FROM purchase_orders WHERE id = :id FOR UPDATE"
            ), {'id': po_id}).fetchone()
            if not po:
                return jsonify({'error': 'Order not found'}), 404
            if po.status != 'open':
                return jsonify({'error': f'Cannot accept order in {po.status} status'}), 400
            if not po.is_commissary and not _has_role(ADMIN, COMM_GM):
                return jsonify({'error': 'Only commissary orders are accepted here'}), 403
            signer = signer_for(conn, _get_user_location(conn) or po.location_id)
            conn.execute(text("""
                UPDATE purchase_orders SET
                    status      = 'accepted',
                    accepted_at = NOW(),
                    accepted_by = :by,
                    updated_at  = NOW()
                WHERE id = :id
            """), {'id': po_id, 'by': signer['name']})
            if po.is_commissary:
                ensure_sections(conn, po_id)
            record_signoff(conn, signer, 'purchase_order.accept', 'purchase_order', po_id, po.location_id)
        return jsonify({'status': 'ok', 'accepted_by': signer['name']})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'accept_order: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>/ship', methods=['POST'])
@comm_item_edit_required
def ship_order(po_id):
    """
    Mark the order shipped.
    Commissary orders: once picked, by commissary staff (pickers also drive),
    signed by whoever is signed in by PIN (their name goes in shipped_by). An
    admin may also ship an accepted or picking order (override).
    Other orders: accepted -> shipped, commissary GM or admin, as before.
    """
    try:
        with get_engine().begin() as conn:
            po = conn.execute(text(
                "SELECT status, is_commissary FROM purchase_orders WHERE id = :id FOR UPDATE"
            ), {'id': po_id}).fetchone()
            if not po:
                return jsonify({'error': 'Order not found'}), 404
            if po.is_commissary:
                if not _has_role(ADMIN, COMM_GM, COMMISSARY):
                    return jsonify({'error': 'Commissary access required'}), 403
                allowed = ('accepted', 'picking', 'picked') if _has_role(ADMIN) else ('picked',)
                if po.status not in allowed:
                    msg = ('Finish picking first: every section must be complete'
                           if po.status in ('accepted', 'picking') else f'Cannot ship order in {po.status} status')
                    return jsonify({'error': msg}), 400
                signer = signer_for(conn, _get_user_location(conn))
                by = signer['name']
            else:
                if not _has_role(ADMIN, COMM_GM):
                    return jsonify({'error': 'Commissary manager access required'}), 403
                if po.status != 'accepted':
                    return jsonify({'error': f'Cannot ship order in {po.status} status'}), 400
                signer, by = None, g.user.get('email')

            conn.execute(text("""
                UPDATE purchase_orders SET
                    status     = 'shipped',
                    shipped_at = NOW(),
                    shipped_by = :by,
                    updated_at = NOW()
                WHERE id = :id
            """), {'id': po_id, 'by': by})
            if po.is_commissary:
                release_all_claims(conn, po_id)
                record_signoff(conn, signer, 'purchase_order.ship', 'purchase_order', po_id,
                               _get_user_location(conn), note=f'from {po.status}')
        return jsonify({'status': 'ok', 'shipped_by': by})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'ship_order: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/ship', methods=['POST'])
@comm_item_edit_required
def ship_orders():
    """
    Ship several picked commissary orders at once (one truck), body {ids: [...]}.
    Signed once by whoever is signed in by PIN (nobody on a shared login -> 428);
    each order gets shipped_by = that name and its own purchase_order.ship sign-off
    (note "truck of N"). Only orders that are picked commissary orders ship; any
    other order in the list (shipped meanwhile, not finished, not a commissary
    order) is left as it is and listed under "skipped" with the reason. One truck =
    one commissary: orders to two commissary vendors are refused (400).
    Nothing ships when none of them can (400).
    """
    if not _has_role(ADMIN, COMM_GM, COMMISSARY):
        return jsonify({'error': 'Commissary access required'}), 403
    body = request.get_json(silent=True) or {}
    try:
        ids = sorted({int(i) for i in (body.get('ids') or [])})
    except (TypeError, ValueError):
        return jsonify({'error': 'ids must be order numbers'}), 400
    if not ids:
        return jsonify({'error': 'Pick at least one order'}), 400
    if len(ids) > 100:
        return jsonify({'error': 'At most 100 orders at once'}), 400
    try:
        with get_engine().begin() as conn:
            rows = conn.execute(text("""
                SELECT id, status, is_commissary, vendor_id FROM purchase_orders
                WHERE id = ANY(:ids) ORDER BY id FOR UPDATE
            """), {'ids': ids}).fetchall()
            found = {r.id: r for r in rows}
            ship_ids, skipped = [], []
            for i in ids:
                r = found.get(i)
                if not r:
                    skipped.append({'id': i, 'reason': 'not found'})
                elif not r.is_commissary:
                    skipped.append({'id': i, 'reason': 'not a commissary order'})
                elif r.status != 'picked':
                    skipped.append({'id': i, 'reason': 'already shipped' if r.status in ('shipped', 'delivered', 'fulfilled')
                                    else f'{r.status}, not picked'})
                else:
                    ship_ids.append(i)
            if not ship_ids:
                return jsonify({'error': 'None of these orders can ship (they must be picked)', 'skipped': skipped}), 400
            if len({found[i].vendor_id for i in ship_ids}) > 1:
                return jsonify({'error': 'These orders are from more than one commissary. Ship one commissary\'s '
                                         'orders at a time.'}), 400

            signer = signer_for(conn, _get_user_location(conn))
            conn.execute(text("""
                UPDATE purchase_orders SET
                    status     = 'shipped',
                    shipped_at = NOW(),
                    shipped_by = :by,
                    updated_at = NOW()
                WHERE id = ANY(:ids)
            """), {'ids': ship_ids, 'by': signer['name']})
            here = _get_user_location(conn)
            for i in ship_ids:
                release_all_claims(conn, i)
                record_signoff(conn, signer, 'purchase_order.ship', 'purchase_order', i, here,
                               note=f'from picked, truck of {len(ship_ids)}')
        return jsonify({'status': 'ok', 'shipped': ship_ids, 'skipped': skipped, 'shipped_by': signer['name']})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'ship_orders: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>/deliver', methods=['POST'])
@store_required
def deliver_order(po_id):
    """
    Commissary order dropped off at the store: shipped -> delivered.
    Signed by a commissary employee signed in by PIN on the store's device (an
    admin's own login may do it too). Every line that was sent must be checked
    off first (PUT /purchase-order-items/<id>/drop, receiving_routes.py). delivered_at = now (the day usage counts it);
    receive_by = the store's cutoff today, or the end of the day. The driver's
    PIN session ends here, so nobody at the store works under the driver's name.
    """
    try:
        with get_engine().begin() as conn:
            po = conn.execute(text("""
                SELECT status, is_commissary, location_id FROM purchase_orders WHERE id = :id FOR UPDATE
            """), {'id': po_id}).fetchone()
            if not po:
                return jsonify({'error': 'Order not found'}), 404
            if not po.is_commissary:
                return jsonify({'error': 'Only commissary orders are marked delivered'}), 400
            if po.status != 'shipped':
                return jsonify({'error': f'Only a shipped order can be marked delivered (this one is {po.status})'}), 400
            if not own_store_location(po.location_id, conn):
                return jsonify({'error': "Mark it delivered on the receiving store's device"}), 403

            signer = signer_for(conn, _get_user_location(conn) or po.location_id)
            admin_own_login = _has_role(ADMIN) and not signer.get('employee_guid')
            if not signer.get('commissary_staff') and not admin_own_login:
                return jsonify({'error': 'Only commissary staff can mark an order delivered. '
                                         'Sign in with your name under "Commissary staff".',
                                'code': 'commissary_staff_required'}), 403

            # The driver checks off every line that was sent first (an admin's own login may skip it)
            unchecked = conn.execute(text("""
                SELECT COUNT(*) FROM purchase_order_items
                WHERE purchase_order_id = :id AND COALESCE(order_quantity, 0) > 0 AND dropped_at IS NULL
            """), {'id': po_id}).scalar()
            if unchecked and not admin_own_login:
                return jsonify({'error': f'Check off every line first ({unchecked} left).',
                                'code': 'lines_unchecked', 'unchecked': unchecked}), 400

            receive_by = receive_by_for(conn, po.location_id)
            conn.execute(text("""
                UPDATE purchase_orders SET
                    status       = 'delivered',
                    delivered_at = NOW(),
                    delivered_by = :by,
                    receive_by   = :rb,
                    updated_at   = NOW()
                WHERE id = :id
            """), {'id': po_id, 'by': signer['name'], 'rb': receive_by})
            record_signoff(conn, signer, 'purchase_order.deliver', 'purchase_order', po_id, po.location_id)

            token = request.headers.get(SESSION_HEADER)
            signed_out = bool(token and signer.get('employee_guid'))
            if signed_out:
                conn.execute(text("""
                    UPDATE operator_sessions SET ended_at = NOW(), end_reason = 'delivered'
                    WHERE token_hash = :h AND ended_at IS NULL
                """), {'h': hash_token(token)})
        return jsonify({'status': 'ok', 'delivered_by': signer['name'], 'receive_by': receive_by,
                        'signed_out': signed_out})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'deliver_order: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>/fulfill', methods=['POST'])
@store_required
def fulfill_order(po_id):
    """
    "Receive": the store confirms what arrived (store staff, PIN on a shared login).
    Every line not changed counts as received in full. Allowed while the order can
    be received (receiving.receivable): commissary orders delivered (or still
    shipped if the drop-off was never marked), outside-vendor orders from their
    delivery day. delivered_at (the arrival usage counts) keeps the drop-off time;
    with no drop-off (outside vendor, driver never tapped) it becomes now, with no driver.
    Returns 'missing_base': lines kept without a base quantity (their unit
    has no conversion), which usage cannot count until fixed.
    """
    data = request.get_json(force=True, silent=True) or {}
    note = data.get('notes')
    finalize_now()
    try:
        with get_engine().begin() as conn:
            po = order_for_receiving(conn, po_id=po_id, lock=True)
            if not po:
                return jsonify({'error': 'Order not found'}), 404
            if not own_store_location(po['location_id'], conn):
                return jsonify({'error': 'Only the store receiving this order can receive it'}), 403
            if po['status'] == 'fulfilled':
                return jsonify({'error': 'This order is already received'}), 400
            ok, why = receivable(po, conn)
            if not ok:
                return jsonify({'error': why}), 400

            signer, refused = store_signer(conn, _get_user_location(conn) or po['location_id'])
            if refused:
                return refused

            marked = len(conn.execute(text("""
                UPDATE purchase_order_items SET
                    received_status = 'received',
                    received_by     = :by,
                    received_at     = NOW()
                WHERE purchase_order_id = :id AND received_status IS NULL
                RETURNING id
            """), {'id': po_id, 'by': signer['name']}).fetchall())

            conn.execute(text("""
                UPDATE purchase_orders SET
                    status       = 'fulfilled',
                    fulfilled_at = NOW(),
                    fulfilled_by = :by,
                    delivered_at = COALESCE(delivered_at, NOW()),   -- arrival when nobody dropped it off
                    notes        = COALESCE(:notes, notes),
                    updated_at   = NOW()
                WHERE id = :id
            """), {'id': po_id, 'by': signer['name'], 'notes': note})
            record_signoff(conn, signer, 'purchase_order.receive', 'purchase_order', po_id, po['location_id'],
                           note=f"from {po['status']}; {marked} line(s) as sent")

            missing = conn.execute(text("""
                SELECT product_name FROM purchase_order_items
                WHERE purchase_order_id = :id AND received_status = 'received'
                  AND COALESCE(received_base_quantity, base_quantity) IS NULL
                ORDER BY product_name
            """), {'id': po_id}).fetchall()
        return jsonify({'status': 'ok', 'marked_received': marked, 'received_by': signer['name'],
                        'missing_base': [r.product_name for r in missing]})
    except OperatorRequired:
        return operator_required_response()
    except Exception as e:
        logger.error(f'fulfill_order: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-order-items/<int:item_id>', methods=['DELETE'])
@admin_required
def delete_order_item(item_id):
    """Remove a line item from an order."""
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                DELETE FROM purchase_order_items WHERE id = :id
            """), {'id': item_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'delete_order_item: {e}')
        return jsonify({'error': str(e)}), 500
