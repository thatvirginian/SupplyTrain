-- =============================================================================
-- 2026-11-30  Order templates every 14 or 28 days (per store)
-- =============================================================================
-- RUN THIS BY HAND against the app's database, BEFORE deploying the code that
-- goes with it. Nothing in the app runs it for you.
--
-- Why
--   Today a store counts an order template on checked weekdays, every week
--   (sheet_template_locations.days). Some templates are counted every other
--   week or every 4 weeks instead. For those, the store gets a starting date
--   and a repeat: every 14 days (bi-weekly) or every 28 days (monthly). The
--   template then shows on the order sheet only on the starting date and
--   every 14 / 28 days after it.
--
-- What it does (two new columns on sheet_template_locations)
--   repeat_every  NULL = weekly on the checked days (as today), or 14 or 28
--   start_date    the first count date (required when repeat_every is set)
--   For a repeating store, days holds just the weekday of start_date.
--
-- What it does NOT do
--   It changes no existing row: every store stays weekly on its days.
--
-- The code that is live today keeps working after this runs.
-- Safe to run more than once.
-- =============================================================================

BEGIN;

ALTER TABLE public.sheet_template_locations
    ADD COLUMN IF NOT EXISTS repeat_every smallint,
    ADD COLUMN IF NOT EXISTS start_date   date;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'sheet_template_locations_repeat_check') THEN
        ALTER TABLE public.sheet_template_locations
            ADD CONSTRAINT sheet_template_locations_repeat_check
            CHECK (repeat_every IS NULL OR (repeat_every IN (14, 28) AND start_date IS NOT NULL));
    END IF;
END $$;

COMMENT ON COLUMN public.sheet_template_locations.repeat_every IS
    'NULL = counted weekly on the checked days. 14 = every 14 days, 28 = every 28 days, from start_date.';
COMMENT ON COLUMN public.sheet_template_locations.start_date IS
    'First count date of a repeating (14 / 28 day) assignment. The template shows on this date and every repeat_every days after.';

COMMIT;
