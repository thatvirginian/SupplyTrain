-- =============================================================================
-- 2026-12-14  Commissary order picking: sections claimed by pickers
-- =============================================================================
-- RUN THIS BY HAND against the app's database, BEFORE deploying the code that
-- goes with it. Nothing in the app runs it for you. The code that is live today
-- keeps working after this runs (it never sets the new statuses or columns).
--
-- What it does
--   1. purchase_orders.status may also be 'picking' and 'picked':
--        open -> accepted -> picking -> picked -> shipped -> fulfilled
--      picking = a picker claimed a section; picked = every section complete.
--      Adds picked_at (when the last section was completed).
--   2. comm_order_sections (each commissary order's own sections) gets who
--      holds it (claimed_*) and who completed it (completed_*). A claim lapses
--      after 15 minutes without a pick (claim_seen_at).
--   3. purchase_order_items gets picked_by / picked_at (who marked the line,
--      by PIN name, and when). The picked amount goes in order_quantity, with
--      what the store asked for kept in original_quantity (as edits do today).
--
-- It changes no existing row. Safe to run more than once.
-- =============================================================================

BEGIN;

-- 1. Statuses -----------------------------------------------------------------
ALTER TABLE public.purchase_orders DROP CONSTRAINT IF EXISTS purchase_orders_status_check;
ALTER TABLE public.purchase_orders
    ADD CONSTRAINT purchase_orders_status_check CHECK (status IN
        ('open', 'accepted', 'picking', 'picked', 'shipped', 'fulfilled', 'cancelled'));

ALTER TABLE public.purchase_orders
    ADD COLUMN IF NOT EXISTS picked_at timestamptz;

COMMENT ON COLUMN public.purchase_orders.picked_at IS
    'When the last section of the order was completed (status became picked).';

-- 2. Section claims ------------------------------------------------------------
ALTER TABLE public.comm_order_sections
    ADD COLUMN IF NOT EXISTS claimed_by      varchar(256),   -- PIN name (or login email)
    ADD COLUMN IF NOT EXISTS claimed_key     varchar(256),   -- Toast employee guid, else login email: who owns it
    ADD COLUMN IF NOT EXISTS claimed_at      timestamptz,
    ADD COLUMN IF NOT EXISTS claim_seen_at   timestamptz,    -- last pick in it; lapses 15 min after
    ADD COLUMN IF NOT EXISTS completed_by    varchar(256),
    ADD COLUMN IF NOT EXISTS completed_at    timestamptz;

COMMENT ON COLUMN public.comm_order_sections.claimed_key IS
    'Who holds the section: the picker''s Toast employee guid, or the login email on a personal login. NULL = free.';
COMMENT ON COLUMN public.comm_order_sections.claim_seen_at IS
    'Last activity in the claimed section. A claim with no activity for 15 minutes is free again.';

-- 3. Who picked each line --------------------------------------------------------
ALTER TABLE public.purchase_order_items
    ADD COLUMN IF NOT EXISTS picked_by varchar(256),
    ADD COLUMN IF NOT EXISTS picked_at timestamptz;

COMMIT;

-- Check: should list 7 statuses, then the new columns
SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'purchase_orders_status_check';
