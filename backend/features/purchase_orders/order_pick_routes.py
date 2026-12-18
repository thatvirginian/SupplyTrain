# =============================================================================
# backend/features/purchase_orders/order_pick_routes.py
# =============================================================================
# Picking a commissary order: several pickers at once, one section each.
#
#   accepted -> picking   the first section is claimed
#   picking  -> picked    the last section is completed
#   picked   -> shipped   POST /purchase-orders/<id>/ship (purchase_order_routes.py)
#
# A picker CLAIMS a section of the order (comm_order_sections, the order's own
# copy of its commissary template's sections; lines with none go in "Other").
# Only the holder marks its lines. SAVE releases it (marks kept) for anyone to
# finish; COMPLETE needs every line marked, records who and when, and releases
# it. The server checks only when someone acts: the first claim wins, the next
# one is told who has it. Nothing is pushed to devices; screens reload on open,
# after an action, or on Refresh.
#
# A claim with no pick for CLAIM_IDLE_MINUTES (the PIN session's idle time) is
# free again; its marks stay. Only an admin can release someone else's claim or
# reopen a completed section (Dec 15: kept from commissary GMs until the
# commissary's permissions are settled; the shared tablet login has commissary_gm).
#
# Who: the person signed in by PIN on this device (core/operators.signer_for);
# a personal login signs as its email. The login decides what is allowed.
#
# Marking a line: the amount actually picked goes in order_quantity (what the
# store and its receiving see), the store's amount stays in original_quantity,
# is_short = picked less than asked. Clearing a mark puts the asked amount back.
#
# Storage areas (Dec 15): when the order's commissary vendor is linked to its
# commissary location (vendors.commissary_location_id), each line comes FROM an
# area of that commissary: the store's assignment's pick_area_id, else Main. The
# picker can change it or split the line across areas; where it came from is kept
# in purchase_order_item_picks (one row per area, line unit + base). Not linked:
# no areas, picking works as before.
# Each line also shows the ESTIMATED stock per area (storage_areas.estimate_stock:
# last count + made since − picked since, without this order's own picks). Shown
# A pick may not take a SITE area below zero (Dec 15): when a line's amount from a
# site is more than its estimate, the mark is refused (409, code 'area_short')
# with a suggested split: what the site has, the rest from Main (all from Main
# when the site has none). The pick screen offers that split. Main is never
# stopped (so ordering works before Main has a full count); a site with no
# count yet, or a unit with no conversion, is not stopped either (nothing to
# check against).
#
# Lines the store asked NONE of (asked = original_quantity, else order_quantity,
# is 0) AND with nothing on the order now are not picked (Dec 15): they can't be
# marked, Complete doesn't wait on them, they aren't counted, and a section with
# only such lines doesn't count toward the order being picked. Extra for a store
# goes on a separate order. A line asked 0 that has an amount on it (set before
# this rule, or by an old edit) IS on the list, with that amount as the target.
#
# Endpoints in this file:
#   GET   /api/purchase-orders/<po_id>/pick                       get_pick_view
#   POST  /api/purchase-orders/<po_id>/sections/<sid>/claim       claim_section
#   POST  /api/purchase-orders/<po_id>/sections/<sid>/release     release_section   (holder = Save; admin = force)
#   POST  /api/purchase-orders/<po_id>/sections/<sid>/complete    complete_section
#   POST  /api/purchase-orders/<po_id>/sections/<sid>/reopen      reopen_section    (admin)
#   PUT   /api/purchase-order-items/<item_id>/pick                pick_item         {picked_quantity | null}
# =============================================================================

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text
import logging
import math

from core.auth import ADMIN, _has_role, comm_required, _get_user_location
from core.database import get_engine
from features.purchase_orders.order_names import order_name_sql
from core.operators import (
    IDLE_MINUTES, signer_for, record_signoff, OperatorRequired, operator_required_response,
)
from core.units import load_base_units, load_conversion_map, base_factor
from features.commissary.storage_areas import list_areas, estimate_stock

logger = logging.getLogger(__name__)

bp = Blueprint('order_pick_routes', __name__, url_prefix='/api')

CLAIM_IDLE_MINUTES = IDLE_MINUTES
# A line the store actually asked for (alias i = purchase_order_items)
# A line that is on the list: the store asked for some, or something is on the
# order now (e.g. added to a line the store asked none of). Hidden otherwise.
ASKED = "(COALESCE(i.original_quantity, i.order_quantity, 0) > 0 OR COALESCE(i.order_quantity, 0) > 0)"
PICK_STATUSES      = ('accepted', 'picking', 'picked')


def template_sort_join(alias):
    """
    LEFT JOIN giving `tpl.tpl_sort`: the line's place in the store's commissary
    template (comm_order_templates for the order's location + vendor), so lines
    are listed in the template's order (Dec 16). Read live: reordering the
    template reorders open orders too. Lines not on the template: tpl_sort NULL
    (order them after, by name). `alias` = the purchase_order_items alias.
    """
    return f"""
        LEFT JOIN LATERAL (
            SELECT ts.sort_order * 100000 + ti.sort_order AS tpl_sort
            FROM purchase_orders tpo
            JOIN comm_order_templates t           ON t.location_id = tpo.location_id
                                                 AND t.vendor_id = tpo.vendor_id
            JOIN comm_order_template_sections ts  ON ts.template_id = t.id
            JOIN comm_order_template_items ti     ON ti.section_id = ts.id
                                                 AND ti.product_id = {alias}.product_id
            WHERE tpo.id = {alias}.purchase_order_id
            ORDER BY ts.sort_order, ti.sort_order
            LIMIT 1
        ) tpl ON TRUE"""


class PickError(Exception):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra  = extra


def _err(e):
    return jsonify({'error': str(e), **e.extra}), e.status


def _is_manager():
    """Who may release someone else's section or reopen a completed one: admins only for now."""
    return _has_role(ADMIN)


# ── who ───────────────────────────────────────────────────────────────────────

def _signer(conn):
    """The person doing it, and the key that owns a claim (employee guid, else email)."""
    s = signer_for(conn, _get_user_location(conn))
    key = s['employee_guid'] or (s['login_email'] or s['name'] or '').strip().lower()
    return s, key


# ── order and sections ───────────────────────────────────────────────────────

def _load_order(conn, po_id, lock=False):
    po = conn.execute(text(f"""
        SELECT id, location_id, status, is_commissary, vendor_id
        FROM purchase_orders WHERE id = :id {'FOR UPDATE' if lock else ''}
    """), {'id': po_id}).mappings().fetchone()
    if not po:
        raise PickError('Order not found', 404)
    if not po['is_commissary']:
        raise PickError('Only commissary orders are picked here')
    return po


def _pick_areas(conn, po):
    """The storage areas this order can be picked from ([] when its vendor isn't linked)."""
    loc = conn.execute(text("""
        SELECT commissary_location_id FROM vendors WHERE id = :v AND is_commissary
    """), {'v': po['vendor_id']}).scalar()
    if not loc:
        return None, []
    return loc, list_areas(conn, loc)


def _default_areas(conn, po, areas):
    """{product_id: area id} from the store's assignments; other products: Main."""
    ids = {a['id'] for a in areas}
    main = next((a['id'] for a in areas if a['kind'] == 'main'), areas[0]['id'] if areas else None)
    rows = conn.execute(text("""
        SELECT i.product_id, lvi.pick_area_id
        FROM purchase_order_items i
        JOIN location_vendor_items lvi ON lvi.location_id = :loc AND lvi.product_id = i.product_id
        WHERE i.purchase_order_id = :po AND lvi.pick_area_id IS NOT NULL
    """), {'loc': po['location_id'], 'po': po['id']}).fetchall()
    chosen = {r[0]: r[1] for r in rows if r[1] in ids}
    return chosen, main


def _stock_for_lines(conn, comm_loc, po_id, items, areas):
    """
    {item id: {area id: {'quantity': estimate in the line's unit | None,
                         'counted': bool, 'count_date': str | None}}}
    Estimated on hand per area (storage_areas.estimate_stock), WITHOUT this
    order's own picks: what was there for this order. quantity None when the
    area has no count yet or a unit has no conversion (never guessed).
    """
    est = estimate_stock(conn, comm_loc, [i['product_id'] for i in items], exclude_po_id=po_id)
    if not est:
        return {}
    pids = list({i['product_id'] for i in items})
    base_units = load_base_units(conn, pids)
    conv = load_conversion_map(conn, pids, {i['order_unit_id'] for i in items} - {None},
                               set(base_units.values()) - {None})
    out = {}
    for i in items:
        f = base_factor(conv, i['order_unit_id'], base_units.get(i['product_id']), i['product_id'])
        per = {}
        for a in areas:
            e = est.get((a['id'], i['product_id']))
            if not e:
                continue
            q = e['base'] / f if (e['base'] is not None and f) else None
            per[a['id']] = {'quantity': None if q is None else round(q, 2),
                            'counted': e['counted'], 'count_date': e['count_date'],
                            'counted_at': e.get('counted_at')}
        out[i['id']] = per
    return out


def _check_site_stock(conn, comm_loc, areas, item, f, splits):
    """
    Refuse a pick that would take a site area below zero (Main is never
    stopped). Available = the site's estimate without this line's own earlier
    pick, in the line's unit. Raises PickError 409 code 'area_short' with
    `suggestion` [{storage_area_id, quantity}]: from each short site what it
    has (none when 0), the rest from Main.
    """
    main = next((a for a in areas if a['kind'] == 'main'), None)
    sites = {a['id']: a for a in areas if a['kind'] != 'main'}
    wanted = [x for x in splits if x['storage_area_id'] in sites and x['quantity'] > 0]
    if not wanted or not f or not main:
        return
    pid = item['product_id']
    est = estimate_stock(conn, comm_loc, [pid], exclude_item_id=item['id'])
    short = []
    for x in wanted:
        e = est.get((x['storage_area_id'], pid))
        if not e or not e['counted'] or e['base'] is None:
            continue                         # no count yet: nothing to check against
        avail = max(0.0, math.floor(e['base'] / f * 100 + 1e-6) / 100)
        if x['quantity'] > avail + 1e-6:
            short.append((x, avail))
    if not short:
        return
    suggestion = {x['storage_area_id']: x['quantity'] for x in splits if x['quantity'] > 0}
    for x, avail in short:
        suggestion[x['storage_area_id']] = avail
        suggestion[main['id']] = round(suggestion.get(main['id'], 0) + x['quantity'] - avail, 4)
    names = ', '.join(f"{sites[x['storage_area_id']]['name']} has {avail:g}" for x, avail in short)
    raise PickError(f'Not enough stock: {names}', 409, code='area_short',
                    short=[{'storage_area_id': x['storage_area_id'],
                            'area_name': sites[x['storage_area_id']]['name'],
                            'wanted': x['quantity'], 'available': avail} for x, avail in short],
                    main_area_id=main['id'], main_area_name=main['name'],
                    suggestion=[{'storage_area_id': a, 'quantity': q} for a, q in suggestion.items() if q > 0])


def ensure_sections(conn, po_id):
    """Lines with no section go in an "Other" section, so every line can be claimed."""
    loose = conn.execute(text("""
        SELECT COUNT(*) FROM purchase_order_items
        WHERE purchase_order_id = :id AND comm_section_id IS NULL
    """), {'id': po_id}).scalar()
    if not loose:
        return
    other = conn.execute(text("""
        SELECT id FROM comm_order_sections
        WHERE purchase_order_id = :id AND LOWER(name) = 'other'
        ORDER BY id LIMIT 1
    """), {'id': po_id}).scalar()
    if not other:
        other = conn.execute(text("""
            INSERT INTO comm_order_sections (purchase_order_id, name, sort_order)
            VALUES (:id, 'Other',
                    COALESCE((SELECT MAX(sort_order) FROM comm_order_sections WHERE purchase_order_id = :id), 0) + 1)
            RETURNING id
        """), {'id': po_id}).scalar()
    conn.execute(text("""
        UPDATE purchase_order_items SET comm_section_id = :sid
        WHERE purchase_order_id = :id AND comm_section_id IS NULL
    """), {'id': po_id, 'sid': other})


def _load_section(conn, po_id, section_id):
    sec = conn.execute(text("""
        SELECT id, name, claimed_by, claimed_key, claimed_at, claim_seen_at,
               completed_by, completed_at,
               (claimed_key IS NOT NULL
                AND claim_seen_at >= NOW() - make_interval(mins => :idle)) AS held
        FROM comm_order_sections
        WHERE id = :sid AND purchase_order_id = :po
        FOR UPDATE
    """), {'sid': section_id, 'po': po_id, 'idle': CLAIM_IDLE_MINUTES}).mappings().fetchone()
    if not sec:
        raise PickError('Section not found', 404)
    return sec


def set_order_pick_status(conn, po_id):
    """picking <-> picked from the sections; never touches other statuses."""
    left = conn.execute(text("""
        SELECT COUNT(*) FROM comm_order_sections s
        WHERE s.purchase_order_id = :id AND s.completed_at IS NULL
          AND EXISTS (SELECT 1 FROM purchase_order_items i WHERE i.comm_section_id = s.id AND {ASKED})
    """.format(ASKED=ASKED)), {'id': po_id}).scalar()
    if left == 0:
        conn.execute(text("""
            UPDATE purchase_orders SET status = 'picked', picked_at = NOW(), updated_at = NOW()
            WHERE id = :id AND status = 'picking'
        """), {'id': po_id})
    else:
        conn.execute(text("""
            UPDATE purchase_orders SET status = 'picking', picked_at = NULL, updated_at = NOW()
            WHERE id = :id AND status = 'picked'
        """), {'id': po_id})


def clear_picking(conn, po_id):
    """An order sent back to open / accepted: claims and completions go (line marks stay)."""
    conn.execute(text("""
        UPDATE comm_order_sections SET
            claimed_by = NULL, claimed_key = NULL, claimed_at = NULL, claim_seen_at = NULL,
            completed_by = NULL, completed_at = NULL
        WHERE purchase_order_id = :id
    """), {'id': po_id})
    conn.execute(text("UPDATE purchase_orders SET picked_at = NULL WHERE id = :id"), {'id': po_id})


def release_all_claims(conn, po_id):
    conn.execute(text("""
        UPDATE comm_order_sections SET
            claimed_by = NULL, claimed_key = NULL, claimed_at = NULL, claim_seen_at = NULL
        WHERE purchase_order_id = :id
    """), {'id': po_id})


# ── the view ─────────────────────────────────────────────────────────────────

@bp.route('/purchase-orders/<int:po_id>/pick', methods=['GET'])
@comm_required
def get_pick_view(po_id):
    """
    The order for picking: its sections (free / held by someone / mine / complete,
    with names and times) and every line with its mark. `me` = the claim key of
    whoever is signed in here (null on a shared login with nobody signed in).
    """
    try:
        with get_engine().begin() as conn:
            po = _load_order(conn, po_id)
            if po['status'] in PICK_STATUSES:
                ensure_sections(conn, po_id)
            try:
                signer, me = _signer(conn)
            except OperatorRequired:
                signer, me = None, None

            order = conn.execute(text("""
                SELECT po.id, po.status, po.order_date, po.expected_date, po.order_type, po.reason,
                       po.picked_at, po.shipped_at, po.shipped_by, po.notes, po.reference, po.is_commissary,
                       """ + order_name_sql('po') + """ AS order_name,
                       v.name AS vendor_name, l.location_name
                FROM purchase_orders po
                JOIN vendors v ON v.id = po.vendor_id
                LEFT JOIN locations l ON l.store_guid::text = po.location_id
                WHERE po.id = :id
            """), {'id': po_id}).mappings().fetchone()

            sections = conn.execute(text("""
                SELECT s.id, s.name, s.sort_order,
                       s.claimed_by, s.claimed_key, s.claimed_at, s.claim_seen_at,
                       s.completed_by, s.completed_at,
                       (s.claimed_key IS NOT NULL
                        AND s.claim_seen_at >= NOW() - make_interval(mins => :idle)) AS held,
                       COUNT(i.id) FILTER (WHERE {ASKED})                      AS line_count,
                       COUNT(i.picked_at) FILTER (WHERE {ASKED})               AS picked_count,
                       COUNT(*) FILTER (WHERE i.is_short AND {ASKED})          AS short_count,
                       COUNT(*) FILTER (WHERE NOT ({ASKED}))                   AS zero_count
                FROM comm_order_sections s
                JOIN purchase_order_items i ON i.comm_section_id = s.id
                WHERE s.purchase_order_id = :id
                GROUP BY s.id
                ORDER BY s.sort_order, s.name
            """.format(ASKED=ASKED)), {'id': po_id, 'idle': CLAIM_IDLE_MINUTES}).mappings().all()

            items = conn.execute(text("""
                SELECT i.id, i.product_id, i.product_name, i.comm_section_id,
                       i.order_quantity, i.original_quantity, i.is_short,
                       i.picked_by, i.picked_at, i.notes,
                       i.order_unit_id, u.name AS order_unit
                FROM purchase_order_items i
                LEFT JOIN units u ON u.id = i.order_unit_id
                """ + template_sort_join('i') + """
                WHERE i.purchase_order_id = :id
                ORDER BY tpl.tpl_sort NULLS LAST, i.product_name
            """), {'id': po_id}).mappings().all()
            items = [dict(i) for i in items]

            # Storage areas: where each line comes from, and where it did
            comm_loc, areas = _pick_areas(conn, po)
            if areas:
                chosen, main = _default_areas(conn, po, areas)
                stock = _stock_for_lines(conn, comm_loc, po_id, items, areas)
                picks = {}
                for r in conn.execute(text("""
                    SELECT p.purchase_order_item_id, p.storage_area_id, sa.name AS area_name, p.quantity
                    FROM purchase_order_item_picks p
                    JOIN purchase_order_items i ON i.id = p.purchase_order_item_id
                    JOIN storage_areas sa ON sa.id = p.storage_area_id
                    WHERE i.purchase_order_id = :id
                    ORDER BY sa.kind = 'main' DESC, sa.sort_order, lower(sa.name)
                """), {'id': po_id}).mappings().all():
                    picks.setdefault(r['purchase_order_item_id'], []).append(
                        {'storage_area_id': r['storage_area_id'], 'area_name': r['area_name'],
                         'quantity': r['quantity']})
                for i in items:
                    i['default_area_id'] = chosen.get(i['product_id'], main)
                    i['picks'] = picks.get(i['id'], [])
                    i['stock'] = stock.get(i['id'], {})

        out_sections = []
        for s in sections:
            s = dict(s)
            if s['completed_at']:
                s['state'] = 'complete'
            elif s['held']:
                s['state'] = 'mine' if (me and s['claimed_key'] == me) else 'held'
            else:
                s['state'] = 'free'
            s.pop('claimed_key', None)
            out_sections.append(s)
        return jsonify({
            'order':      dict(order),
            'sections':   out_sections,
            'items':      items,
            'areas':      [{'id': a['id'], 'name': a['name'], 'kind': a['kind']} for a in areas],
            'signed_in':  signer['name'] if signer else None,
            'can_manage': _is_manager(),
            'claim_idle_minutes': CLAIM_IDLE_MINUTES,
        })
    except PickError as e:
        return _err(e)
    except Exception as e:
        logger.error(f'get_pick_view: {e}')
        return jsonify({'error': str(e)}), 500


# ── claim / save / complete / reopen ─────────────────────────────────────────

@bp.route('/purchase-orders/<int:po_id>/sections/<int:section_id>/claim', methods=['POST'])
@comm_required
def claim_section(po_id, section_id):
    try:
        with get_engine().begin() as conn:
            po = _load_order(conn, po_id, lock=True)
            if po['status'] not in ('accepted', 'picking'):
                raise PickError(f'This order is {po["status"]}; sections can be claimed once it is accepted'
                                if po['status'] == 'open' else f'This order is {po["status"]}')
            signer, me = _signer(conn)
            sec = _load_section(conn, po_id, section_id)
            if sec['completed_at']:
                raise PickError(f'{sec["name"]} is already complete (by {sec["completed_by"]})', 409)
            if sec['held'] and sec['claimed_key'] != me:
                raise PickError(f'{sec["claimed_by"]} has {sec["name"]}', 409, holder=sec['claimed_by'])
            conn.execute(text("""
                UPDATE comm_order_sections SET
                    claimed_by = :name, claimed_key = :key,
                    claimed_at = CASE WHEN claimed_key = :key AND claim_seen_at >= NOW() - make_interval(mins => :idle)
                                      THEN claimed_at ELSE NOW() END,
                    claim_seen_at = NOW()
                WHERE id = :sid
            """), {'name': signer['name'], 'key': me, 'sid': section_id, 'idle': CLAIM_IDLE_MINUTES})
            conn.execute(text("""
                UPDATE purchase_orders SET status = 'picking', updated_at = NOW()
                WHERE id = :id AND status = 'accepted'
            """), {'id': po_id})
            record_signoff(conn, signer, 'purchase_order.claim_section', 'purchase_order', po_id,
                           _get_user_location(conn), line_id=section_id, note=sec['name'])
        return jsonify({'status': 'ok', 'claimed_by': signer['name']})
    except OperatorRequired:
        return operator_required_response()
    except PickError as e:
        return _err(e)
    except Exception as e:
        logger.error(f'claim_section: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>/sections/<int:section_id>/release', methods=['POST'])
@comm_required
def release_section(po_id, section_id):
    """The holder's Save (marks kept, section free for anyone), or an admin freeing it."""
    try:
        with get_engine().begin() as conn:
            _load_order(conn, po_id, lock=True)
            signer, me = _signer(conn)
            sec = _load_section(conn, po_id, section_id)
            if not sec['claimed_key']:
                return jsonify({'status': 'ok'})            # already free
            mine = sec['claimed_key'] == me
            if not mine and sec['held'] and not _is_manager():
                raise PickError(f'{sec["claimed_by"]} has {sec["name"]}; only they or an admin can release it', 403)
            conn.execute(text("""
                UPDATE comm_order_sections SET
                    claimed_by = NULL, claimed_key = NULL, claimed_at = NULL, claim_seen_at = NULL
                WHERE id = :sid
            """), {'sid': section_id})
            if not mine:
                record_signoff(conn, signer, 'purchase_order.release_section', 'purchase_order', po_id,
                               _get_user_location(conn), line_id=section_id,
                               note=f'{sec["name"]} (held by {sec["claimed_by"]})')
        return jsonify({'status': 'ok'})
    except OperatorRequired:
        return operator_required_response()
    except PickError as e:
        return _err(e)
    except Exception as e:
        logger.error(f'release_section: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>/sections/<int:section_id>/complete', methods=['POST'])
@comm_required
def complete_section(po_id, section_id):
    """Every line marked -> complete (who, when), released; the last one makes the order picked."""
    try:
        with get_engine().begin() as conn:
            po = _load_order(conn, po_id, lock=True)
            if po['status'] != 'picking':
                raise PickError(f'This order is {po["status"]}')
            signer, me = _signer(conn)
            sec = _load_section(conn, po_id, section_id)
            if sec['completed_at']:
                return jsonify({'status': 'ok'})
            if sec['claimed_key'] != me:
                raise PickError(f'Claim {sec["name"]} first' if not sec['held']
                                else f'{sec["claimed_by"]} has {sec["name"]}', 409)
            left = conn.execute(text("""
                SELECT i.product_name FROM purchase_order_items i
                WHERE i.comm_section_id = :sid AND i.picked_at IS NULL AND {ASKED}
                ORDER BY i.product_name
            """.format(ASKED=ASKED)), {'sid': section_id}).scalars().all()
            if left:
                raise PickError(f'{len(left)} line{"" if len(left) == 1 else "s"} not marked yet: '
                                + ', '.join(left[:5]) + ('…' if len(left) > 5 else ''), 400, unmarked=left)
            conn.execute(text("""
                UPDATE comm_order_sections SET
                    completed_by = :name, completed_at = NOW(),
                    claimed_by = NULL, claimed_key = NULL, claimed_at = NULL, claim_seen_at = NULL
                WHERE id = :sid
            """), {'name': signer['name'], 'sid': section_id})
            set_order_pick_status(conn, po_id)
            record_signoff(conn, signer, 'purchase_order.complete_section', 'purchase_order', po_id,
                           _get_user_location(conn), line_id=section_id, note=sec['name'])
            status = conn.execute(text("SELECT status FROM purchase_orders WHERE id = :id"),
                                  {'id': po_id}).scalar()
        return jsonify({'status': 'ok', 'order_status': status})
    except OperatorRequired:
        return operator_required_response()
    except PickError as e:
        return _err(e)
    except Exception as e:
        logger.error(f'complete_section: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/purchase-orders/<int:po_id>/sections/<int:section_id>/reopen', methods=['POST'])
@comm_required
def reopen_section(po_id, section_id):
    """Admin: a completed section back to open (marks kept); a picked order back to picking."""
    if not _is_manager():
        return jsonify({'error': 'Only an admin can reopen a section'}), 403
    try:
        with get_engine().begin() as conn:
            po = _load_order(conn, po_id, lock=True)
            if po['status'] not in ('picking', 'picked'):
                raise PickError(f'This order is {po["status"]}')
            signer, _ = _signer(conn)
            sec = _load_section(conn, po_id, section_id)
            conn.execute(text("""
                UPDATE comm_order_sections SET completed_by = NULL, completed_at = NULL WHERE id = :sid
            """), {'sid': section_id})
            set_order_pick_status(conn, po_id)
            record_signoff(conn, signer, 'purchase_order.reopen_section', 'purchase_order', po_id,
                           _get_user_location(conn), line_id=section_id, note=sec['name'])
        return jsonify({'status': 'ok'})
    except OperatorRequired:
        return operator_required_response()
    except PickError as e:
        return _err(e)
    except Exception as e:
        logger.error(f'reopen_section: {e}')
        return jsonify({'error': str(e)}), 500


# ── marking a line ───────────────────────────────────────────────────────────

@bp.route('/purchase-order-items/<int:item_id>/pick', methods=['PUT'])
@comm_required
def pick_item(item_id):
    """
    {picked_quantity: n} marks the line picked with n (in the line's unit);
    {picked_quantity: null} clears the mark. Only the section's holder.
    With storage areas: n comes from the line's default area, or
    {splits: [{storage_area_id, quantity}, ...]} says where it came from (the
    picked amount is then their total).
    """
    data   = request.get_json(force=True) or {}
    raw    = data.get('picked_quantity')
    splits = data.get('splits')
    qty    = None
    if splits is not None:
        try:
            splits = [{'storage_area_id': int(x['storage_area_id']), 'quantity': float(x.get('quantity') or 0)}
                      for x in splits]
        except (TypeError, ValueError, KeyError):
            return jsonify({'error': 'Each area needs a number'}), 400
        if any(x['quantity'] < 0 for x in splits):
            return jsonify({'error': 'Picked amount cannot be negative'}), 400
        if len({x['storage_area_id'] for x in splits}) != len(splits):
            return jsonify({'error': 'An area is listed twice'}), 400
        raw = sum(x['quantity'] for x in splits)
    if raw not in (None, ''):
        try:
            qty = float(raw)
        except (TypeError, ValueError):
            return jsonify({'error': 'Picked amount must be a number'}), 400
        if qty < 0:
            return jsonify({'error': 'Picked amount cannot be negative'}), 400
    try:
        with get_engine().begin() as conn:
            item = conn.execute(text("""
                SELECT i.id, i.purchase_order_id, i.comm_section_id, i.product_id, i.order_unit_id,
                       i.order_quantity, i.original_quantity
                FROM purchase_order_items i WHERE i.id = :id
            """), {'id': item_id}).mappings().fetchone()
            if not item:
                raise PickError('Line not found', 404)
            po = _load_order(conn, item['purchase_order_id'], lock=True)
            if po['status'] != 'picking':
                raise PickError(f'This order is {po["status"]}; claim a section to pick'
                                if po['status'] == 'accepted' else f'This order is {po["status"]}')
            signer, me = _signer(conn)
            sec = _load_section(conn, po['id'], item['comm_section_id'])
            if sec['completed_at']:
                raise PickError(f'{sec["name"]} is complete; an admin can reopen it', 409)
            if sec['claimed_key'] != me:
                raise PickError(f'{sec["claimed_by"]} has {sec["name"]}' if sec['held'] and sec['claimed_key']
                                else f'Claim {sec["name"]} first', 409)

            asked = float(item['original_quantity'] if item['original_quantity'] is not None
                          else item['order_quantity'])
            if asked <= 0:
                # Asked none but an amount is on the order (set before the 0-line
                # rule, or an old edit): that amount is what goes out
                asked = float(item['order_quantity'] or 0)
            if asked <= 0 and qty is not None:
                raise PickError('The store asked for none of this, so it is not picked. '
                                'Extra for the store goes on a separate order.')
            new_qty = asked if qty is None else qty
            base_units = load_base_units(conn, [item['product_id']])
            bu = base_units.get(item['product_id'])
            conv = load_conversion_map(conn, [item['product_id']], {item['order_unit_id']}, {bu})
            f = base_factor(conv, item['order_unit_id'], bu, item['product_id'])
            if f is None and new_qty != float(item['order_quantity']):
                raise PickError("This line's unit has no conversion to the product's base unit; "
                                "add the conversion on the product first")
            conn.execute(text("""
                UPDATE purchase_order_items SET
                    original_quantity = CASE WHEN :changed THEN COALESCE(original_quantity, order_quantity)
                                             ELSE original_quantity END,
                    order_quantity    = :qty,
                    base_quantity     = CASE WHEN :has_f THEN :base ELSE base_quantity END,
                    base_unit_id      = CASE WHEN :has_f THEN :bu ELSE base_unit_id END,
                    is_short          = :short,
                    picked            = :marked,
                    picked_by         = CASE WHEN :marked THEN :name ELSE NULL END,
                    picked_at         = CASE WHEN :marked THEN NOW() ELSE NULL END,
                    edited_by         = CASE WHEN :changed THEN :name ELSE edited_by END,
                    edited_at         = CASE WHEN :changed THEN NOW() ELSE edited_at END
                WHERE id = :id
            """), {'id': item_id, 'qty': new_qty, 'has_f': f is not None,
                   'base': round(new_qty * f, 4) if f is not None else None, 'bu': bu,
                   'changed': new_qty != float(item['order_quantity']),
                   'short': qty is not None and qty < asked,
                   'marked': qty is not None, 'name': signer['name']})
            conn.execute(text("UPDATE comm_order_sections SET claim_seen_at = NOW() WHERE id = :sid"),
                         {'sid': sec['id']})

            # Where it came from (orders whose commissary vendor has areas)
            comm_loc, areas = _pick_areas(conn, po)
            conn.execute(text("DELETE FROM purchase_order_item_picks WHERE purchase_order_item_id = :id"),
                         {'id': item_id})
            if areas and qty is not None:
                ids = {a['id'] for a in areas}
                if splits is None:
                    chosen, main = _default_areas(conn, po, areas)
                    splits = [{'storage_area_id': chosen.get(item['product_id'], main), 'quantity': qty}]
                bad = [x for x in splits if x['storage_area_id'] not in ids]
                if bad:
                    raise PickError("That area isn't one of this commissary's areas")
                _check_site_stock(conn, comm_loc, areas, item, f, splits)
                for x in splits:
                    if x['quantity'] <= 0:
                        continue
                    conn.execute(text("""
                        INSERT INTO purchase_order_item_picks
                            (purchase_order_item_id, storage_area_id, quantity, unit_id,
                             base_quantity, base_unit_id, picked_by)
                        VALUES (:item, :area, :q, :unit, :bq, :bu, :by)
                    """), {'item': item_id, 'area': x['storage_area_id'], 'q': x['quantity'],
                           'unit': item['order_unit_id'],
                           'bq': round(x['quantity'] * f, 4) if f is not None else None,
                           'bu': bu if f is not None else None, 'by': signer['name']})
            saved_picks = [dict(r) for r in conn.execute(text("""
                SELECT p.storage_area_id, sa.name AS area_name, p.quantity
                FROM purchase_order_item_picks p JOIN storage_areas sa ON sa.id = p.storage_area_id
                WHERE p.purchase_order_item_id = :id
                ORDER BY sa.kind = 'main' DESC, sa.sort_order, lower(sa.name)
            """), {'id': item_id}).mappings().all()]
        return jsonify({'status': 'ok', 'picks': saved_picks, 'order_quantity': new_qty,
                        'is_short': qty is not None and qty < asked, 'picked_by': signer['name'] if qty is not None else None})
    except OperatorRequired:
        return operator_required_response()
    except PickError as e:
        return _err(e)
    except Exception as e:
        logger.error(f'pick_item: {e}')
        return jsonify({'error': str(e)}), 500
