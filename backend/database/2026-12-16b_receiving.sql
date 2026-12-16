-- =============================================================================
-- 2026-12-16b  Receiving: delivered step, received amounts, auto-receive (step 2)
-- =============================================================================
-- RUN THIS BY HAND against the app's database, BEFORE deploying the code that
-- goes with it. Nothing in the app runs it for you. Needs 2026-12-16_store_signin.sql
-- (already run). Safe to run more than once.
--
-- Flow for commissary orders
--   ... -> shipped -> DELIVERED (commissary staff, PIN, on the store's device)
--       -> fulfilled (store staff "Receive", or automatically at the store's cutoff)
-- Outside vendors: received automatically at the end of the order's delivery day.
--
-- What it adds
--   purchase_orders.status              'delivered' allowed
--   purchase_orders.delivered_at / delivered_by
--   purchase_orders.receive_by          until when the store may change what it received
--   purchase_orders.auto_received       TRUE when the system received it (nobody did)
--   operator_sessions.end_reason        'delivered' allowed (the driver's PIN session
--                                       ends when they mark an order delivered)
--   purchase_order_items.received_quantity        what arrived, in the line's order unit,
--   purchase_order_items.received_base_quantity   when it differs from what was sent
--                                                 (NULL = all of it)
--
-- What it does NOT do
--   It changes no existing row. Orders already fulfilled stay as they are.
--   NOTE: once the code is live, outside-vendor orders (not cancelled, not
--   fulfilled) whose delivery day has passed will be received automatically the
--   first time someone opens orders or usage. Check the list below first if you
--   want to cancel any of them before that.
-- =============================================================================

BEGIN;

ALTER TABLE public.purchase_orders DROP CONSTRAINT IF EXISTS purchase_orders_status_check;
ALTER TABLE public.purchase_orders
    ADD CONSTRAINT purchase_orders_status_check CHECK (status IN
        ('open', 'accepted', 'picking', 'picked', 'shipped', 'delivered', 'fulfilled', 'cancelled'));

ALTER TABLE public.purchase_orders
    ADD COLUMN IF NOT EXISTS delivered_at  timestamptz,
    ADD COLUMN IF NOT EXISTS delivered_by  varchar(256),
    ADD COLUMN IF NOT EXISTS receive_by    timestamptz,
    ADD COLUMN IF NOT EXISTS auto_received boolean NOT NULL DEFAULT FALSE;

ALTER TABLE public.operator_sessions DROP CONSTRAINT IF EXISTS operator_sessions_end_check;
ALTER TABLE public.operator_sessions
    ADD CONSTRAINT operator_sessions_end_check
        CHECK (end_reason IS NULL OR end_reason IN ('signed_out', 'idle', 'switched', 'delivered'));

ALTER TABLE public.purchase_order_items
    ADD COLUMN IF NOT EXISTS received_quantity      numeric,
    ADD COLUMN IF NOT EXISTS received_base_quantity numeric;

COMMIT;

-- Check: 8 statuses
SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'purchase_orders_status_check';

-- Outside-vendor orders that will be received automatically once the code is live
SELECT po.id, l.abbreviation AS store, v.name AS vendor, po.status,
       COALESCE(po.expected_date, po.order_date + 1) AS delivery_day
FROM purchase_orders po
JOIN vendors v ON v.id = po.vendor_id
LEFT JOIN locations l ON l.store_guid::text = po.location_id::text
WHERE NOT po.is_commissary
  AND po.status NOT IN ('fulfilled', 'cancelled')
  AND COALESCE(po.expected_date, po.order_date + 1) < (NOW() AT TIME ZONE 'America/New_York')::date
ORDER BY delivery_day, po.id;
