# =============================================================================
# backend/features/purchase_orders/receiving.py
# =============================================================================
# Receiving rules (store side). See the Project doc receiving_plan.md.
#
# Commissary orders
#   shipped -> DELIVERED: a commissary employee, signed in by PIN on the store's
#   device, marks it dropped off. delivered_at (the day usage counts it) = now.
#   receive_by = the store's commissary cutoff that day, or the end of the day
#   when there is no cutoff or the drop-off came after it.
#   Until receive_by the store (store staff, PIN) may change what arrived; every
#   line counts as received in full unless changed. "Receive" ends it early.
#   At receive_by the order is received automatically (fulfilled, by 'auto').
#   While 'shipped' (on its way) only the driver may change lines; store staff see
#   them, and may still receive the whole order if the drop-off was never marked.
#   A commissary order nobody marked delivered is NEVER received automatically
#   (user, Dec 16: it may not have been dropped off); it stays 'shipped' and shows
#   as not delivered on the commissary dashboard and in usage's pending list.
#
# Outside vendors (not commissary)
#   No drop-off step. From the delivery day on, the store may receive / change
#   lines; at the end of the delivery day it is received automatically.
#
# Nothing runs on a timer: finalize_due_orders() is called at the start of the
# order, dashboard and usage requests, so an order past its time is received
# before anyone looks at it.
# =============================================================================

import os
from sqlalchemy import text

STORE_TZ = os.environ.get('STORE_TIMEZONE', 'America/New_York')

# Statuses an outside-vendor order can be received from (on / after its delivery day)
OUTSIDE_RECEIVABLE = ('open', 'accepted', 'shipped')

# Delivery day of an order (same rule as the dashboard)
DUE_DAY = "COALESCE(po.expected_date, po.order_date + 1)"


def local_today_sql():
    return "(NOW() AT TIME ZONE :tz)::date"


def receive_by_for(conn, location_id, at=None):
    """Until when the store may change a commissary delivery dropped off at `at` (default now)."""
    return conn.execute(text("""
        WITH t AS (SELECT COALESCE(CAST(:at AS timestamptz), NOW()) AS at)
        SELECT CASE
                 WHEN rs.commissary_cutoff IS NULL
                   OR t.at >= ((t.at AT TIME ZONE :tz)::date + rs.commissary_cutoff) AT TIME ZONE :tz
                 THEN ((t.at AT TIME ZONE :tz)::date + 1)::timestamp AT TIME ZONE :tz
                 ELSE ((t.at AT TIME ZONE :tz)::date + rs.commissary_cutoff) AT TIME ZONE :tz
               END AS receive_by
        FROM t
        LEFT JOIN location_receiving_settings rs ON rs.location_id = :loc
    """), {'tz': STORE_TZ, 'loc': str(location_id), 'at': at}).scalar()


def finalize_due_orders(conn, location_id=None):
    """
    Receive automatically every order whose time is up:
      delivered commissary orders past receive_by,
      outside-vendor orders (not fulfilled / cancelled) after their delivery day.
    Commissary orders still 'shipped' are left alone (never marked delivered).
    Lines nobody marked count as received in full. Returns how many orders.
    Optional location_id limits it to one store.
    """
    rows = conn.execute(text(f"""
        WITH due AS (
            SELECT po.id, po.location_id,
                   CASE WHEN po.status = 'delivered' THEN po.receive_by
                        ELSE ({DUE_DAY} + 1)::timestamp AT TIME ZONE :tz END       AS done_at,
                   CASE WHEN po.status = 'delivered' THEN po.delivered_at
                        ELSE ({DUE_DAY} + time '12:00') AT TIME ZONE :tz END       AS arrived_at
            FROM purchase_orders po
            WHERE (CAST(:loc AS text) IS NULL OR po.location_id = CAST(:loc AS text))
              AND (   (po.status = 'delivered' AND po.receive_by <= NOW())
                   OR (NOT po.is_commissary AND po.status IN ('open', 'accepted', 'shipped')
                       AND {DUE_DAY} < (NOW() AT TIME ZONE :tz)::date))
            FOR UPDATE OF po SKIP LOCKED
        ),
        lines AS (
            UPDATE purchase_order_items poi SET
                received_status = 'received',
                received_by     = 'auto',
                received_at     = due.done_at
            FROM due
            WHERE poi.purchase_order_id = due.id AND poi.received_status IS NULL
            RETURNING poi.purchase_order_id
        ),
        orders AS (
            UPDATE purchase_orders po SET
                status        = 'fulfilled',
                fulfilled_at  = due.done_at,
                fulfilled_by  = 'auto',
                auto_received = TRUE,
                delivered_at  = COALESCE(po.delivered_at, due.arrived_at),
                updated_at    = NOW()
            FROM due
            WHERE po.id = due.id
            RETURNING po.id, po.location_id
        )
        INSERT INTO operator_signoffs (signer_name, login_email, location_id, action, entity_type, entity_id, note)
        SELECT 'auto', NULL, orders.location_id, 'purchase_order.auto_receive', 'purchase_order', orders.id,
               (SELECT COUNT(*) FROM lines WHERE lines.purchase_order_id = orders.id)::text
                   || ' line(s) marked received'
        FROM orders
        RETURNING entity_id
    """), {'tz': STORE_TZ, 'loc': str(location_id) if location_id else None}).fetchall()
    return len(rows)


def receivable(po, conn):
    """
    (True, None) when the store may receive / change lines now, else (False, reason).
    po needs status, is_commissary, receive_by, due_day (delivery day), today.
    Call finalize_due_orders first, so an order past its time is already fulfilled.
    """
    if po['is_commissary']:
        if po['status'] in ('delivered', 'shipped'):
            return True, None
        return False, f'Items can only be received once the order is delivered (this one is {po["status"]})'
    if po['status'] in OUTSIDE_RECEIVABLE:
        if po['due_day'] and po['today'] and po['due_day'] > po['today']:
            return False, 'This order can be received from its delivery day'
        return True, None
    return False, f'This order can no longer be received (it is {po["status"]})'


def order_for_receiving(conn, po_id=None, item_id=None, lock=False):
    """The order (by id or by one of its lines) with what receivable() needs."""
    where = 'po.id = :id' if po_id is not None else \
        'po.id = (SELECT purchase_order_id FROM purchase_order_items WHERE id = :id)'
    return conn.execute(text(f"""
        SELECT po.id, po.status, po.location_id, po.is_commissary, po.receive_by,
               {DUE_DAY} AS due_day, (NOW() AT TIME ZONE :tz)::date AS today
        FROM purchase_orders po
        WHERE {where}
        {'FOR UPDATE' if lock else ''}
    """), {'id': po_id if po_id is not None else item_id, 'tz': STORE_TZ}).mappings().fetchone()
