-- 2026-12-22  Store setting: let a store pick the count date on Count Sheets, until a date
-- For holidays / holiday weeks: the store opens a count sheet on a day it normally
-- isn't scheduled; admins correct the count day / delivery day afterwards.
-- NULL or a past date = off (the store counts on the current count day only).
-- Kept with the store's other settings (location_receiving_settings, one row per location).

ALTER TABLE location_receiving_settings
    ADD COLUMN IF NOT EXISTS count_date_open_until date;

-- Check
SELECT column_name, data_type FROM information_schema.columns
WHERE table_name = 'location_receiving_settings' AND column_name = 'count_date_open_until';
