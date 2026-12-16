-- =============================================================================
-- 2026-12-16d  Drop-off: the driver checks off each line
-- =============================================================================
-- RUN THIS BY HAND against the app's database, BEFORE deploying the code that
-- goes with it. Safe to run more than once.
--
-- Why
--   At drop-off the commissary driver now checks off every line on the store's
--   tablet (all of it, or the amount actually dropped off) before Delivered.
--
-- What it adds
--   purchase_order_items.dropped_at   when the driver checked the line off
--   purchase_order_items.dropped_by   who (PIN name)
--   (the amount dropped goes in received_quantity, as before: NULL = all of it)
--
-- It changes no existing row.
-- =============================================================================

BEGIN;

ALTER TABLE public.purchase_order_items
    ADD COLUMN IF NOT EXISTS dropped_at timestamptz,
    ADD COLUMN IF NOT EXISTS dropped_by varchar(256);

COMMIT;
