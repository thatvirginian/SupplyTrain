-- =============================================================================
-- 2026-12-21b_unit_abbreviations.sql
-- =============================================================================
-- units.abbreviation: up to 4 letters, used where space is tight (the order
-- printout's Unit column). Set on Admin → Catalog → Units. Empty = the printout
-- falls back to the name (cut to 4 letters).
--
-- Run BEFORE deploying the code. Safe to run again: it only fills units that
-- have no abbreviation yet. The starting values come from the usual short forms
-- (container -> cont, quart -> qt, ...) or the name's first 4 letters: check them
-- with the query at the end and change any on the Units page.
-- =============================================================================

ALTER TABLE public.units
    ADD COLUMN IF NOT EXISTS abbreviation varchar(4);

UPDATE public.units SET abbreviation = CASE lower(trim(name))
        WHEN 'container' THEN 'cont'  WHEN 'containers' THEN 'cont'
        WHEN 'quart'     THEN 'qt'    WHEN 'quarts'     THEN 'qt'
        WHEN 'pint'      THEN 'pt'    WHEN 'gallon'     THEN 'gal'   WHEN 'gallons' THEN 'gal'
        WHEN 'pound'     THEN 'lb'    WHEN 'pounds'     THEN 'lb'    WHEN 'lbs'     THEN 'lb'
        WHEN 'ounce'     THEN 'oz'    WHEN 'ounces'     THEN 'oz'
        WHEN 'each'      THEN 'ea'    WHEN 'case'       THEN 'cs'    WHEN 'cases'   THEN 'cs'
        WHEN 'bottle'    THEN 'btl'   WHEN 'bucket'     THEN 'bkt'   WHEN 'dozen'   THEN 'dz'
        WHEN 'sleeve'    THEN 'slv'   WHEN 'package'    THEN 'pkg'   WHEN 'pack'    THEN 'pk'
        WHEN 'bunch'     THEN 'bnch'  WHEN 'portion'    THEN 'port'  WHEN 'piece'   THEN 'pc'
        WHEN 'pieces'    THEN 'pc'    WHEN 'carton'     THEN 'ctn'   WHEN 'liter'   THEN 'l'
        WHEN 'kilogram'  THEN 'kg'    WHEN 'gram'       THEN 'g'
        ELSE left(trim(name), 4)
    END
WHERE abbreviation IS NULL;

-- Check: every unit and its abbreviation (change any that read wrong on the Units page)
SELECT id, name, display, abbreviation, is_global, active
FROM public.units
ORDER BY is_global DESC, active DESC, name;
