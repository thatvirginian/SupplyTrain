-- =============================================================================
-- 2026-12-08  Count sheets: one product counted in several sections
-- =============================================================================
-- RUN THIS BY HAND against the app's database, AFTER deploying the code that
-- goes with it (that code works with or without this script; it starts using
-- sections as soon as the column exists). Nothing in the app runs it for you.
--
-- Why
--   A product can sit in more than one section of a count sheet (e.g. some in
--   the Cooler, some in the Freezer). Counts were saved per product + unit, so
--   both sections shared one box: typing in one overwrote the other, and they
--   were never added together.
--
-- What it does
--   sheet_entries gets section_id: the section (sheet_sections.id) the count was
--   typed in. One row per submission / product / unit / section. On submit the
--   sections are added together (base units) and par and the order are worked
--   out once per product, as before.
--   No foreign key on purpose: a section later removed from a template must not
--   delete or block the counts saved under it.
--
-- What it does NOT do
--   It changes no existing row. Rows saved before this have section_id NULL and
--   keep working (shown in the product's first section on the sheet).
--
-- Safe to run more than once.
-- =============================================================================

BEGIN;

ALTER TABLE public.sheet_entries
    ADD COLUMN IF NOT EXISTS section_id integer;

COMMENT ON COLUMN public.sheet_entries.section_id IS
    'Section (sheet_sections.id) the count was typed in. NULL = saved before sections were kept. '
    'A product counted in several sections has one row per section; on hand = their sum.';

-- One row per submission / product / unit / section (NULL section = one legacy row)
-- Drop the old one-per-product+unit rule, whatever it is named
-- (sheet_entries_unique in the main database)
DO $$
DECLARE c record;
BEGIN
    FOR c IN
        SELECT con.conname
        FROM pg_constraint con
        WHERE con.conrelid = 'public.sheet_entries'::regclass AND con.contype = 'u'
          AND (SELECT array_agg(a.attname::text ORDER BY a.attname)
               FROM unnest(con.conkey) k JOIN pg_attribute a
                 ON a.attrelid = con.conrelid AND a.attnum = k)
              = ARRAY['product_id', 'submission_id', 'unit_id']
    LOOP
        EXECUTE format('ALTER TABLE public.sheet_entries DROP CONSTRAINT %I', c.conname);
    END LOOP;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS sheet_entries_unique_section
    ON public.sheet_entries (submission_id, product_id, unit_id, (COALESCE(section_id, 0)));

COMMIT;

-- Check: the new column and index (both rows should show)
SELECT 'column' AS what, column_name AS name FROM information_schema.columns
 WHERE table_name = 'sheet_entries' AND column_name = 'section_id'
UNION ALL
SELECT 'index', indexname FROM pg_indexes
 WHERE tablename = 'sheet_entries' AND indexname = 'sheet_entries_unique_section';
