# =============================================================================
# backend/features/commissary/commissary_dashboard_routes.py
# =============================================================================
# The commissary's home page: where today's store orders stand. Small bits with
# links: each list shows a few orders and how many more there are.
#
# Only orders DUE today or tomorrow (expected_date; none = the day after it was
# ordered) count; older ones still not shipped are one number (`older`) with a
# link, so stale orders don't clutter the day.
#
#   counts      commissary orders open / accepted / picking / picked due today or
#               tomorrow, shipped today (shipped / fulfilled now, shipped_at on the
#               local day STORE_TIMEZONE; a reopened order keeps its old shipped_at)
#   picking     orders being picked, with each section's state
#   ready       picked orders (ship from the dashboard)
#   to_accept   open orders (accept from the dashboard)
#   tomorrow    stores with a commissary order for tomorrow's delivery
#   own         the commissary's own orders (PFG, Leonard ...) not yet received,
#               and transfers sent to it, when the login is linked to a location
#
# Accept / ship use the existing endpoints (purchase_order_routes.py).
#
# Endpoints in this file:
#   GET  /api/commissary-dashboard     get_commissary_dashboard
# =============================================================================

import os
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify
from sqlalchemy import text

from core.auth import comm_required, _get_user_location
from core.database import get_engine
from core.operators import IDLE_MINUTES
from features.purchase_orders.order_names import order_name_sql

logger = logging.getLogger(__name__)

bp = Blueprint('commissary_dashboard_routes', __name__, url_prefix='/api')

STORE_TZ = os.environ.get('STORE_TIMEZONE', 'America/New_York')


LIST_LIMIT = 4          # orders shown per card; the rest is "+N more"
ACTIVE     = ('open', 'accepted', 'picking', 'picked')
DUE        = "COALESCE(po.expected_date, po.order_date + 1)"     # when it is due


def _order_rows(conn, status, today, tomorrow, limit=LIST_LIMIT):
    """(the first `limit` orders in this status due today/tomorrow, how many in all)"""
    rows = conn.execute(text(f"""
        SELECT po.id, po.status, po.location_id, l.location_name, po.order_type, po.reason,
               po.reference, {order_name_sql('po')} AS order_name, po.is_commissary,
               po.expected_date, po.order_date, po.picked_at, {DUE} AS due,
               COUNT(i.id) FILTER (WHERE COALESCE(i.original_quantity, i.order_quantity, 0) > 0)
                                                  AS line_count,     -- lines the store asked for
               COUNT(*) FILTER (WHERE i.is_short) AS short_count,
               COUNT(*) OVER ()                   AS total
        FROM purchase_orders po
        LEFT JOIN locations l ON l.store_guid::text = po.location_id
        LEFT JOIN purchase_order_items i ON i.purchase_order_id = po.id
        WHERE po.is_commissary = TRUE AND po.status = :status
          AND {DUE} BETWEEN :today AND :tomorrow
        GROUP BY po.id, l.location_name
        ORDER BY {DUE}, l.location_name, po.id
        LIMIT :limit
    """), {'status': status, 'today': today, 'tomorrow': tomorrow, 'limit': limit}).mappings().all()
    total = rows[0]['total'] if rows else 0
    return [dict(r) for r in rows], total


@bp.route('/commissary-dashboard', methods=['GET'])
@comm_required
def get_commissary_dashboard():
    from features.purchase_orders.purchase_order_routes import finalize_now
    finalize_now()            # orders past their receiving time are received first
    today    = datetime.now(ZoneInfo(STORE_TZ)).date()
    tomorrow = today + timedelta(days=1)
    try:
        with get_engine().connect() as conn:
            counts = {r['status']: r['n'] for r in conn.execute(text(f"""
                SELECT po.status, COUNT(*) AS n FROM purchase_orders po
                WHERE po.is_commissary = TRUE AND po.status IN ('open', 'accepted', 'picking', 'picked')
                  AND {DUE} BETWEEN :today AND :tomorrow
                GROUP BY po.status
            """), {'today': today, 'tomorrow': tomorrow}).mappings().all()}
            older = conn.execute(text(f"""
                SELECT COUNT(*), MAX({DUE}) FROM purchase_orders po
                WHERE po.is_commissary = TRUE AND po.status IN ('open', 'accepted', 'picking', 'picked')
                  AND {DUE} < :today
            """), {'today': today}).fetchone()
            # Shipped before today and still not marked delivered (never received automatically)
            undelivered = conn.execute(text(f"""
                SELECT COUNT(*) FROM purchase_orders po
                WHERE po.is_commissary = TRUE AND po.status = 'shipped' AND {DUE} < :today
            """), {'today': today}).scalar()
            counts['shipped_today'] = conn.execute(text("""
                SELECT COUNT(*) FROM purchase_orders
                WHERE is_commissary = TRUE AND status IN ('shipped', 'delivered', 'fulfilled')
                  AND shipped_at IS NOT NULL
                  AND (shipped_at AT TIME ZONE :tz)::date = :today
            """), {'tz': STORE_TZ, 'today': today}).scalar()

            picking, picking_total = _order_rows(conn, 'picking', today, tomorrow)
            if picking:
                secs = conn.execute(text("""
                    SELECT s.purchase_order_id, s.id, s.name, s.claimed_by, s.completed_by,
                           (s.claimed_key IS NOT NULL
                            AND s.claim_seen_at >= NOW() - make_interval(mins => :idle)) AS held
                    FROM comm_order_sections s
                    WHERE s.purchase_order_id = ANY(:ids)
                      AND EXISTS (SELECT 1 FROM purchase_order_items i WHERE i.comm_section_id = s.id)
                    ORDER BY s.sort_order, s.name
                """), {'ids': [o['id'] for o in picking], 'idle': IDLE_MINUTES}).mappings().all()
                by_order = {}
                for s in secs:
                    state = ('complete' if s['completed_by'] else 'held' if s['held'] else 'free')
                    by_order.setdefault(s['purchase_order_id'], []).append({
                        'name': s['name'], 'state': state,
                        'who': s['completed_by'] if state == 'complete' else s['claimed_by'] if state == 'held' else None,
                    })
                for o in picking:
                    o['sections'] = by_order.get(o['id'], [])
                    o['done'] = sum(1 for s in o['sections'] if s['state'] == 'complete')

            ready,     ready_total     = _order_rows(conn, 'picked', today, tomorrow)
            to_accept, to_accept_total = _order_rows(conn, 'open', today, tomorrow)
            accepted,  accepted_total  = _order_rows(conn, 'accepted', today, tomorrow, limit=8)

            tomorrow_rows = conn.execute(text("""
                SELECT l.location_name, po.location_id, COUNT(*) AS orders,
                       array_agg(DISTINCT po.status) AS statuses
                FROM purchase_orders po
                LEFT JOIN locations l ON l.store_guid::text = po.location_id
                WHERE po.is_commissary = TRUE AND po.expected_date = :d AND po.status <> 'cancelled'
                GROUP BY l.location_name, po.location_id
                ORDER BY l.location_name
            """), {'d': tomorrow}).mappings().all()

            own = None
            location_id = _get_user_location(conn)
            if location_id:
                own_orders = conn.execute(text("""
                    SELECT po.id, po.status, v.name AS vendor_name, po.expected_date
                    FROM purchase_orders po JOIN vendors v ON v.id = po.vendor_id
                    WHERE po.location_id = :loc AND po.is_commissary = FALSE
                      AND po.status NOT IN ('fulfilled', 'cancelled')
                    ORDER BY po.expected_date NULLS LAST, po.id
                    LIMIT 3
                """), {'loc': location_id}).mappings().all()
                own_total = conn.execute(text("""
                    SELECT COUNT(*) FROM purchase_orders
                    WHERE location_id = :loc AND is_commissary = FALSE
                      AND status NOT IN ('fulfilled', 'cancelled')
                """), {'loc': location_id}).scalar()
                transfers = conn.execute(text("""
                    SELECT t.id, t.transfer_date, l.location_name AS from_name
                    FROM transfers t
                    LEFT JOIN locations l ON l.store_guid::text = t.from_location_id
                    WHERE t.to_location_id = :loc AND t.status = 'sent'
                    ORDER BY t.transfer_date, t.id
                    LIMIT 3
                """), {'loc': location_id}).mappings().all()
                own = {'orders': [dict(r) for r in own_orders], 'orders_total': own_total,
                       'transfers': [dict(r) for r in transfers]}

        return jsonify({
            'today':     today.isoformat(),
            'tomorrow':  tomorrow.isoformat(),
            'counts':    {k: counts.get(k, 0) for k in ('open', 'accepted', 'picking', 'picked', 'shipped_today')},
            'picking':   picking,   'picking_total':   picking_total,
            'ready':     ready,     'ready_total':     ready_total,
            'to_accept': to_accept, 'to_accept_total': to_accept_total,
            'accepted':  accepted,  'accepted_total':  accepted_total,
            'older':     {'count': older[0], 'latest_due': str(older[1])[:10] if older[1] else None,
                          'before': (today - timedelta(days=1)).isoformat()},
            'undelivered': {'count': undelivered, 'before': (today - timedelta(days=1)).isoformat()},
            'tomorrow_orders': [dict(r) for r in tomorrow_rows],
            'own':       own,
        })
    except Exception as e:
        logger.error(f'get_commissary_dashboard: {e}')
        return jsonify({'error': str(e)}), 500
