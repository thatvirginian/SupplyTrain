-- =============================================================================
-- 2026-12-17  Unscheduled orders from "additional order" templates
-- =============================================================================
-- RUN THIS BY HAND against the app's database, BEFORE deploying the code that
-- goes with it. Nothing in the app runs it for you. Safe to run more than once.
--
-- Why
--   A count-sheet template (e.g. "Catering") can be switched on for a store as
--   an ADDITIONAL ORDER LIST: on Unscheduled Order the store picks it and its
--   sections and items are listed to fill in. That switch is separate from the
--   count days (sheet_template_locations): count sheets, inventories and
--   transfers keep reading sheet_template_locations exactly as today, so an
--   additional-only template never shows up as a count sheet.
--
-- What it does
--   1. sheet_template_additional_locations (template_id, location_id): the switch.
--   2. purchase_orders.sheet_template_id: the template an unscheduled order was
--      placed from, so drop-off / receiving show the same sections.
--   3. purchase_orders.order_group: one id shared by the orders placed together
--      (one placement splits into one order per vendor, like a count sheet).
--
-- What it does NOT do
--   Changes no existing row. The code that is live today keeps working.
-- =============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS public.sheet_template_additional_locations (
    template_id integer NOT NULL REFERENCES public.sheet_templates(id) ON DELETE CASCADE,
    location_id character varying(64) NOT NULL,
    created_by  character varying(256),
    created_at  timestamp with time zone DEFAULT now() NOT NULL,
    PRIMARY KEY (template_id, location_id)
);
CREATE INDEX IF NOT EXISTS idx_sheet_template_additional_location
    ON public.sheet_template_additional_locations (location_id);

ALTER TABLE public.purchase_orders
    ADD COLUMN IF NOT EXISTS sheet_template_id integer,
    ADD COLUMN IF NOT EXISTS order_group uuid;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'purchase_orders_sheet_template_id_fkey') THEN
        ALTER TABLE public.purchase_orders
            ADD CONSTRAINT purchase_orders_sheet_template_id_fkey
            FOREIGN KEY (sheet_template_id) REFERENCES public.sheet_templates(id) ON DELETE SET NULL;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_purchase_orders_order_group
    ON public.purchase_orders (order_group) WHERE order_group IS NOT NULL;

COMMIT;

-- Check (all should be true):
SELECT
    EXISTS (SELECT 1 FROM information_schema.tables
            WHERE table_name = 'sheet_template_additional_locations')          AS additional_table,
    EXISTS (SELECT 1 FROM information_schema.columns
            WHERE table_name = 'purchase_orders' AND column_name = 'sheet_template_id') AS po_template,
    EXISTS (SELECT 1 FROM information_schema.columns
            WHERE table_name = 'purchase_orders' AND column_name = 'order_group')       AS po_group;
