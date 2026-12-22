-- =============================================================================
-- 2026-12-21_drop_temps_returns.sql
-- =============================================================================
-- Drop-off: temperature checks and items sent back (receiving_plan.md, Dec 21).
-- Run BEFORE deploying the code. Safe to run again.
--
--   products.temp_check_max_f
--       Set = the driver must take this item's temperature at drop-off, and it
--       can't be dropped above this many °F (it goes back on the truck, "Too
--       warm"). Empty = no temperature check. Frozen items e.g. 0, cold 41.
--   purchase_order_items.drop_temp_f / drop_temp_max_f
--       The temperature the driver read at drop-off (°F), and the product's limit
--       AT THAT TIME (kept with the reading for the temp log, even if the product's
--       limit changes later).
--   purchase_order_items.returned_quantity / return_reason
--       What the driver did NOT drop off (in the line's unit) and why:
--         missing     not on the truck (short / picker error)
--         damaged | wrong_item | quality   sent back on the truck
--         too_warm    sent back, set by the temperature check (over the limit)
--       Either way it is not delivered (received_quantity is what was dropped).
-- =============================================================================

ALTER TABLE public.products
    ADD COLUMN IF NOT EXISTS temp_check_max_f numeric(5,1);

ALTER TABLE public.purchase_order_items
    ADD COLUMN IF NOT EXISTS drop_temp_f       numeric(5,1),
    ADD COLUMN IF NOT EXISTS drop_temp_max_f   numeric(5,1),
    ADD COLUMN IF NOT EXISTS returned_quantity numeric,
    ADD COLUMN IF NOT EXISTS return_reason     text;

-- (re)made each run, so a database that ran the first version gets 'missing' too
ALTER TABLE public.purchase_order_items DROP CONSTRAINT IF EXISTS purchase_order_items_return_reason_check;
ALTER TABLE public.purchase_order_items
    ADD CONSTRAINT purchase_order_items_return_reason_check
    CHECK (return_reason IS NULL OR return_reason IN ('missing', 'damaged', 'too_warm', 'wrong_item', 'quality'));

-- Check
SELECT
    (SELECT COUNT(*) FROM information_schema.columns
      WHERE table_name = 'products' AND column_name = 'temp_check_max_f')                      AS products_col,
    (SELECT COUNT(*) FROM information_schema.columns
      WHERE table_name = 'purchase_order_items'
        AND column_name IN ('drop_temp_f', 'drop_temp_max_f', 'returned_quantity', 'return_reason')) AS item_cols_4;
